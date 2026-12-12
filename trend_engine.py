# -*- coding: utf-8 -*-
"""
موتور داده/اندیکاتور برای ایجنت ensemble XRP/USDT — Binance (عمومی، بدون کلید).
اندیکاتورها: EMA20/50/200, RSI, ATR, ADX/DMI, Supertrend, range20, vol20, swings.
همه روی کندل‌های کاملاً بسته‌شده (بدون lookahead).
"""
import os, json, logging
import numpy as np
import pandas as pd
import requests
from datetime import datetime, timezone, timedelta
from numpy.lib.stride_tricks import sliding_window_view

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

SYMBOL = "XRPUSDT"
SYMBOL_DISPLAY = "XRP/USDT"
BINANCE_ENDPOINTS = [
    "https://api.binance.com",
    "https://data-api.binance.vision",
    "https://api-gcp.binance.com",
    "https://api1.binance.com",
]

FA_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')


def fa(x):
    return str(x).translate(FA_DIGITS)


def fetch_klines(interval='15m', limit=500):
    """دریافت کندل‌های XRP از Binance. فقط کندل‌های کاملاً بسته‌شده."""
    params = {'symbol': SYMBOL, 'interval': interval, 'limit': min(limit, 1000)}
    data = None
    for base in BINANCE_ENDPOINTS:
        try:
            r = requests.get(f"{base}/api/v3/klines", params=params, timeout=20)
            if r.status_code == 200:
                data = r.json(); break
        except requests.exceptions.RequestException:
            continue
    if data is None:
        logger.error("همه endpoint ها شکست خوردند")
        return None
    cols = ['open_time','open','high','low','close','volume','close_time','qv','trades','tbv','tbq','ig']
    df = pd.DataFrame(data, columns=cols)
    for c in ['open','high','low','close','volume','taker_buy_volume' if 'taker_buy_volume' in cols else 'tbv']:
        pass
    for c in ['open','high','low','close','volume']:
        df[c] = df[c].astype(float)
    df['close_time_ms'] = df['close_time'].astype(np.int64)
    df['open_time'] = pd.to_datetime(df['open_time'], unit='ms')
    df = df.set_index('open_time')
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    df = df[df['close_time_ms'] <= now_ms].copy()
    return df


def _ema(s, n): return s.ewm(span=n, adjust=False).mean()
def _wilder(s, n): return s.ewm(alpha=1.0/n, adjust=False).mean()


def compute_indicators(df):
    df = df.copy()
    df['ema20'] = _ema(df['close'], 20)
    df['ema50'] = _ema(df['close'], 50)
    df['ema200'] = _ema(df['close'], 200)
    delta = df['close'].diff()
    gain = delta.clip(lower=0); loss = (-delta).clip(lower=0)
    rs = _wilder(gain, 14) / _wilder(loss, 14).replace(0, np.nan)
    df['rsi'] = 100 - 100/(1+rs)
    prev_c = df['close'].shift(1)
    tr = pd.concat([df['high']-df['low'], (df['high']-prev_c).abs(), (df['low']-prev_c).abs()], axis=1).max(axis=1)
    df['atr'] = _wilder(tr, 14)
    up = df['high'] - df['high'].shift(1)
    dn = df['low'].shift(1) - df['low']
    pdm = pd.Series(np.where((up>dn)&(up>0), up, 0.0), index=df.index)
    mdm = pd.Series(np.where((dn>up)&(dn>0), dn, 0.0), index=df.index)
    tr14 = _wilder(tr, 14)
    df['plus_di'] = 100 * _wilder(pdm, 14) / tr14.replace(0, np.nan)
    df['minus_di'] = 100 * _wilder(mdm, 14) / tr14.replace(0, np.nan)
    di_sum = (df['plus_di'] + df['minus_di']).replace(0, np.nan)
    dx = 100 * (df['plus_di'] - df['minus_di']).abs() / di_sum
    df['adx'] = _wilder(dx.fillna(0), 14)
    h, l, c = df['high'].values, df['low'].values, df['close'].values
    atr_a = df['atr'].values; n = len(c); hl2 = (h+l)/2.0
    bu = hl2 + 3*atr_a; bl = hl2 - 3*atr_a
    fu = np.full(n, np.nan); fl = np.full(n, np.nan); d = np.ones(n, dtype=int)
    for i in range(n):
        if np.isnan(atr_a[i]):
            if i > 0:
                d[i] = d[i-1]
                fu[i] = fu[i-1] if not np.isnan(fu[i-1]) else hl2[i]
                fl[i] = fl[i-1] if not np.isnan(fl[i-1]) else hl2[i]
            continue
        if i == 0 or np.isnan(fu[i-1]):
            fu[i], fl[i], d[i] = bu[i], bl[i], 1; continue
        fu[i] = bu[i] if (bu[i] < fu[i-1] or c[i-1] > fu[i-1]) else fu[i-1]
        fl[i] = bl[i] if (bl[i] > fl[i-1] or c[i-1] < fl[i-1]) else fl[i-1]
        d[i] = (-1 if c[i] < fl[i] else 1) if d[i-1] == 1 else (1 if c[i] > fu[i] else -1)
    df['st_dir'] = d
    df['st_flip'] = pd.Series(d, index=df.index).diff()
    df['range20_high'] = df['high'].rolling(20).max().shift(1)
    df['range20_low'] = df['low'].rolling(20).min().shift(1)
    df['vol20_avg'] = df['volume'].rolling(20).mean().shift(1)
    return df


def find_swings(df, order=2):
    h = df['high'].values; l = df['low'].values; n = len(h); w = 2*order + 1
    if n < w: return [], []
    wh = sliding_window_view(h, w); wl = sliding_window_view(l, w)
    centers = np.arange(n - w + 1) + order
    shm = (h[centers] == wh.max(axis=1)) & (wh.argmax(axis=1) == order)
    slm = (l[centers] == wl.min(axis=1)) & (wl.argmin(axis=1) == order)
    sh = [(int(i), float(h[i])) for i in centers[shm]]
    sl = [(int(i), float(l[i])) for i in centers[slm]]
    return sh, sl


def recent_15m_extremes(since_dt):
    """بالاترین high و پایین‌ترین low کندل‌های ۱۵m بسته‌شده بعد از since_dt.
    برای hit-detection کامل (حفره skip اسلات کرون)."""
    try:
        df = fetch_klines('15m', 12)
        if df is None or len(df) == 0:
            return None, None
        since_utc = since_dt.astimezone(timezone.utc) if since_dt.tzinfo else since_dt
        sub = df[df.index >= pd.Timestamp(since_utc)]
        if len(sub) == 0:
            sub = df
        return float(sub['high'].max()), float(sub['low'].min())
    except Exception:
        return None, None


TEHRAN_TZ = timezone(timedelta(hours=3, minutes=30))


def tehran_now():
    return datetime.now(TEHRAN_TZ)


def get_market_state():
    """دریافت داده‌ی لایو ۱۵m + اندیکاتورها + swings + قیمت لحظه‌ای.
    برمی‌گرداند dict با df، sh، sl، price، change_24h."""
    df = fetch_klines('15m', 500)
    if df is None or len(df) < 250:
        return {'error': 'داده ناکافی'}
    df = compute_indicators(df)
    sh, sl = find_swings(df, order=2)
    price_now = float(df['close'].iloc[-1])
    # تغییر ۲۴ساعته: ۹۶ کندل ۱۵m قبل
    change_24h = 0.0
    if len(df) >= 96:
        prev = float(df['close'].iloc[-96])
        if prev > 0:
            change_24h = round((price_now / prev - 1) * 100, 2)
    return {
        'df': df, 'sh': sh, 'sl': sl,
        'price': {'last': price_now, 'change_24h_pct': change_24h},
        'last_close': float(df['close'].iloc[-1]),
        'last_high': float(df['high'].iloc[-1]),
        'last_low': float(df['low'].iloc[-1]),
        'atr': float(df['atr'].iloc[-1]) if not pd.isna(df['atr'].iloc[-1]) else None,
        'close_time': str(df.index[-1]),
    }
