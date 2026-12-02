# -*- coding: utf-8 -*-
"""
ربات مانیتورینگ روند XRP/USDT - اجرا هر ۱۵ دقیقه (GitHub Actions)
Monitor Action - Tehran-scheduled trend reports to Telegram

برنامه ارسال (به وقت تهران):
  - روزانه یک بار ساعت >= 08:00  → گزارش کامل: هفتگی + روزانه + 4H + 1H + 15m
  - هر ۴ ساعت (00/04/08/12/16/20) → 4H + 1H + 15m
  - هر ۱ ساعت                    → 1H + 15m
  - هر وقت روند هر تایم‌فریم عوض شد → هشدار فوری «تغییر روند» (کول‌داون ۲ ساعت per تایم‌فریم)

زمان‌بندی داخلی است (نه کرون جدا) → در برابر تأخیر GitHub Actions مقاوم است:
state در monitor_state.json ذخیره و توسط workflow کامیت می‌شود.

هشدار: این ابزار مانیتورینگ است، نه توصیه مالی.
"""

import os
import sys
import json
import logging
from datetime import timedelta

try:
    import requests
    import pandas as pd
except ImportError as e:
    import subprocess
    subprocess.run([sys.executable, '-m', 'pip', 'install', 'requests', 'pandas', 'numpy', '--quiet'], check=True)
    import requests
    import pandas as pd

from trend_engine import get_all_signals, tehran_now, calibrated_conf, DIR_FA, TIMEFRAMES

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

STATE_FILE = 'monitor_state.json'
FLIP_COOLDOWN_MIN = 120       # کول‌داون هشدار تغییر روند (per تایم‌فریم)
DAILY_HOUR = 8                # گزارش کامل روزانه: اولین اجرای بعد از 08:00 تهران
FOUR_HOURS = (0, 4, 8, 12, 16, 20)  # اسلات‌های ۴ ساعته تهران

FA_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')


def fmt_time(dt) -> str:
    return dt.strftime('%Y-%m-%d %H:%M').translate(FA_DIGITS)


# ============================================================
# تلگرام
# ============================================================
def send_telegram(message: str) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("\n" + "=" * 50 + "\n[DRY RUN - بدون توکن تلگرام]\n" + message + "\n" + "=" * 50)
        return True
    try:
        if len(message) > 4000:
            message = message[:4000] + "\n..."
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        r = requests.post(url, data={
            'chat_id': TELEGRAM_CHAT_ID, 'text': message, 'parse_mode': 'HTML',
        }, timeout=30)
        if r.status_code == 200:
            logger.info("✓ پیام تلگرام ارسال شد")
            return True
        logger.error(f"خطای تلگرام {r.status_code}: {r.text[:200]}")
        return False
    except Exception as e:
        logger.error(f"خطا در ارسال: {e}")
        return False


# ============================================================
# state
# ============================================================
def load_state() -> dict:
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE) as f:
                return json.load(f)
        except Exception:
            pass
    return {'directions': {}, 'last_flip': {}, 'last_daily': '',
            'last_4h_slot': '', 'last_hourly_slot': ''}


def save_state(state: dict):
    with open(STATE_FILE, 'w') as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


# ============================================================
# فرمت یک خط تایم‌فریم
# ============================================================
def tf_line(tf: str, sig: dict, prev_dir) -> str:
    fa = TIMEFRAMES[tf]['fa']
    icon = {'1w': '📅', '1d': '📅', '4h': '⏱', '1h': '⏱', '15m': '⏱'}[tf]
    if 'error' in sig:
        return f"{icon} {fa}: ⚠️ خطا در داده"
    direction = sig['direction']
    raw = sig['raw_conf']
    calib = calibrated_conf(tf, direction, raw)
    if calib:
        conf, n, how = calib
        conf_txt = f"اطمینان {conf:.0f}% (برد تاریخی n={n})"
    else:
        conf_txt = f"اطمینان {raw:.0f}%"
    change = ''
    if prev_dir and prev_dir != direction:
        change = f" <b>🔁 تغییر از {DIR_FA.get(prev_dir, prev_dir)}</b>"
    return (f"{icon} <b>{fa}</b>: {DIR_FA[direction]} | {conf_txt} | رژیم {sig['regime_fa']}{change}")


def detail_line(sig: dict) -> str:
    if 'error' in sig:
        return ''
    return f"      <i>{sig['detail']}</i>"


# ============================================================
# ساخت پیام‌ها
# ============================================================
def build_full_report(signals, prev_dirs, now) -> str:
    price = signals.get('price', {})
    price_txt = ''
    if price:
        em = '🟢' if price['change_24h_pct'] >= 0 else '🔴'
        price_txt = f"\n💰 قیمت: ${price['last']:.4f} ({em} {price['change_24h_pct']:+.2f}% ۲۴س)"
    lines = [
        f"📊 <b>گزارش کامل روزانه — XRP/USDT</b>",
        f"🕐 {fmt_time(now)} تهران | 🟢 مانیتور فعال",
        '',
    ]
    for tf in ('1w', '1d'):
        lines.append(tf_line(tf, signals.get(tf, {'error': 1}), prev_dirs.get(tf)))
        lines.append(detail_line(signals.get(tf, {})))
    lines.append('')
    for tf in ('4h', '1h', '15m'):
        lines.append(tf_line(tf, signals.get(tf, {'error': 1}), prev_dirs.get(tf)))
    lines.append(price_txt)
    lines.append('\n<i>درصدها = نرخ برد واقعی تاریخیِ فراخوان‌های مشابه (افق ۲ کندل)</i>')
    return '\n'.join(lines)


def build_4h_report(signals, prev_dirs, now) -> str:
    lines = [
        f"📊 <b>گزارش ۴ ساعته — XRP/USDT</b>",
        f"🕐 {fmt_time(now)} تهران",
        '',
    ]
    for tf in ('4h', '1h', '15m'):
        lines.append(tf_line(tf, signals.get(tf, {'error': 1}), prev_dirs.get(tf)))
    lines.append('\n<i>درصدها = نرخ برد واقعی تاریخیِ فراخوان‌های مشابه (افق ۲ کندل)</i>')
    return '\n'.join(lines)


def build_hourly_report(signals, prev_dirs, now) -> str:
    lines = [
        f"⏱ <b>گزارش ساعتی — XRP/USDT</b>",
        f"🕐 {fmt_time(now)} تهران",
        '',
    ]
    for tf in ('1h', '15m'):
        lines.append(tf_line(tf, signals.get(tf, {'error': 1}), prev_dirs.get(tf)))
        lines.append(detail_line(signals.get(tf, {})))
    lines.append('\n<i>درصدها = نرخ برد واقعی تاریخیِ فراخوان‌های مشابه (افق ۲ کندل)</i>')
    return '\n'.join(lines)


def build_flip_alert(signals, tf, prev_dir, now) -> str:
    sig = signals.get(tf, {})
    fa = TIMEFRAMES[tf]['fa']
    direction = sig.get('direction', '?')
    raw = sig.get('raw_conf', 50)
    calib = calibrated_conf(tf, direction, raw)
    conf_txt = f"{calib[0]:.0f}%" if calib else f"{raw:.0f}%"
    price = signals.get('price', {})
    p = f" | 💰 ${price['last']:.4f}" if price else ''
    return (
        f"🔁 <b>تغییر روند — XRP/USDT</b>\n"
        f"⏱ {fa}: {DIR_FA.get(prev_dir, prev_dir)} → <b>{DIR_FA.get(direction, direction)}</b> (اطمینان {conf_txt})\n"
        f"🕐 {fmt_time(now)} تهران{p}\n"
        f"<i>{sig.get('detail', '')}</i>"
    )


# ============================================================
# main
# ============================================================
def main():
    now = tehran_now()
    state = load_state()
    prev_dirs = dict(state.get('directions', {}))

    logger.info("📥 محاسبه روند ۵ تایم‌فریم...")
    signals = get_all_signals()
    tf_keys = ('1w', '1d', '4h', '1h', '15m')

    # تشخیص تغییر جهت‌ها
    changed = [tf for tf in tf_keys
               if tf in signals and 'error' not in signals[tf]
               and prev_dirs.get(tf) and prev_dirs[tf] != signals[tf]['direction']]

    sent_any = False
    covered = set()  # تایم‌فریم‌هایی که در پیام‌های زمان‌بندی‌شده گزارش شدند

    date = now.strftime('%Y-%m-%d')
    hour_slot = f"{date}_{now.hour}"

    # ---------- گزارش کامل روزانه ----------
    is_daily_due = (now.hour >= DAILY_HOUR and state.get('last_daily') != date)
    is_4h_due = (now.hour in FOUR_HOURS and state.get('last_4h_slot') != hour_slot)
    is_hourly_due = (state.get('last_hourly_slot') != hour_slot)

    if is_daily_due:
        msg = build_full_report(signals, prev_dirs, now)
        send_telegram(msg)
        covered.update(('1w', '1d', '4h', '1h', '15m'))
        state['last_daily'] = date
        state['last_4h_slot'] = hour_slot
        state['last_hourly_slot'] = hour_slot
        sent_any = True
    elif is_4h_due:
        msg = build_4h_report(signals, prev_dirs, now)
        send_telegram(msg)
        covered.update(('4h', '1h', '15m'))
        state['last_4h_slot'] = hour_slot
        state['last_hourly_slot'] = hour_slot
        sent_any = True
    elif is_hourly_due:
        msg = build_hourly_report(signals, prev_dirs, now)
        send_telegram(msg)
        covered.update(('1h', '15m'))
        state['last_hourly_slot'] = hour_slot
        sent_any = True

    # ---------- به‌روزرسانی جهت‌ها در state ----------
    for tf in tf_keys:
        if tf in signals and 'error' not in signals[tf]:
            state['directions'][tf] = signals[tf]['direction']

    # ---------- هشدار تغییر روند (برای تایم‌فریم‌هایی که در پیام قبلی پوشش داده نشدند) ----------
    for tf in changed:
        if tf in covered:
            continue
        last_flip = state.get('last_flip', {}).get(tf)
        if last_flip:
            try:
                from datetime import datetime
                lf = datetime.fromisoformat(last_flip)
                if (now - lf) < timedelta(minutes=FLIP_COOLDOWN_MIN):
                    logger.info(f"کول‌داون تغییر روند {tf} - هشدار ارسال نشد")
                    continue
            except Exception:
                pass
        msg = build_flip_alert(signals, tf, prev_dirs[tf], now)
        send_telegram(msg)
        state.setdefault('last_flip', {})[tf] = now.isoformat()
        sent_any = True

    # اگر تغییری بود ولی کول‌داون جلوی ارسال را گرفت، زمان را ثبت نکن (تا بعداً ارسال شود)

    save_state(state)
    logger.info(f"✅ انجام شد | پیام ارسالی: {sent_any} | تغییر روند: {changed or 'ندارد'}")

    # اگر هیچ داده‌ای نگرفتیم، خطا بده تا در Actions دیده شود
    if all('error' in signals.get(tf, {'error': 1}) for tf in tf_keys):
        sys.exit(1)


if __name__ == '__main__':
    main()
