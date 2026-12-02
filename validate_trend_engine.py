# -*- coding: utf-8 -*-
"""
اعتبارسنجی تاریخی موتور روند + ساخت جدول کالیبراسیون
Trend Engine Historical Validation + Calibration Table

هر فراخوان روند در گذشته شبیه‌سازی می‌شود (فقط کندل‌های بسته‌شده، بدون lookahead):
  - سیگنال در بسته‌شدن کندل t
  - نتیجه در بسته‌شدن کندل t+2 (افق = 2 کندل همان تایم‌فریم)
  - UP موفق اگر close[t+2] > close[t]
  - DOWN موفق اگر close[t+2] < close[t]
  - NEUTRAL موفق اگر |تغییر| < 1×ATR (قیمت واقعاً بسته ماند)

هم‌راستایی روزانه (برای 4h/1h/15m): در لحظه‌ی کندل t، فقط کندل روزانه‌ای استفاده
می‌شود که close_time آن قبل از open_time کندل t باشد (کاملاً causal).

خروجی: calibration.json → درصدی که در پیام‌ها نمایش داده می‌شود
نرخ برد واقعی تاریخیِ فراخوان‌های مشابه است، نه یک عدد ساختگی.
"""

import json
import logging
import numpy as np
import pandas as pd

from trend_engine import (
    fetch_klines, compute_indicators, find_swings, score_at, TIMEFRAMES, CALIB_FILE,
)

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

VALIDATION_CANDLES = {
    '1w': 1000,
    '1d': 1000,
    '4h': 1000,
    '1h': 1000,
    '15m': 1000,
}

BUCKETS = [('b1', 0, 55), ('b2', 55, 65), ('b3', 65, 75), ('b4', 75, 101)]


def bucket_of(conf: float) -> str:
    for name, lo, hi in BUCKETS:
        if lo <= conf < hi:
            return name
    return 'b4'


def build_calibration(tf: str, records: list) -> dict:
    if not records:
        return {}
    df = pd.DataFrame(records)

    by_bucket, by_direction = {}, {}
    for name, lo, hi in BUCKETS:
        sub = df[(df['raw_conf'] >= lo) & (df['raw_conf'] < hi)]
        if len(sub):
            by_bucket[name] = {
                'hit_rate': round(sub['hit'].mean() * 100, 1),
                'n': int(len(sub)),
                'range': [lo, hi],
            }
    for d in ('UP', 'DOWN', 'NEUTRAL'):
        sub = df[df['dir'] == d]
        if not len(sub):
            continue
        dd = {}
        for name, lo, hi in BUCKETS:
            s = sub[(sub['raw_conf'] >= lo) & (sub['raw_conf'] < hi)]
            if len(s):
                dd[name] = {'hit_rate': round(s['hit'].mean() * 100, 1), 'n': int(len(s))}
        by_direction[d] = {'overall': {
            'hit_rate': round(sub['hit'].mean() * 100, 1), 'n': int(len(sub)),
        }, **dd}

    overall = {
        'hit_rate': round(df['hit'].mean() * 100, 1),
        'n': int(len(df)),
    }
    logger.info(f"\n📊 {tf}: کل فراخوان‌ها={overall['n']} | برد کل={overall['hit_rate']}%")
    for name, lo, hi in BUCKETS:
        b = by_bucket.get(name)
        if b:
            logger.info(f"   اطمینان خام {lo}-{hi}%: برد واقعی {b['hit_rate']}% (n={b['n']})")
    for d in ('UP', 'DOWN', 'NEUTRAL'):
        if d in by_direction:
            o = by_direction[d]['overall']
            logger.info(f"   {d}: برد {o['hit_rate']}% (n={o['n']})")
    return {'overall': overall, 'by_bucket': by_bucket, 'by_direction': by_direction}


def validate_daily() -> tuple:
    """اعتبارسنجی روزانه + ساخت آرایه جهت روزانه برای هم‌راستایی (کاملاً causal)."""
    df = fetch_klines('1d', VALIDATION_CANDLES['1d'])
    if df is None or len(df) < 300:
        raise ValueError('داده روزانه ناکافی')
    df = compute_indicators(df)
    sh, sl = find_swings(df, 3)
    closes = df['close'].values
    atr = df['atr'].values
    n = len(df)

    # جهت روزانه در هر کندل (برای هم‌راستایی تایم‌فریم‌های پایین‌تر)
    daily_dirs = [None] * n
    daily_close_ms = df['close_time_ms'].values
    for i in range(250, n):
        sig = score_at(df, sh, sl, i)
        daily_dirs[i] = sig['direction']

    # اعتبارسنجی خود روزانه (افق 2 کندل)
    records = []
    for t in range(250, n - 2):
        sig = score_at(df, sh, sl, t)
        ret = closes[t + 2] / closes[t] - 1
        atr_pct = atr[t] / closes[t] if (not np.isnan(atr[t]) and closes[t] > 0) else np.nan
        d = sig['direction']
        if d == 'UP':
            hit = ret > 0
        elif d == 'DOWN':
            hit = ret < 0
        else:
            hit = abs(ret) < 1.0 * atr_pct if not np.isnan(atr_pct) else False
        records.append({'dir': d, 'bucket': bucket_of(sig['raw_conf']),
                        'raw_conf': sig['raw_conf'], 'hit': bool(hit)})

    cal = build_calibration('1d', records)
    return cal, daily_dirs, daily_close_ms


def validate_tf(tf: str, candles: int, daily_dirs=None, daily_close_ms=None) -> dict:
    """اعتبارسنجی یک تایم‌فریم با هم‌راستایی causal روزانه."""
    df = fetch_klines(tf, candles)
    if df is None or len(df) < 250:
        logger.warning(f"{tf}: داده ناکافی")
        return {}

    df = compute_indicators(df)
    sh, sl = find_swings(df, 3)
    closes = df['close'].values
    atr = df['atr'].values
    n = len(df)

    open_ms = df.index.values.astype('datetime64[ms]').astype(np.int64)

    records = []
    for t in range(250, n - 2):
        # بایاس روزانه: آخرین کندل روزانه‌ای که قبل از باز شدن کندل t بسته شده
        daily_bias = None
        if daily_dirs is not None:
            j = np.searchsorted(daily_close_ms, open_ms[t], side='right') - 1
            if 0 <= j < len(daily_dirs):
                daily_bias = daily_dirs[j]

        sig = score_at(df, sh, sl, t, daily_bias=daily_bias)
        ret = closes[t + 2] / closes[t] - 1
        atr_pct = atr[t] / closes[t] if (not np.isnan(atr[t]) and closes[t] > 0) else np.nan
        d = sig['direction']
        if d == 'UP':
            hit = ret > 0
        elif d == 'DOWN':
            hit = ret < 0
        else:
            hit = abs(ret) < 1.0 * atr_pct if not np.isnan(atr_pct) else False
        records.append({'dir': d, 'bucket': bucket_of(sig['raw_conf']),
                        'raw_conf': sig['raw_conf'], 'hit': bool(hit)})

    return build_calibration(tf, records)


def main():
    print("\n" + "=" * 60)
    print("🔬 اعتبارسنجی تاریخی موتور روند (بدون lookahead)")
    print("=" * 60)

    calibration = {}

    # روزانه اول (منبع بایاس)
    cal_1d, daily_dirs, daily_close_ms = validate_daily()
    calibration['1d'] = cal_1d

    # هفتگی (بدون هم‌راستایی - بالاترین تایم‌فریم)
    calibration['1w'] = validate_tf('1w', VALIDATION_CANDLES['1w'])

    # داخل‌روزی با هم‌راستایی روزانه
    for tf in ('4h', '1h', '15m'):
        calibration[tf] = validate_tf(tf, VALIDATION_CANDLES[tf], daily_dirs, daily_close_ms)

    with open(CALIB_FILE, 'w') as f:
        json.dump(calibration, f, indent=2, ensure_ascii=False)
    logger.info(f"\n💾 ذخیره شد: {CALIB_FILE}")

    print("\n" + "=" * 60)
    print("📋 خلاصه صادقانه - درصدی که ربات نشان میدهد = برد واقعی تاریخی")
    print("=" * 60)
    for tf in ('1w', '1d', '4h', '1h', '15m'):
        c = calibration.get(tf)
        if c:
            print(f"  {tf:>4}: برد کل {c['overall']['hit_rate']}% روی {c['overall']['n']} فراخوان")


if __name__ == '__main__':
    main()
