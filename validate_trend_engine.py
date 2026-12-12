# -*- coding: utf-8 -*-
"""
اعتبارسنجی تاریخی mean-reversion — با همان کد live (meanrev_agent.h2_signal).
تضمین: backtest با کد live یکسان است (causal، بدون lookahead).
"""
import sys, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
os.chdir(os.path.dirname(os.path.abspath(__file__)))

import numpy as np, pandas as pd, requests
from trend_engine import compute_indicators, BINANCE_ENDPOINTS, SYMBOL
from meanrev_agent import h2_signal, ATR_STOP_MULT, RRR, RSI_OVERBOUGHT, RSI_OVERSOLD, DIST_ATR_MIN


def fetch_history(interval='15m', total=10000):
    frames = []; end = None
    while sum(len(f) for f in frames) < total:
        params = {'symbol': SYMBOL, 'interval': interval, 'limit': 1000}
        if end: params['endTime'] = end
        data = None
        for base in BINANCE_ENDPOINTS:
            try:
                r = requests.get(f"{base}/api/v3/klines", params=params, timeout=20)
                if r.status_code == 200: data = r.json(); break
            except Exception: continue
        if not data: break
        cols = ['open_time','open','high','low','close','volume','close_time','qv','tr','tbv','tbq','ig']
        df = pd.DataFrame(data, columns=cols)
        for c in ['open','high','low','close','volume']: df[c] = df[c].astype(float)
        df['open_time'] = pd.to_datetime(df['open_time'], unit='ms')
        df = df.set_index('open_time')
        frames.append(df)
        if len(df) < 1000: break
        end = int(df.index[0].timestamp()*1000) - 1
    if not frames: return None
    df = pd.concat(frames).sort_index()
    return df[~df.index.duplicated(keep='last')]


def simulate(df, horizon=12):
    """برای هر کندل t، h2_signal(df) را با at_index=t صدا بزن. causal."""
    c = df['close'].values; h = df['high'].values; l = df['low'].values; a = df['atr'].values
    n = len(c)
    wins = losses = bes = 0; total_r = 0.0
    trades = []
    for t in range(200, n - 1):
        sig = h2_signal(df, at_index=t)
        if sig is None:
            continue
        trades.append((t, sig['side']))
    for (t, side) in trades:
        if t + horizon >= n or t < 200:
            continue
        e = c[t]; sd = ATR_STOP_MULT * a[t]
        if not (sd > 0 and e > 0):
            continue
        stop = e - sd if side == 'LONG' else e + sd
        tp = e + RRR * sd if side == 'LONG' else e - RRR * sd
        out = None; er = 0.0
        for j in range(t+1, min(t+1+horizon, n)):
            if side == 'LONG':
                hs = l[j] <= stop; hp = h[j] >= tp
            else:
                hs = h[j] >= stop; hp = l[j] <= tp
            if hs: out = 'loss'; er = -1.0; break
            if hp: out = 'win'; er = RRR; break
        if out is None:
            ep = c[min(t+horizon, n-1)]
            r = (ep-e)/sd if side == 'LONG' else (e-ep)/sd
            r = max(-1.0, min(RRR, r)); er = r
            out = 'win' if r >= 0.3 else ('loss' if r <= -0.3 else 'be')
        if out == 'win': wins += 1
        elif out == 'loss': losses += 1
        else: bes += 1
        total_r += er
    total = wins + losses + bes
    if total == 0:
        return {'n': 0, 'trades': 0}
    dec = wins + losses
    return {'n': total, 'trades': len(trades), 'win': wins, 'loss': losses, 'be': bes,
            'win_rate': round(wins/total*100, 1),
            'decisive_rate': round(wins/dec*100, 1) if dec else 0,
            'ev_R': round(total_r/total, 3)}


def main():
    print("="*72)
    print(f"🔬 اعتبارسنجی mean-reversion XRP — RSI {RSI_OVERBOUGHT}/{RSI_OVERSOLD} + dist ≥ {DIST_ATR_MIN}×ATR")
    print("="*72)
    print("دریافت داده...")
    df = fetch_history('15m', 10000)
    if df is None or len(df) < 1000:
        print("✗ داده ناکافی"); return
    print(f"15m: {len(df)} کندل ({df.index[0]} → {df.index[-1]})")
    df = compute_indicators(df)
    print("محاسبه سیگنال‌ها و شبیه‌سازی (causal)...")
    res = simulate(df)
    print()
    print(f"سیگنال‌ها: {res['trades']}")
    print(f"معاملات معتبر: {res['n']}")
    print(f"برد: {res['win']} | باخت: {res['loss']} | سر به سر: {res['be']}")
    print(f"نرخ برد: {res['win_rate']}٪ | قطعی: {res['decisive_rate']}٪")
    print(f"EV: {res['ev_R']:+.3f}R/trade")
    print()
    # split: اخیر vs قدیمی
    n = len(df); mid = n - 3000
    print(f"--- split test ---")
    for label, lo, hi in [('FULL', 0, n), ('OLDER', 0, mid), ('RECENT ۳۱ روز', mid, n)]:
        sub = df.iloc[lo:hi].copy()
        if len(sub) < 300: continue
        # re-compute indicators on sub (need warmup)
        r = simulate(sub)
        if r['n']:
            print(f"  {label}: n={r['n']} قطعی={r['decisive_rate']}٪ EV={r['ev_R']:+.3f}R")
    print(f"\nخط سر به سر 1:2 R:R = 33.3٪ قطعی.")


if __name__ == '__main__':
    main()
