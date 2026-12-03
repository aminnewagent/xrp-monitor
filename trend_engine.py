# -*- coding: utf-8 -*-
"""
موتور مانیتورینگ روند XRP/USDT - ۵ تایم‌فریم (هفتگی/روزانه/4H/1H/15m)
Trend Monitor Engine - deterministic, no lookahead, no ML hype

تعریف روند با ترکیب وزنی شفاف (همه اجزا از کندل‌های کاملاً بسته‌شده):
  - EMA Stack (20/50/200)            وزن 30%
  - ساختار سویینگ (HH/HL vs LH/LL)   وزن 15%
  - Supertrend (10, 3)               وزن 20%
  - ADX/DMI (قدرت + جهت روند)        وزن 20%
  - CVD (دلتای خرید واقعی بایننس)    وزن 10%
  - RSI (مومنتوم)                    وزن 5%

امتیاز نهایی S ∈ [-1, +1]:
  S >= +0.40 → صعودی | S <= -0.40 → نزولی | غیر این → خنثی/رنج
  (آستانه ۰.۴۰ عمدی: سیگنال ضعیف صادر نمی‌شود — صبر می‌کنیم تا روند قوی‌تر شود)

درصد اطمینان: اگر فایل calibration.json موجود باشد، درصد نمایشی =
نرخ برد واقعی تاریخیِ فراخوان‌های مشابه (همان تایم‌فریم + همان جهت + همان بازه اطمینان).
در غیر این صورت درصد خام = 50 + |S|×50 (با کاهش 20% در رژیم رنج).
"""

import os
import json
import logging
import numpy as np
import pandas as pd
import requests
from datetime import datetime, timezone, timedelta
from typing import Optional, Dict

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# ============================================================
# پیکربندی
# ============================================================
SYMBOL = "XRPUSDT"
BINANCE_ENDPOINTS = [
    "https://data-api.binance.vision",
    "https://api-gcp.binance.com",
    "https://api.binance.com",
    "https://api1.binance.com",
    "https://api2.binance.com",
]

# تایم‌فریم‌ها به ترتیب نمایش + تعداد کندل برای هرکدام (حداکثر 1000 در یک درخواست)
TIMEFRAMES = {
    '1w':  {'candles': 500,  'fa': 'هفتگی'},
    '1d':  {'candles': 500,  'fa': 'روزانه'},
    '4h':  {'candles': 500,  'fa': '۴ ساعته'},
    '1h':  {'candles': 500,  'fa': '۱ ساعته'},
    '15m': {'candles': 500,  'fa': '۱۵ دقیقه'},
}

# وزن اجزا (مجموع = 1)
W_EMA, W_STRUCT, W_ST, W_ADX, W_CVD, W_RSI = 0.30, 0.15, 0.20, 0.20, 0.10, 0.05

DIR_THRESHOLD = 0.40      # آستانه فراخوان جهت (اعتماد بالا - سیگنال ضعیف = صبر)
ALIGN_TFS = ('4h', '1h', '15m')   # تایم‌فریم‌های هم‌راستا با بایاس روزانه
ALIGN_CONF_CAP = 70.0     # سقف اطمینان بعد از دموسیون هم‌راستایی
CHOP_RANGE_LEVEL = 61.8   # بالای این = رژیم رنج
NEUTRAL_ATR_BAND = 1.0    # خنثی یعنی |حرکت ۲ کندل| < 1×ATR
CALIB_FILE = 'calibration.json'

DIR_FA = {'UP': 'صعودی 🔼', 'DOWN': 'نزولی 🔽', 'NEUTRAL': 'بدون جهت مشخص'}


# ============================================================
# دریافت داده (بدون API Key - endpoint های عمومی با fallback)
# ============================================================
def fetch_klines(interval: str, limit: int = 500) -> Optional[pd.DataFrame]:
    params = {'symbol': SYMBOL, 'interval': interval, 'limit': min(limit, 1000)}
    last_err = None
    data = None
    for base in BINANCE_ENDPOINTS:
        try:
            r = requests.get(f"{base}/api/v3/klines", params=params, timeout=20)
            if r.status_code == 200:
                data = r.json()
                break
            last_err = f"{base}: HTTP {r.status_code}"
        except requests.exceptions.RequestException as e:
            last_err = f"{base}: {type(e).__name__}"
            continue
    if data is None:
        logger.error(f"همه endpoint ها شکست خوردند: {last_err}")
        return None

    df = pd.DataFrame(data, columns=[
        'open_time', 'open', 'high', 'low', 'close', 'volume',
        'close_time', 'quote_volume', 'trades_count',
        'taker_buy_volume', 'taker_buy_quote_volume', 'ignore'])
    num = ['open', 'high', 'low', 'close', 'volume', 'quote_volume', 'taker_buy_volume']
    df[num] = df[num].astype(float)
    df['open_time'] = pd.to_datetime(df['open_time'], unit='ms')
    df['close_time_ms'] = df['close_time'].astype(np.int64)
    df['close_time'] = pd.to_datetime(df['close_time'], unit='ms')
    df['trades_count'] = df['trades_count'].astype(int)
    df = df.drop(columns=['ignore', 'taker_buy_quote_volume'])
    df = df.set_index('open_time')

    # فقط کندل‌های کاملاً بسته‌شده (بدون lookahead)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    df = df[df['close_time_ms'] <= now_ms].copy()
    return df


# ============================================================
# اندیکاتورها (دستی، دقیق، causal)
# ============================================================
def _ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(span=n, adjust=False).mean()


def _wilder_ema(s: pd.Series, n: int) -> pd.Series:
    return s.ewm(alpha=1.0 / n, adjust=False).mean()


def find_swings(df: pd.DataFrame, order: int = 3):
    """کف/سقف سویینگ - تأیید فقط بعد از order کندل بعدی (بدون lookahead)."""
    highs, lows = df['high'].values, df['low'].values
    n = len(highs)
    w = 2 * order + 1
    if n < w:
        return [], []
    from numpy.lib.stride_tricks import sliding_window_view
    wh = sliding_window_view(highs, w)
    wl = sliding_window_view(lows, w)
    centers = np.arange(n - w + 1) + order
    sh_mask = (highs[centers] == wh.max(axis=1)) & (wh.argmax(axis=1) == order)
    sl_mask = (lows[centers] == wl.min(axis=1)) & (wl.argmin(axis=1) == order)
    sh = [(int(i), float(highs[i])) for i in centers[sh_mask]]
    sl = [(int(i), float(lows[i])) for i in centers[sl_mask]]
    return sh, sl


def confirmed_swings(swings, t: int, order: int = 3):
    """سویینگ‌های تأییدشده تا کندل t."""
    return [(i, p) for (i, p) in swings if i + order <= t and i < t]


def supertrend_dir(df: pd.DataFrame, period: int = 10, mult: float = 3.0) -> np.ndarray:
    """جهت Supertrend: +1 صعودی، -1 نزولی (causal).

    اصلاح: در دوره اول ATR (تا کندل period-1)، fu/fl به‌جای 0 با hl2 مقداردهی
    می‌شوند تا c[i] > 0 همیشه true نشود و جهت اولین کندل‌ها همیشه +1 قفل نشود.
    """
    h, l, c = df['high'].values, df['low'].values, df['close'].values
    atr = df['atr'].values
    n = len(c)
    hl2 = (h + l) / 2.0
    bu = hl2 + mult * atr
    bl = hl2 - mult * atr
    fu = np.full(n, np.nan)
    fl = np.full(n, np.nan)
    d = np.ones(n, dtype=int)
    for i in range(n):
        if np.isnan(atr[i]) or np.isnan(bu[i]) or np.isnan(bl[i]):
            if i > 0:
                d[i] = d[i - 1]
                # مقدار قبلی را نگه دار؛ اگر نبود، hl2 جایگزین می‌شود (نه 0)
                fu[i] = fu[i - 1] if not np.isnan(fu[i - 1]) else hl2[i]
                fl[i] = fl[i - 1] if not np.isnan(fl[i - 1]) else hl2[i]
            continue
        if i == 0 or np.isnan(fu[i - 1]):
            fu[i], fl[i], d[i] = bu[i], bl[i], 1
            continue
        fu[i] = bu[i] if (bu[i] < fu[i - 1] or c[i - 1] > fu[i - 1]) else fu[i - 1]
        fl[i] = bl[i] if (bl[i] > fl[i - 1] or c[i - 1] < fl[i - 1]) else fl[i - 1]
        if d[i - 1] == 1:
            d[i] = -1 if c[i] < fl[i] else 1
        else:
            d[i] = 1 if c[i] > fu[i] else -1
    return d


def compute_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """همه اندیکاتورها روی کندل‌های بسته‌شده - یک بار محاسبه، causal."""
    df = df.copy()
    df['ema20'] = _ema(df['close'], 20)
    df['ema50'] = _ema(df['close'], 50)
    df['ema200'] = _ema(df['close'], 200)

    # RSI 14 (Wilder)
    delta = df['close'].diff()
    gain = delta.clip(lower=0)
    loss = (-delta).clip(lower=0)
    avg_gain = _wilder_ema(gain, 14)
    avg_loss = _wilder_ema(loss, 14)
    rs = avg_gain / avg_loss.replace(0, np.nan)
    df['rsi'] = 100 - 100 / (1 + rs)

    # TR / ATR 14 (Wilder)
    prev_c = df['close'].shift(1)
    tr = pd.concat([
        df['high'] - df['low'],
        (df['high'] - prev_c).abs(),
        (df['low'] - prev_c).abs(),
    ], axis=1).max(axis=1)
    df['atr'] = _wilder_ema(tr, 14)

    # ADX/DMI 14
    up_move = df['high'] - df['high'].shift(1)
    down_move = df['low'].shift(1) - df['low']
    plus_dm = pd.Series(np.where((up_move > down_move) & (up_move > 0), up_move, 0.0), index=df.index)
    minus_dm = pd.Series(np.where((down_move > up_move) & (down_move > 0), down_move, 0.0), index=df.index)
    tr14 = _wilder_ema(tr, 14)
    df['plus_di'] = 100 * _wilder_ema(plus_dm, 14) / tr14.replace(0, np.nan)
    df['minus_di'] = 100 * _wilder_ema(minus_dm, 14) / tr14.replace(0, np.nan)
    di_sum = (df['plus_di'] + df['minus_di']).replace(0, np.nan)
    dx = 100 * (df['plus_di'] - df['minus_di']).abs() / di_sum
    df['adx'] = _wilder_ema(dx.fillna(0), 14)

    # Choppiness Index 14
    hh = df['high'].rolling(14).max()
    ll = df['low'].rolling(14).min()
    tr_sum = tr.rolling(14).sum()
    rng = (hh - ll).replace(0, np.nan)
    df['chop'] = 100 * np.log10(tr_sum / rng) / np.log10(14)

    # Supertrend
    df['st_dir'] = supertrend_dir(df)

    # CVD Ratio (دلتای خرید واقعی) - از taker_buy_volume مستقیم Binance
    delta_vol = 2 * df['taker_buy_volume'] - df['volume']
    win = 20
    df['cvd_ratio'] = delta_vol.rolling(win).sum() / df['volume'].rolling(win).sum().replace(0, np.nan)

    # باند ۲۴ کندلی برای تشخیص لبه‌های رنج
    df['range_high'] = df['high'].rolling(24).max()
    df['range_low'] = df['low'].rolling(24).min()

    return df


# ============================================================
# امتیازدهی روند در یک کندل مشخص
# ============================================================
def score_at(df: pd.DataFrame, swings_h, swings_l, t: int,
             daily_bias: Optional[str] = None) -> dict:
    row = df.iloc[t]

    # --- EMA Stack ---
    e20, e50, e200 = row['ema20'], row['ema50'], row['ema200']
    if not pd.isna(e200) and e200 != 0:
        s1 = float(np.clip(np.sign(e20 - e50) * 0.5 + np.sign(e50 - e200) * 0.5, -1, 1))
    else:
        s1 = float(np.sign(e20 - e50))  # تایم‌فریم‌های با داده کمتر (مثل هفتگی)

    # --- ساختار سویینگ ---
    s2 = 0.0
    sh = confirmed_swings(swings_h, t)
    sl = confirmed_swings(swings_l, t)
    struct_txt = 'نامشخص'
    if len(sh) >= 2 and len(sl) >= 2:
        hh = sh[-1][1] > sh[-2][1]
        hl = sl[-1][1] > sl[-2][1]
        lh = sh[-1][1] < sh[-2][1]
        ll = sl[-1][1] < sl[-2][1]
        if hh and hl:
            s2, struct_txt = 1.0, 'سقف و کف بالاتر'
        elif lh and ll:
            s2, struct_txt = -1.0, 'سقف و کف پایین‌تر'
        else:
            s2, struct_txt = 0.0, 'مخلوط'

    # --- Supertrend ---
    s3 = float(row['st_dir'])

    # --- ADX/DMI ---
    adx, pdi, mdi = row['adx'], row['plus_di'], row['minus_di']
    if pd.isna(adx) or adx < 20:
        s4 = 0.0
    else:
        s4 = float(np.sign(pdi - mdi)) * min(1.0, adx / 50.0)

    # --- CVD ---
    cvd = row['cvd_ratio']
    s5 = float(np.clip(cvd * 3, -1, 1)) if not pd.isna(cvd) else 0.0

    # --- RSI ---
    rsi = row['rsi']
    s6 = float((rsi - 50) / 50) if not pd.isna(rsi) else 0.0

    score = (W_EMA * s1 + W_STRUCT * s2 + W_ST * s3 +
             W_ADX * s4 + W_CVD * s5 + W_RSI * s6)
    score = float(np.clip(score, -1, 1))

    # --- جهت (آستانه اعتماد بالا) ---
    if score >= DIR_THRESHOLD:
        direction = 'UP'
    elif score <= -DIR_THRESHOLD:
        direction = 'DOWN'
    else:
        direction = 'NEUTRAL'

    # --- هم‌راستایی با بایاس روزانه (فقط تایم‌فریم‌های داخل‌روزی) ---
    # خلاف روند روزانه فراخوان نمی‌دهیم → دموسیون به خنثی
    if (daily_bias in ('UP', 'DOWN') and direction != 'NEUTRAL'
            and direction != daily_bias):
        direction = 'NEUTRAL'

    # --- رژیم ---
    chop = row['chop']
    is_range = (not pd.isna(chop)) and chop > CHOP_RANGE_LEVEL
    regime_fa = ('بازار رنج — قیمت در محدوده افقی حرکت می‌کند' if is_range else
                 ('روند فعال — بازار جهت‌دار حرکت می‌کند' if (not pd.isna(adx) and adx >= 20) else
                  'بدون جهت روشن — نه روند قوی، نه رنج مشخص'))

    # --- درصد خام ---
    raw_conf = 50 + abs(score) * 50
    if direction == 'NEUTRAL' and daily_bias in ('UP', 'DOWN'):
        raw_conf = min(raw_conf, ALIGN_CONF_CAP)  # سقف بعد از دموسیون هم‌راستایی
    if is_range:
        raw_conf *= 0.8
    raw_conf = min(raw_conf, 95.0)

    atr_pct = float(row['atr'] / row['close'] * 100) if row['close'] > 0 else 0.0

    return {
        'direction': direction,
        'score': round(score, 3),
        'raw_conf': round(raw_conf, 1),
        'regime_fa': regime_fa,
        'components': {
            'ema': round(s1, 2), 'struct': round(s2, 2), 'supertrend': round(s3, 0),
            'adx': round(s4, 2), 'cvd': round(s5, 2), 'rsi': round(s6, 2),
        },
        'last_swing_high': (sh[-1][1] if sh else None),
        'last_swing_low': (sl[-1][1] if sl else None),
        'levels': {
            'ema20': None if pd.isna(e20) else float(e20),
            'ema50': None if pd.isna(e50) else float(e50),
            'atr': None if pd.isna(row['atr']) else float(row['atr']),
        },
        'range_high': None if pd.isna(row.get('range_high')) else float(row['range_high']),
        'range_low': None if pd.isna(row.get('range_low')) else float(row['range_low']),
        'chop': None if pd.isna(chop) else float(chop),
        'detail': {
            'adx': None if pd.isna(adx) else int(round(float(adx))),
            'di_dom': None if (pd.isna(pdi) or pd.isna(mdi)) else ('+' if pdi > mdi else '-'),
            'cvd': None if pd.isna(cvd) else ('buy' if s5 > 0.15 else ('sell' if s5 < -0.15 else 'flat')),
            'struct': struct_txt,
            'atr_pct': round(atr_pct, 2),
        },
    }


# ============================================================
# کالیبراسیون: درصد واقعی بر اساس نرخ برد تاریخی
# ============================================================
_calib_cache = None

def _load_calibration():
    global _calib_cache
    if _calib_cache is None:
        if os.path.exists(CALIB_FILE):
            try:
                with open(CALIB_FILE) as f:
                    _calib_cache = json.load(f)
                logger.info("✓ calibration.json بارگذاری شد")
            except Exception as e:
                logger.warning(f"کالیبراسیون خوانده نشد: {e}")
                _calib_cache = {}
        else:
            _calib_cache = {}
    return _calib_cache

def calibrated_conf(tf: str, direction: str, raw_conf: float):
    """درصد نمایشی = نرخ برد تاریخی فراخوان‌های مشابه. اگر داده کافی نباشد None."""
    calib = _load_calibration()
    tf_cal = calib.get(tf)
    if not tf_cal:
        return None
    bucket = 'b1' if raw_conf < 55 else ('b2' if raw_conf < 65 else ('b3' if raw_conf < 75 else 'b4'))
    # اولویت: (جهت+بازه) → جهت-کلی → بازه-مخلوط → کلی
    d_cal = tf_cal.get('by_direction', {}).get(direction, {})
    b = d_cal.get(bucket)
    if b and b.get('n', 0) >= 30:
        return round(b['hit_rate'], 0), b['n'], 'جهت+بازه'
    o = d_cal.get('overall')
    if o and o.get('n', 0) >= 30:
        return round(o['hit_rate'], 0), o['n'], 'جهت'
    b = tf_cal.get('by_bucket', {}).get(bucket)
    if b and b.get('n', 0) >= 30:
        return round(b['hit_rate'], 0), b['n'], 'بازه'
    o = tf_cal.get('overall')
    if o and o.get('n', 0) >= 50:
        return round(o['hit_rate'], 0), o['n'], 'کلی'
    return None


# ============================================================
# سیگنال لایو همه تایم‌فریم‌ها
# ============================================================
def get_all_signals() -> dict:
    """سیگنال همه تایم‌فریم‌ها از آخرین کندل کاملاً بسته‌شده.
    بایاس روزانه اول محاسبه و به تایم‌فریم‌های داخل‌روزی پاس داده می‌شود (بدون lookahead)."""
    out = {}
    sigs = {}

    # اول روزانه (منبع بایاس)
    for tf in ('1d', '1w'):
        cfg = TIMEFRAMES[tf]
        df = fetch_klines(tf, cfg['candles'])
        if df is None or len(df) < 60:
            sigs[tf] = {'error': 'داده ناکافی', 'fa': cfg['fa']}
            continue
        df = compute_indicators(df)
        sh, sl = find_swings(df, 3)
        sig = score_at(df, sh, sl, len(df) - 1)
        sig['fa'] = cfg['fa']
        sig['last_close'] = float(df['close'].iloc[-1])
        sig['last_high'] = float(df['high'].iloc[-1])    # high/low آخرین کندل بسته‌شده
        sig['last_low'] = float(df['low'].iloc[-1])
        sig['close_time'] = str(df.index[-1])
        sigs[tf] = sig

    daily_bias = sigs.get('1d', {}).get('direction')

    for tf in ('4h', '1h', '15m'):
        cfg = TIMEFRAMES[tf]
        df = fetch_klines(tf, cfg['candles'])
        if df is None or len(df) < 60:
            sigs[tf] = {'error': 'داده ناکافی', 'fa': cfg['fa']}
            continue
        df = compute_indicators(df)
        sh, sl = find_swings(df, 3)
        sig = score_at(df, sh, sl, len(df) - 1, daily_bias=daily_bias)
        sig['fa'] = cfg['fa']
        sig['last_close'] = float(df['close'].iloc[-1])
        sig['last_high'] = float(df['high'].iloc[-1])    # high/low آخرین کندل بسته‌شده
        sig['last_low'] = float(df['low'].iloc[-1])
        sig['close_time'] = str(df.index[-1])
        sigs[tf] = sig

    out.update(sigs)

    # قیمت لحظه‌ای از تیکر 24hr (فقط برای نمایش - خود روند از کندل‌های بسته‌شده محاسبه می‌شود)
    for base in BINANCE_ENDPOINTS:
        try:
            r = requests.get(f"{base}/api/v3/ticker/24hr", params={'symbol': SYMBOL}, timeout=10)
            if r.status_code == 200:
                t = r.json()
                out['price'] = {
                    'last': float(t['lastPrice']),
                    'change_24h_pct': round(float(t['priceChangePercent']), 2),
                }
                break
        except requests.exceptions.RequestException:
            continue
    return out


def tehran_now() -> datetime:
    return datetime.now(timezone(timedelta(hours=3, minutes=30)))


def recent_15m_extremes(since_dt) -> tuple:
    """بالاترین high و پایین‌ترین low کندل‌های ۱۵m که بعد از since_dt بسته شده‌اند.

    کاربرد: hit-detection کامل برای ایجنت اسکلپ. اگر GitHub Actions یک اسلات ۱۵دقیقه‌ای
    را کامل skip کند، کندل آن اسلات هیچ‌وقت «آخرین کندل بسته‌شده» در هیچ تیکی دیده نمی‌شود.
    این تابع همه کندل‌های از زمان ورود تا الان را fetch و extreme می‌دهد → حفره skip بسته می‌شود.

    برمی‌گرداند: (max_high, min_low) یا (None, None) اگر داده ناکافی/خطا.
    فقط کندل‌هایی با close_time > since_dt شمارش می‌شوند (کاملاً بعد از ورود).
    نکته: کندلِ در حال تشکیلِ لحظه ورود هم شامل می‌شود (close_time > since_dt) —
    بخش پیش از ورودِ آن کندل ناچیز است و با منطق محافظه‌کارانه SL-first سازگار است.
    """
    try:
        df = fetch_klines('15m', 12)  # ۱۲ کندل = ۳ ساعت (بیش از عمر ۹۰دقیقه‌ای اسکلپ)
        if df is None or len(df) == 0:
            return None, None
        since_ms = int(since_dt.timestamp() * 1000)
        sub = df[df['close_time_ms'] > since_ms]
        if len(sub) == 0:
            return None, None
        return float(sub['high'].max()), float(sub['low'].min())
    except Exception:
        return None, None
