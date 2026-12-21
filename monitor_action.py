# -*- coding: utf-8 -*-
"""
سیستم رصد شکست سطح XRP/USDT — نسخه ۲ (تک‌فایل — گزارش خودکار + پاسخ به دستور)
================================================================
این فایل جایگزین کامل سیستم قبلی است. با گذاشتن آن در ریپو:
  - فایل قدیمی levelbreak_agent.py باید حذف شود (این فایل خودکفاست و به آن وابسته نیست)
  - ورک‌فلو، سکرت‌ها و فایل state بدون هیچ تغییری کار می‌کنند

چه می‌کند (و چه نمی‌کند):
  ✅ هر ۱۵ دقیقه (کرون) کندل‌های بسته‌شده‌ی 1H / 4H / 1D را از Binance می‌گیرد
  ✅ سطح = سوینگ تأییدشده‌ی فرکتالی (سقفی که از ۲ کندل قبل و ۲ کندل بعد بالاتر است — کف برعکس)
  ✅ شکست ویک  = سایه از سطح گذشت ولی کندل پشت سطح بسته نشد
  ✅ شکست کلوز = کندل پشت سطح بسته شد (قطعی — سطح از رصد خارج می‌شود)
  ✅ هر سطح در هر سه تایم‌فریم رصد می‌شود؛ در پیام‌ها نام سطح همیشه تایم‌فریمِ مبدأ را نشان می‌دهد
     و کندلِ تشخیص جداگانه اعلام می‌شود — اگر این دو متفاوت باشند، پیام صریح توضیح می‌دهد
  ✅ هر رخداد اعلام‌شده، دوباره روی داده‌ی خام بازبینی می‌شود و شمارش کلی تأییدها در پیام می‌آید
  ✅ اگر ارسال تلگرام ناموفق باشد، گزارش در ران بعدی دوباره تلاش می‌شود (صف ارسال در state)
  ✅ دستورهای متنیِ چتِ خودمان خوانده و پاسخ داده می‌شود (getUpdates فقط در ران کرون):
       «بررسی 15 دقیقه / 1 ساعته / 4 ساعته / روزانه» → گزارش سطوح همان تایم‌فریم
       «وضعیت» → گزارش کلی رصد
     پاسخ با ران بعدی کرون می‌آید (حداکثر ~۱۵ دقیقه) — فقط پیام‌های متنیِ چتِ ثبت‌شده، هیچ محتوای دیگری پردازش نمی‌شود
  ❌ هیچ معامله‌ای انجام نمی‌شود — فقط گزارش خودکار و پاسخ به دستور

تعریف‌ها قفل‌اند: بافر صفر، فقط کندل بسته‌شده، بدون هیچ اندیکاتور (فقط high/low/close).
«شکسته شد» فقط یک واقعیت است — هیچ پیش‌بینی‌ای درباره‌ی ادامه‌ی حرکت نیست.
"""
import os
import sys
import re
import json
import logging
from datetime import datetime, timezone, timedelta

try:
    import requests
    import pandas as pd
    import numpy as np
except ImportError:
    import subprocess
    subprocess.run([sys.executable, '-m', 'pip', 'install', 'requests', 'pandas', 'numpy', '--quiet'], check=True)
    import requests
    import pandas as pd
    import numpy as np

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

# ---------- تنظیمات ----------
SYMBOL = "XRPUSDT"
SYMBOL_DISPLAY = "XRP/USDT"
TIMEFRAMES = ('1h', '4h', '1d')          # ۱ روزه هم اضافه شد
SWING_ORDER = 2                          # فرکتال: از ۲ کندل قبل و ۲ کندل بعد
LOOKBACK = 1000                          # کندل دریافتی برای هر تایم‌فریم
STATE_VERSION = 2
STATE_FILE = 'levelbreak_state.json'
TG_MAX_LEN = 3800
PRUNE_DAYS = 90                          # سطح‌های مرده‌ی قدیمی‌تر از این پاک می‌شوند

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

BINANCE_ENDPOINTS = [
    "https://api.binance.com",
    "https://data-api.binance.vision",
    "https://api-gcp.binance.com",
    "https://api1.binance.com",
]

TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))
FA_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')
WEEKDAY_FA = {'Monday': 'دوشنبه', 'Tuesday': 'سه‌شنبه', 'Wednesday': 'چهارشنبه',
              'Thursday': 'پنجشنبه', 'Friday': 'جمعه', 'Saturday': 'شنبه', 'Sunday': 'یکشنبه'}


# ---------- ابزار ----------
def fa(x):
    return str(x).translate(FA_DIGITS)


def fmt_price(p):
    return f"{p:.6f}".rstrip('0').rstrip('.')


def fmt_time_tehran(dt_utc_naive):
    """ورودی: open_time کندل (naive UTC) → خروجی: زمان تهران خوانا."""
    dt = pd.Timestamp(dt_utc_naive).tz_localize('UTC').tz_convert(TEHRAN_TZ)
    wd = WEEKDAY_FA.get(dt.strftime('%A'), '')
    return f"{wd} {dt.strftime('%Y-%m-%d')} | ساعت {dt.strftime('%H:%M').translate(FA_DIGITS)} (تهران)"


def now_iso():
    return datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S')


# ---------- داده (فقط کندل بسته‌شده) ----------
def fetch_klines(interval, limit=LOOKBACK):
    params = {'symbol': SYMBOL, 'interval': interval, 'limit': min(limit, 1000)}
    data = None
    for base in BINANCE_ENDPOINTS:
        try:
            r = requests.get(f"{base}/api/v3/klines", params=params, timeout=20)
            if r.status_code == 200:
                data = r.json()
                break
        except requests.exceptions.RequestException:
            continue
    if data is None:
        logger.error(f"دریافت کندل {interval} ناموفق — همه‌ی endpoint ها")
        return None
    cols = ['open_time', 'open', 'high', 'low', 'close', 'volume', 'close_time', 'qv', 'trades', 'tbv', 'tbq', 'ig']
    df = pd.DataFrame(data, columns=cols)
    for c in ['open', 'high', 'low', 'close']:
        df[c] = df[c].astype(float)
    df['close_time_ms'] = df['close_time'].astype(np.int64)
    df['open_time'] = pd.to_datetime(df['open_time'], unit='ms')
    df = df.set_index('open_time')
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    df = df[df['close_time_ms'] <= now_ms].copy()   # کندلِ در حال تشکیل هرگز استفاده نمی‌شود
    return df


# ---------- سوینگ فرکتالی (تعریف سطح) ----------
def find_swings(df, order=SWING_ORDER):
    """سقف = high از order کندل قبل و بعد بالاتر؛ کف برعکس.
    تأیید فقط بعد از بسته‌شدن order کندل بعدی ممکن است — این تأخیر ذات تعریف است."""
    highs = df['high'].values
    lows = df['low'].values
    n = len(highs)
    w = 2 * order + 1
    from numpy.lib.stride_tricks import sliding_window_view
    if n < w:
        return [], []
    wh = sliding_window_view(highs, w)
    wl = sliding_window_view(lows, w)
    centers = np.arange(n - w + 1) + order
    sh_mask = (highs[centers] == wh.max(axis=1)) & (wh.argmax(axis=1) == order)
    sl_mask = (lows[centers] == wl.min(axis=1)) & (wl.argmin(axis=1) == order)
    sh = [(int(i), float(highs[i])) for i in centers[sh_mask]]
    sl = [(int(i), float(lows[i])) for i in centers[sl_mask]]
    return sh, sl


# ---------- تشخیص شکست (مقایسه‌ی عدد، بدون تفسیر) ----------
def scan_level(df, start_idx, level, direction):
    """اولین عبور ویک و اولین عبور کلوز از سطح در کندل‌های بسته‌شده بعد از start_idx.
    direction: 'up' فقط بالاشکنی، 'down' فقط پایین‌شکنی. بافر = صفر.
    در یک کندل، کلوز بر ویک مقدم است (کلوز = رویداد قاطع)."""
    highs = df['high'].values
    lows = df['low'].values
    closes = df['close'].values
    out = {'wick_idx': None, 'wick_dir': None, 'close_idx': None, 'close_dir': None}
    lv = float(level)
    for t in range(max(0, int(start_idx)), len(closes)):
        if direction == 'up':
            if closes[t] > lv:
                out['close_idx'] = t; out['close_dir'] = 'up'; break
            if highs[t] > lv and out['wick_idx'] is None:
                out['wick_idx'] = t; out['wick_dir'] = 'up'
        else:
            if closes[t] < lv:
                out['close_idx'] = t; out['close_dir'] = 'down'; break
            if lows[t] < lv and out['wick_idx'] is None:
                out['wick_idx'] = t; out['wick_dir'] = 'down'
    return out


def _first_idx_after(df, ts_iso):
    if ts_iso is None:
        return 0
    return int(df.index.searchsorted(pd.Timestamp(ts_iso), side='right'))


# ---------- رجیستری سطح‌ها (فقط خودکار — بدون سطح دستی) ----------
def new_state():
    return {'version': STATE_VERSION, 'initialized': False,
            'levels': [], 'next_id': 1, 'last_events': [], 'pending': [],
            'synced_through': {tf: None for tf in TIMEFRAMES},
            'last_update_id': 0,
            'total_detected': 0, 'total_verified': 0, 'verify_failures': []}


def _tf_state():
    return {'scanned_through': None, 'wick_break': None, 'close_break': None}


def is_dead(level):
    return any(ts['close_break'] for ts in level['tf_states'].values())


def sync_auto_levels(state, tf, df, order=SWING_ORDER):
    """ثبت سوینگ‌های تأییدشده‌ی جدید این تایم‌فریم به‌عنوان سطح.
    قواعد:
      - فقط سوینگ‌هایی که تأییدشان بعد از آخرین سینک است ثبت می‌شوند (سوینگ واقعاً جدید).
      - سطح فعال هم‌قیمت → ریتستِ همان سطح است، ثبت مجدد ممنوع.
      - همین سوینگ (همان کندلِ شکل‌گیری) → قبلاً ثبت شده.
      - سوینگ قدیمی‌تر از آخرین مرگِ سطحِ هم‌قیمت → تاریخچه‌ی مصرف‌شده؛ ثبت مجدد ممنوع.
    بار اول (seed) همه‌ی سوینگ‌ها ثبت می‌شوند و شکست‌های تاریخی بی‌اعلان علامت می‌خورند."""
    if df is None or len(df) < 2 * order + 3:
        return
    synced_map = state.setdefault('synced_through', {t: None for t in TIMEFRAMES})
    synced = synced_map.get(tf)
    sh, sl = find_swings(df, order)
    kind_fa = {'high': 'سقف', 'low': 'کف'}
    for kind, swings in (('high', sh), ('low', sl)):
        for pos, price in swings:
            pk = round(price, 10)
            conf_idx = min(pos + order, len(df) - 1)
            conf_ts = df.index[conf_idx].isoformat()
            formed_ts = df.index[pos].isoformat()
            label = f"سوینگ {kind_fa[kind]} {tf.upper()}"
            if synced is not None and conf_ts <= synced:
                continue
            dup = False
            latest_death = None
            for lv in state['levels']:
                if round(lv['price'], 10) != pk or lv['label'] != label:
                    continue
                if not is_dead(lv):
                    dup = True; break
                if lv.get('formed') == formed_ts:
                    dup = True; break
                cb = max((st['close_break'] for st in lv['tf_states'].values() if st['close_break']), default=None)
                if cb and (latest_death is None or cb > latest_death):
                    latest_death = cb
            if not dup and latest_death and formed_ts <= latest_death:
                dup = True
            if dup:
                continue
            lv = {'id': state['next_id'], 'price': float(price),
                  'direction': 'up' if kind == 'high' else 'down',
                  'label': label, 'origin_tf': tf,
                  'formed': formed_ts, 'confirmed': conf_ts, 'added_at': now_iso(),
                  'tf_states': {t: _tf_state() for t in TIMEFRAMES}}
            for t in TIMEFRAMES:
                lv['tf_states'][t]['scanned_through'] = conf_ts  # رصد از لحظه‌ی تأیید سوینگ
            state['next_id'] += 1
            state['levels'].append(lv)
    synced_map[tf] = df.index[-1].isoformat()


def detect_new_events(state, tf_map, notify=True):
    """اسکن همه‌ی سطح‌های زنده در هر سه تایم‌فریم.
    notify=False → seed: شکست‌های تاریخی ثبت می‌شوند ولی اعلان نمی‌دهند."""
    events = []
    for lv in state['levels']:
        if is_dead(lv):
            continue
        level_events = []
        for tf in TIMEFRAMES:
            df = tf_map.get(tf)
            if df is None or len(df) < 5:
                continue
            ts_state = lv['tf_states'].setdefault(tf, _tf_state())
            if ts_state['close_break']:
                continue
            st_idx = _first_idx_after(df, ts_state['scanned_through'])
            res = scan_level(df, st_idx, lv['price'], lv['direction'])
            ts_state['scanned_through'] = df.index[-1].isoformat()
            if res['wick_idx'] is not None and ts_state['wick_break'] is None:
                ts_state['wick_break'] = df.index[res['wick_idx']].isoformat()
                if notify:
                    level_events.append(_make_event(lv, tf, df, res['wick_idx'], 'wick', res['wick_dir']))
            if res['close_idx'] is not None:
                ts_state['close_break'] = df.index[res['close_idx']].isoformat()
                if notify:
                    level_events.append(_make_event(lv, tf, df, res['close_idx'], 'close', res['close_dir']))
                break  # سطح مُرد — بقیه‌ی تایم‌فریم‌ها بی‌معنا
        events.extend(level_events)
    return events


def _make_event(lv, tf, df, idx, etype, direction):
    i = int(idx)
    return {'id': lv.get('id'), 'label': lv['label'], 'origin_tf': lv.get('origin_tf'),
            'formed': lv.get('formed'), 'confirmed': lv.get('confirmed'),
            'tf': tf, 'type': etype, 'direction': direction, 'price': lv['price'],
            'candle_time': df.index[i].isoformat(),
            'o': float(df['open'].values[i]), 'h': float(df['high'].values[i]),
            'l': float(df['low'].values[i]), 'c': float(df['close'].values[i])}


# ---------- بازبینی ۱۰۰٪ مکانیکی هر رخداد (روی داده‌ی خام) ----------
def verify_event(tf_map, lv, ev):
    """رخداد اعلام‌شده دوباره از صفر روی کندل‌های خام چک می‌شود — بدون اتکا به منطق ثبت.
    سه بررسی:
      ۱) عبور قیمت از سطح در همان کندل گزارش‌شده
      ۲) اولین عبورِ هم‌نوع بعد از فعال‌شدن سطح (کلوز → اولین کلوز عبورکننده؛ ویک → اولین سایه عبورکننده)
      ۳) اعتبار سطح: واقعاً سوینگ فرکتالی تأییدشده بوده
    خروجی: (ok, [(نام بررسی، نتیجه، جزئیات), ...])"""
    checks = []
    price = float(ev['price'])
    df = tf_map.get(ev['tf'])
    if df is None or len(df) == 0:
        return False, [('دسترسی به داده', False, 'داده‌ی تایم‌فریم در دسترس نیست')]
    ts = pd.Timestamp(ev['candle_time'])
    if ts not in df.index:
        return False, [('دسترسی به داده', False, 'کندل گزارش‌شده در داده‌ی فعلی نیست')]
    i = int(df.index.get_loc(ts))
    h = float(df['high'].values[i])
    l = float(df['low'].values[i])
    c = float(df['close'].values[i])
    up = ev['direction'] == 'up'
    side_fa = 'بالای سطح' if up else 'زیر سطح'
    # ۱) عبور در همان کندل — متن پیام هرگز < و > و & ندارد (پارسر HTML تلگرام)
    if ev['type'] == 'wick':
        crossed = (h > price) if up else (l < price)
        detail = f"{'H' if up else 'L'} {fmt_price(h if up else l)} {side_fa} {fmt_price(price)}"
    else:
        crossed = (c > price) if up else (c < price)
        detail = f"C {fmt_price(c)} {side_fa} {fmt_price(price)}"
    checks.append(('عبور قیمت از سطح در همان کندل', crossed, detail))
    # ۲) اولین عبورِ هم‌نوع بعد از فعال‌شدن سطح
    #    رخداد کلوز → اولین «کلوزِ» عبورکننده (عبور سایه قبلش طبیعی است و رخداد خودش را داشته)
    #    رخداد ویک  → اولین «سایه‌ی» عبورکننده (کلوزِ قبلی وجود ندارد وگرنه سطح مرده بود)
    first = True
    detail2 = 'هیچ کندلی قبل از آن هم‌نوعش از سطح عبور نکرده است'
    start_ts = lv.get('confirmed')
    if start_ts:
        st_idx = int(df.index.searchsorted(pd.Timestamp(start_ts), side='right'))
        for t in range(st_idx, i):
            hh = float(df['high'].values[t])
            ll = float(df['low'].values[t])
            cc = float(df['close'].values[t])
            if ev['type'] == 'close':
                early = (cc > price) if up else (cc < price)
            else:
                early = (hh > price) if up else (ll < price)
            if early:
                first = False
                detail2 = f"کندل {df.index[t].isoformat()} زودتر عبور کرده بود"
                break
    check2_name = 'اولین کلوزِ عبورکننده از سطح' if ev['type'] == 'close' else 'اولین سایه‌ی عبورکننده از سطح'
    checks.append((check2_name, first, detail2))
    # ۳) اعتبار سطح — بازمحاسبه‌ی فرکتال روی کندل‌های خام تایم‌فریم مبدأ
    odf = tf_map.get(lv.get('origin_tf') or ev['tf'])
    swing_ok, detail3 = True, 'کندل مبدأ خارج از پنجره‌ی داده — سطح با همان تعریف ثبت شده بود'
    if odf is not None and lv.get('formed') and pd.Timestamp(lv['formed']) in odf.index:
        j = int(odf.index.get_loc(pd.Timestamp(lv['formed'])))
        if j - SWING_ORDER >= 0 and j + SWING_ORDER < len(odf):
            hh = odf['high'].values
            ll = odf['low'].values
            if up:   # سوینگ سقف: از ۲ کندل قبل اکیداً بالاتر، از ۲ کندل بعد بالاتر یا مساوی
                swing_ok = (hh[j] > hh[j - 1] and hh[j] > hh[j - 2]
                            and hh[j] >= hh[j + 1] and hh[j] >= hh[j + 2])
            else:    # سوینگ کف: برعکس
                swing_ok = (ll[j] < ll[j - 1] and ll[j] < ll[j - 2]
                            and ll[j] <= ll[j + 1] and ll[j] <= ll[j + 2])
            detail3 = f"بازمحاسبه روی کندل‌های خام {lv['origin_tf'].upper()}" if lv.get('origin_tf') else 'بازمحاسبه روی داده‌ی خام'
        else:
            detail3 = 'کندل‌های تأیید سوینگ خارج از پنجره‌ی داده — سطح با همان تعریف ثبت شده بود'
    checks.append(('اعتبار سطح (سوینگ فرکتالی)', swing_ok, detail3))
    ok = all(bool(r) for _, r, _ in checks)
    return ok, checks


def count_line(state):
    td = state.get('total_detected', 0)
    tv = state.get('total_verified', 0)
    nf = len(state.get('verify_failures', []))
    s = (f"📈 شمارش از شروع: {fa(td)} شکست تشخیص داده شد — "
         f"{fa(tv)} تای آن بازبینی و ۱۰۰٪ تأیید شد.")
    if nf:
        s += f"\n⚠️ نیازمند بررسی: {fa(nf)} مورد (جزئیات در لاگ اجرا)."
    return s


# ---------- پیام‌ها ----------
# نام خوانا برای تایم‌فریم‌ها — در بدنه‌ی پیام از این استفاده می‌شود نه برچسب کوتاه
TF_FA_NAME = {'15m': '۱۵ دقیقه', '1h': '۱ ساعته', '4h': '۴ ساعته', '1d': 'روزانه (1D)'}


def _tf_short(tf):
    return {'1h': '1H', '4h': '4H', '1d': '1D'}.get(tf, tf.upper())


def event_message(ev, state):
    """ساختار پیام (واضح بدون نیاز به توضیح اضافه):
       تیتر = سطح (با تایم‌فریم مبدأ) + نوع رخداد
       بعد: «سطح چیست؟» → مبدأ و زمان سوینگ
       بعد: «رخداد کجا؟» → کندل تشخیص با تایم‌فریمِ خودش
       اگر مبدأ سطح و کندلِ تشخیص متفاوت‌اند، جمله‌ی «چرا کندل X؟» صریح توضیح می‌دهد."""
    level_tf = ev.get('origin_tf') or ev['tf']
    level_name = TF_FA_NAME.get(level_tf, _tf_short(level_tf))
    det_name = TF_FA_NAME.get(ev['tf'], _tf_short(ev['tf']))
    ttype = 'شکست کلوز' if ev['type'] == 'close' else 'شکست ویک'
    icon = '🔴' if ev['direction'] == 'down' else '🟢'
    d_fa = {'up': 'به سمت بالا', 'down': 'به سمت پایین'}.get(ev['direction'], ev['direction'])
    price = fmt_price(ev['price'])
    side_fa = 'بالای' if ev['direction'] == 'up' else 'زیر'
    lines = [
        f"{icon} <b>{ev['label']} | {price} | {ttype} {d_fa}</b>",
        "",
        "📍 <b>سطح چیست؟</b>",
        f"«{ev['label']}» در قیمت {price} — یعنی سوینگ {level_name}‌ی تأییدشده.",
    ]
    if ev.get('formed'):
        lines.append(f"این سوینگ در کندل {fmt_time_tehran(ev['formed'])} شکل گرفته و با ۲ کندل بعد تأیید شده است.")
    lines += [
        "",
        "⏱ <b>رخداد کجا؟</b>",
        f"روی کندل {det_name} بسته‌شده — {fmt_time_tehran(ev['candle_time'])}",
        f"OHLC کندل: O {fmt_price(ev['o'])} | H {fmt_price(ev['h'])} | L {fmt_price(ev['l'])} | C {fmt_price(ev['c'])}",
    ]
    if ev['type'] == 'close':
        lines.append(f"عبورکننده: قیمت بسته‌شدن {fmt_price(ev['c'])} — {side_fa} سطح {price}.")
    else:
        extreme = ev['h'] if ev['direction'] == 'up' else ev['l']
        w_fa = 'سایه‌ی بالا H' if ev['direction'] == 'up' else 'سایه‌ی پایین L'
        lines.append(f"عبورکننده: {w_fa} {fmt_price(extreme)} — {side_fa} سطح {price}.")
    if ev['tf'] != level_tf:
        lines += [
            "",
            f"🧭 <b>چرا کندل {det_name}؟</b> این سطح از سوینگ {level_name} آمده، اما هر سطح در هر سه تایم‌فریم (1H/4H/1D) رصد می‌شود؛ یعنی در نمای {det_name} این کندل اولین عبور از سطح بوده است.",
        ]
    lines += ["", "🚦 وضعیت: " + (
        "کندل پشت سطح بسته شد — شکست قطعی؛ سطح از رصد خارج شد."
        if ev['type'] == 'close'
        else "سایه از سطح گذشت ولی کلوز پشت سطح نبود — شکست هنوز قطعی نیست و سطح فعال مانده (اگر بعداً کلوز پشت سطح بیاید، پیام «شکست کلوز» می‌آید).")]
    lines += ["", "🔍 <b>بازبینی مکانیکی روی داده‌ی خام:</b>"]
    for name, res, detail in ev.get('checks', []):
        mark = '✅' if res else '❌'
        lines.append(f"{mark} {name}" + (f" — {detail}" if detail else ""))
    if ev.get('verified'):
        lines.append("نتیجه: تشخیص ۱۰۰٪ درست بود.")
    else:
        lines.append("نتیجه: این مورد نیازمند بررسی است — به شمارش تأیید اضافه نشد.")
    lines.append("")
    lines.append(count_line(state))
    return '\n'.join(lines)


def bootstrap_message(state):
    auto = state['levels']
    per = {tf: sum(1 for l in auto if l['origin_tf'] == tf) for tf in TIMEFRAMES}
    return (
        "⚙️ <b>سیستم رصد شکست سطح فعال شد</b> — XRP/USDT\n"
        "تایم‌فریم‌ها: 1H / 4H / 1D (روزانه)\n\n"
        f"سوینگ‌های خودکار ثبت شد: 1H: {fa(per['1h'])} سطح | 4H: {fa(per['4h'])} سطح | 1D: {fa(per['1d'])} سطح\n"
        "هر سطح در هر سه تایم‌فریم رصد می‌شود.\n"
        "در پیام‌ها: نام سطح همیشه تایم‌فریمِ ساخت سطح را نشان می‌دهد و کندلِ رخداد جداگانه اعلام می‌شود؛\n"
        "اگر این دو متفاوت باشند، پیام صریح توضیح می‌دهد.\n\n"
        "تعریف‌ها: سطح = سوینگ تأییدشده‌ی فرکتالی؛ "
        "شکست ویک = عبور سایه از سطح؛ شکست کلوز = بسته‌شدن کندل پشت سطح.\n"
        "شکست‌های تاریخیِ قبل از این لحظه اطلاع داده نمی‌شوند — شمارش از صفر شروع می‌شود.\n\n"
        "هر رخداد اعلام‌شده دوباره روی داده‌ی خام بازبینی می‌شود و شمارش تأییدها در پیام می‌آید.\n"
        "فقط گزارش و پاسخ به دستور — بدون ترید. بدون هیچ اندیکاتور — فقط high/low/close.")


def status_report(state, tf_map):
    lines = [f"📊 <b>وضعیت رصد شکست سطح — {SYMBOL_DISPLAY}</b>", ""]
    for tf in TIMEFRAMES:
        df = tf_map.get(tf)
        if df is not None and len(df) > 0:
            lines.append(f"{tf.upper()}: آخرین کندل بسته‌شده {fmt_time_tehran(df.index[-1])} — "
                         f"close {fmt_price(float(df['close'].values[-1]))}")
    lv = state['levels']
    act = [l for l in lv if not is_dead(l)]
    lines.append("")
    lines.append(f"سطح فعال: {fa(len(act))} | کل رجیستری (فعال+بسته): {fa(len(lv))}")
    le = state.get('last_events', [])
    if le:
        lines.append("")
        lines.append("آخرین رخدادها:")
        for ev in le[-5:]:
            ttype = 'کلوز' if ev['type'] == 'close' else 'ویک'
            d_fa = 'به سمت بالا' if ev['direction'] == 'up' else 'به سمت پایین'
            tf_fa = _tf_short(ev['tf'])
            lines.append(f"• {ev['label']} — {fmt_price(ev['price'])} — شکست {ttype} {d_fa} روی کندل {tf_fa} — "
                         f"{fmt_time_tehran(ev['candle_time'])} "
                         f"({'تأیید شد' if ev.get('verified') else 'نیازمند بررسی'})")
    else:
        lines.append("رخدادی ثبت نشده.")
    lines.append("")
    lines.append(count_line(state))
    return '\n'.join(lines)


def suppress_wick_if_close(events):
    """اگر در یک ران برای یک سطح هم ویک و هم کلوز رخ داد → فقط کلوز (رویداد قاطع)."""
    closed_keys = {(round(e['price'], 10), e['label']) for e in events if e['type'] == 'close'}
    return [e for e in events if e['type'] == 'close' or (round(e['price'], 10), e['label']) not in closed_keys]


def prune_registry(state, keep_days=PRUNE_DAYS):
    """حذف سطح‌های مرده‌ی قدیمی برای سبک ماندن state؛ آخرین سطحِ مرده‌ی هر (قیمت، برچسب) می‌ماند."""
    cutoff = (datetime.now(timezone.utc) - timedelta(days=keep_days)).isoformat()
    latest_death = {}
    for lv in state['levels']:
        if is_dead(lv):
            cb = max((st['close_break'] for st in lv['tf_states'].values() if st['close_break']), default=None)
            if cb:
                key = (round(lv['price'], 10), lv['label'])
                if key not in latest_death or cb > latest_death[key]:
                    latest_death[key] = cb

    def keep(lv):
        if not is_dead(lv):
            return True
        cb = max((st['close_break'] for st in lv['tf_states'].values() if st['close_break']), default=None)
        if not cb:
            return True
        key = (round(lv['price'], 10), lv['label'])
        if latest_death.get(key) == cb:
            return True
        return cb > cutoff

    state['levels'] = [lv for lv in state['levels'] if keep(lv)]


# ---------- ارسال تلگرام (فقط ارسال — هیچ پیامی خوانده نمی‌شود) ----------
def _tg_send_chunk(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("\n" + "=" * 50 + "\n[DRY RUN]\n" + text + "\n" + "=" * 50)
        return True
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        r = requests.post(url, data={'chat_id': TELEGRAM_CHAT_ID, 'text': text, 'parse_mode': 'HTML'}, timeout=30)
        if r.status_code == 200:
            return True
        # دفاع اضافه: اگر هر دلیلی پارسر HTML متن را نپذیرفت، همان متن را بدون فرمت بفرست
        if r.status_code == 400:
            r2 = requests.post(url, data={'chat_id': TELEGRAM_CHAT_ID, 'text': text}, timeout=30)
            if r2.status_code == 200:
                logger.warning("پیام بدون فرمت HTML ارسال شد (پارسر HTML متن را نپذیرفت)")
                return True
        logger.error(f"تلگرام {r.status_code}: {r.text[:200]}")
        return False
    except Exception as e:
        logger.error(f"خطا: {e}")
        return False


def send_telegram(message):
    if len(message) <= TG_MAX_LEN:
        ok = _tg_send_chunk(message)
        if ok:
            logger.info("پیام ارسال شد")
        return ok
    lines = message.split('\n')
    chunks = []
    cur = ''
    for ln in lines:
        cand = (cur + '\n' + ln) if cur else ln
        if len(cand) > TG_MAX_LEN and cur:
            chunks.append(cur)
            cur = ln
        else:
            cur = cand
    if cur:
        chunks.append(cur)
    ok = sum(1 for i, c in enumerate(chunks)
             if _tg_send_chunk((f'({i + 1}/{len(chunks)}) ' if len(chunks) > 1 else '') + c))
    logger.info(f"ارسال: {ok}/{len(chunks)} بخش")
    return ok == len(chunks)


# ---------- دستورهای تلگرام (دوطرفه — فقط پیام‌های متنیِ چتِ ثبت‌شده) ----------
FA_TO_EN_DIGITS = str.maketrans('۰۱۲۳۴۵۶۷۸۹', '0123456789')
# ترتیب مهم است: اولویت تطبیق 15 دقیقه → 4 ساعته → 1 ساعته → روزانه
TF_PATTERNS = (
    ('15m', re.compile(r'15\s*(m\b|دقیقه)|(^|\D)15m')),
    ('4h', re.compile(r'4\s*(h\b|ساعته)|(^|\D)4h|چهار\s*ساعته')),
    ('1h', re.compile(r'1\s*(h\b|ساعته)|(^|\D)1h|یک\s*ساعته|ساعته')),
    ('1d', re.compile(r'1\s*(d\b|روزه\b|روزانه)|(^|\D)1d|روزانه|دیلی|یک\s*روزه')),
)
HELP_TEXT = (
    "🤖 دستورها — کافیست به همین بوت بنویسی:\n"
    "• «بررسی 15 دقیقه» / «بررسی 1 ساعته» / «بررسی 4 ساعته» / «بررسی روزانه»\n"
    "  → ناحیه‌های قیمتی همان تایم‌فریم (سطوحِ نزدیک به‌هم یک ناحیه می‌شوند) بالای و زیر قیمت،\n"
    "    و وضعیت هر ناحیه در یک جمله: شکسته به سمت بالا / شکسته به سمت پایین / پابرجا\n"
    "• «وضعیت» → گزارش کلی رصد (کندل‌ها، سطح‌های فعال، آخرین رخدادها، شمارش)\n"
    "پاسخ با ران بعدی کرون می‌رسد — حداکثر ~۱۵ دقیقه.\n"
    "فقط پیام‌های متنی همین چت خوانده می‌شوند؛ هیچ محتوای دیگری پردازش نمی‌شود.")


def _norm_text(text):
    t = text.lower().translate(FA_TO_EN_DIGITS).replace('\u200c', ' ')
    return ' '.join(t.split())


def parse_command(text):
    """خروجی: ('check', tf) | ('status',) | ('help',)"""
    t = _norm_text(text)
    if not t:
        return ('help',)
    if 'وضعیت' in t or 'status' in t:
        return ('status',)
    for tf, pat in TF_PATTERNS:
        if pat.search(t):
            return ('check', tf)
    return ('help',)


# ---------- گروه‌بندی ناحیه‌ای سطوح (پاسخ ساده به دستور «بررسی») ----------
# سطوحی که فاصله‌ی قیمتی‌شان کمتر از این درصد باشد → یک «ناحیه» (به‌جای چند عدد جدا)
ZONE_GAP_PCT = 0.5

STATUS_FA = {
    'broken_up': 'شکسته به سمت بالا',
    'broken_down': 'شکسته به سمت پایین',
    'wick': 'سایه خورده — پابرجا',
    'intact': 'دست‌نخورده',
}


def _cluster_zones(levels, gap_pct=None):
    """سطوحِ مرتب‌شده بر اساس قیمت را به ناحیه‌گروه می‌کند: هر سطح با سطحِ قبلی مقایسه می‌شود؛
    اگر فاصله‌ی نسبی‌شان ≤ gap_pct درصد باشد در همان ناحیه می‌مانند (گروه‌بندی زنجیره‌ای)."""
    if not levels:
        return []
    gap_pct = ZONE_GAP_PCT if gap_pct is None else gap_pct
    zones, cur = [], [levels[0]]
    for lv in levels[1:]:
        gap = abs(lv['price'] - cur[-1]['price']) / cur[-1]['price'] * 100.0
        if gap <= gap_pct:
            cur.append(lv)
        else:
            zones.append(cur)
            cur = [lv]
    zones.append(cur)
    return zones


def _zone_verdict(members):
    """وضعیت یک ناحیه در یک جمله — شکسته‌ها اول، بعد پابرجاها."""
    n = len(members)
    bu = sum(1 for x in members if x['status'] == 'broken_up')
    bd = sum(1 for x in members if x['status'] == 'broken_down')
    wk = sum(1 for x in members if x['status'] == 'wick')
    it = sum(1 for x in members if x['status'] == 'intact')
    parts = []
    if bu == n:
        parts.append(STATUS_FA['broken_up'])
    elif bu:
        parts.append(f"{fa(bu)} سطح {STATUS_FA['broken_up']}")
    if bd == n:
        parts.append(STATUS_FA['broken_down'])
    elif bd:
        parts.append(f"{fa(bd)} سطح {STATUS_FA['broken_down']}")
    held = wk + it
    if held:
        if held == n and wk == 0:
            parts.append('دست‌نخورده')
        elif held == n and it == 0:
            parts.append(STATUS_FA['wick'])
        elif wk:
            parts.append(f"{fa(held)} سطح پابرجا ({fa(wk)} سایه خورده)")
        else:
            parts.append(f"{fa(held)} سطح دست‌نخورده")
    return '، '.join(parts)


def check_report(tf):
    """گزارش ناحیه‌های قیمتی یک تایم‌فریم روی داده‌ی خام — همان تعریف رصد خودکار
    (سوینگ فرکتالی order=2، بافر صفر، فقط کندل بسته‌شده).
    سطوحِ نزدیک به‌هم (فاصله ≤ ZONE_GAP_PCT درصد) یک «ناحیه» می‌شوند و وضعیت هر ناحیه
    در یک جمله می‌آید: شکسته به سمت بالا / شکسته به سمت پایین / پابرجا.
    جهت شکست از تعریف رصد می‌آید: سوینگ سقف = کلوز بالای سطح، سوینگ کف = کلوز زیر سطح.
    تایم‌فریم 15m فقط همین‌جا (با دستور) بررسی می‌شود و جزو رصد خودکار نیست."""
    df = fetch_klines(tf, limit=LOOKBACK)
    if df is None or len(df) < SWING_ORDER * 2 + 3:
        return f"⚠️ دریافت داده‌ی {tf.upper()} ناموفق یا ناکافی بود — با ران بعدی دوباره امتحان کن."
    fa_name = TF_FA_NAME.get(tf, tf.upper())
    close = float(df['close'].values[-1])
    sh, sl = find_swings(df)
    entries = []
    for swings, direction in ((sh, 'up'), (sl, 'down')):
        for pos, price in swings:
            conf_idx = min(pos + SWING_ORDER, len(df) - 1)
            res = scan_level(df, conf_idx, float(price), direction)
            if res['close_idx'] is not None:
                status = 'broken_up' if direction == 'up' else 'broken_down'
            elif res['wick_idx'] is not None:
                status = 'wick'
            else:
                status = 'intact'
            entries.append({'price': float(price), 'status': status,
                            'dist': abs(float(price) - close)})
    above = sorted((e for e in entries if e['price'] > close), key=lambda e: e['dist'])[:4]
    below = sorted((e for e in entries if e['price'] < close), key=lambda e: e['dist'])[:4]
    above.sort(key=lambda e: e['price'])    # نزدیک‌ترین به قیمت اول
    below.sort(key=lambda e: -e['price'])   # نزدیک‌ترین به قیمت اول
    lines = [f"📋 <b>بررسی {fa_name} — {SYMBOL_DISPLAY}</b>", "",
             f"آخرین کندل بسته‌شده: {fmt_time_tehran(df.index[-1])} — close {fmt_price(close)}", ""]
    any_broken = any(e['status'] in ('broken_up', 'broken_down') for e in above + below)
    for title, group in (("⬆️ بالای قیمت:", above), ("⬇️ زیر قیمت:", below)):
        lines.append(f"<b>{title}</b>")
        if not group:
            lines.append("• ناحیه‌ای در پنجره‌ی ۱۰۰۰ کندلی وجود ندارد.")
        for zone in _cluster_zones(group):
            n = len(zone)
            if n == 1:
                head = f"سطح {fmt_price(zone[0]['price'])}"
            else:
                lo = min(z['price'] for z in zone)
                hi = max(z['price'] for z in zone)
                head = f"ناحیه {fmt_price(lo)} تا {fmt_price(hi)} ({fa(n)} سطح)"
            lines.append(f"• {head} — {_zone_verdict(zone)}")
        lines.append("")
    if any_broken:
        lines.append("راهنما: «شکسته به سمت بالا» = کلوز بالای سطح | «شکسته به سمت پایین» = کلوز زیر سطح | پابرجا = هیچ کلوزی از سطح نگذشته.")
    lines.append("تعریف: سوینگ فرکتالی order=2، بافر صفر، فقط کندل بسته‌شده — همان تعریف رصد خودکار.")
    if tf == '15m':
        lines.append("تایم‌فریم 15 دقیقه فقط با همین دستور بررسی می‌شود و جزو رصد خودکار نیست.")
    return '\n'.join(lines)


def fetch_updates(offset):
    """getUpdates با آفست — فقط پیام‌های متنی. خروجی: لیست آپدیت‌ها، یا None یعنی این ران دستور نادیده شود."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return []
    try:
        r = requests.get(f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/getUpdates",
                         params={'offset': int(offset), 'timeout': 0, 'allowed_updates': '["message"]'},
                         timeout=25)
    except requests.exceptions.RequestException as e:
        logger.warning(f"getUpdates ناموفق: {e}")
        return None
    if r.status_code == 409:
        logger.warning("getUpdates تداخل — روی بوت webhook فعال است؛ دستورها این ران نادیده شد")
        return None
    if r.status_code != 200:
        logger.warning(f"getUpdates {r.status_code} — دستورها نادیده شد")
        return None
    return r.json().get('result', [])


def handle_commands(state, tf_map):
    """پاسخ به دستورهای معلق کاربر — قبل از منطق تشخیص اجرا می‌شود.
    فقط پیام‌های متنیِ چتِ ثبت‌شده پردازش می‌شوند؛ بقیه فقط با آفست رد می‌شوند.
    آفست فقط وقتی جلو می‌رود که همه‌ی پاسخ‌ها موفق ارسال شده باشند —
    وگرنه ران بعدی کل دسته دوباره تلاش می‌شود (پاسخ ممکن است یک‌بار تکرار شود؛ هیچ دستوری بی‌جواب نمی‌ماند)."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        return
    offset = int(state.get('last_update_id') or 0) + 1
    updates = fetch_updates(offset)
    if updates is None or not updates:
        return
    max_id, all_sent = 0, True
    for u in updates:
        uid = int(u.get('update_id') or 0)
        if uid > max_id:
            max_id = uid
        msg = u.get('message') or {}
        chat = str((msg.get('chat') or {}).get('id', ''))
        text = (msg.get('text') or '').strip()
        if chat != str(TELEGRAM_CHAT_ID).strip() or not text:
            continue   # پیام چت دیگر یا غیرمتنی — نادیده
        cmd = parse_command(text)
        if cmd[0] == 'check':
            reply = check_report(cmd[1])
        elif cmd[0] == 'status':
            reply = status_report(state, tf_map) if state.get('initialized') \
                else "سیستم هنوز فعال نشده — با ران بعدی کرون seed می‌شود و بعد جواب می‌دهم."
        else:
            reply = HELP_TEXT
        if not send_telegram(reply):
            all_sent = False
            logger.warning("پاسخ دستور ارسال نشد — ران بعدی دوباره تلاش می‌شود")
    if all_sent and max_id:
        state['last_update_id'] = max_id


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE) as f:
                st = json.load(f)
            if st.get('version') == STATE_VERSION:
                st.setdefault('pending', [])
                return st
            logger.info("state قدیمی و ناسازگار — از صفر seed می‌شود")
        except Exception:
            pass
    return new_state()


def save_state(state):
    # نوشتن اتمیک: کرش وسط نوشتن هرگز state را خراب نمی‌کند
    tmp = STATE_FILE + '.tmp'
    with open(tmp, 'w') as f:
        json.dump(state, f, indent=2, ensure_ascii=False)
    os.replace(tmp, STATE_FILE)


# ---------- main ----------
def main():
    state = load_state()
    force = os.getenv('FORCE', '').strip().lower() in ('1', 'true', 'yes')

    logger.info(f"دریافت داده‌ی {SYMBOL_DISPLAY} ({' / '.join(TIMEFRAMES)})...")
    tf_map = {tf: fetch_klines(tf) for tf in TIMEFRAMES}
    bad = [tf for tf, df in tf_map.items() if df is None or len(df) < 250]
    if bad:
        logger.error(f"داده‌ی ناکافی: {bad}")
        send_telegram(f"⚠️ خطا در دریافت داده‌ی {SYMBOL_DISPLAY} ({', '.join(bad).upper()}) — ران بعدی دوباره تلاش می‌شود.")
        sys.exit(1)
    logger.info(" | ".join(f"{tf.upper()}: {len(df)} کندل" for tf, df in tf_map.items()))

    # دستورهای معلق کاربر — خطای این بخش هرگز منطق تشخیص را متوقف نمی‌کند
    try:
        handle_commands(state, tf_map)
    except Exception as e:
        logger.warning(f"پردازش دستورها خطا داد: {e}")

    if not state.get('initialized'):
        # seed: ثبت سوینگ‌ها و ثبت بی‌اعلانِ شکست‌های تاریخی
        for tf in TIMEFRAMES:
            sync_auto_levels(state, tf, tf_map[tf])
        detect_new_events(state, tf_map, notify=False)
        state['initialized'] = True
        save_state(state)   # اول ذخیره — اگر ارسال قطع شد، بار اول دوباره تکرار نمی‌شود
        send_telegram(bootstrap_message(state))
        logger.info("سیستم seed شد")
    else:
        # ترتیب: اول تشخیص (مرگ‌ها ثبت شوند) بعد سینک (سوینگ جدید با مرگ‌های به‌روز طبقه‌بندی شود)
        events = detect_new_events(state, tf_map, notify=True)
        for tf in TIMEFRAMES:
            sync_auto_levels(state, tf, tf_map[tf])
        events = suppress_wick_if_close(events)

        announced = []
        for ev in events:
            lv = next((l for l in state['levels'] if l.get('id') == ev.get('id')), None)
            if lv is None:
                continue
            ok, checks = verify_event(tf_map, lv, ev)
            state['total_detected'] += 1
            if ok:
                state['total_verified'] += 1
            else:
                state.setdefault('verify_failures', []).append({
                    'at': now_iso(), 'tf': ev['tf'], 'label': ev['label'],
                    'candle': ev['candle_time'],
                    'failed': [n for n, r, _ in checks if not r]})
                state['verify_failures'] = state['verify_failures'][-20:]
                logger.warning(f"بازبینی رد شد: {ev['label']} {ev['tf']} — "
                               f"{[n for n, r, _ in checks if not r]}")
            ev['verified'] = ok
            ev['checks'] = [[n, bool(r), d] for n, r, d in checks]
            announced.append(ev)

        if announced:
            state.setdefault('last_events', []).extend(
                [{'id': ev['id'], 'label': ev['label'], 'tf': ev['tf'], 'type': ev['type'],
                  'direction': ev['direction'], 'price': ev['price'],
                  'candle_time': ev['candle_time'], 'verified': ev['verified']}
                 for ev in announced])
            state['last_events'] = state['last_events'][-30:]
            logger.info(f"رخداد جدید: {len(announced)}")

        # صف ارسال — هر رخداد پیام تکی خودش را دارد؛ ترتیب: ذخیره، ارسال، حذف از صف، ذخیره
        # نتیجه: شکست ارسال تلگرام یا کرش وسط ران = هیچ گزارشی گم نمی‌شود و هیچ گزارشی دوباره تکرار نمی‌شود
        queue = state.setdefault('pending', [])
        queue.extend(announced)
        if state['pending']:
            logger.info(f"صف ارسال: {len(state['pending'])} رخداد")
        save_state(state)
        for ev in list(queue):
            if send_telegram(event_message(ev, state)):
                state['pending'] = [e for e in state['pending'] if e is not ev]
                save_state(state)
            else:
                logger.warning("ارسال ناموفق — ران بعدی دوباره تلاش می‌شود")
        if state['pending']:
            logger.info(f"معوق: {len(state['pending'])} رخداد برای ارسال مجدد در ران بعدی")

    if force:
        send_telegram(status_report(state, tf_map))

    prune_registry(state)
    save_state(state)
    logger.info(f"انجام شد — شمارش: {state['total_detected']} تشخیص / {state['total_verified']} تأیید")


if __name__ == '__main__':
    main()
