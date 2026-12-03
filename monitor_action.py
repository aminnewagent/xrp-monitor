# -*- coding: utf-8 -*-
"""
ربات مانیتورینگ روند XRP/USDT - اجرا هر ۱۵ دقیقه (GitHub Actions)
Monitor Action - Tehran-scheduled trend reports to Telegram

برنامه ارسال (به وقت تهران):
  - روزانه یک بار ساعت >= 08:00  → گزارش کامل: هفتگی + روزانه + 4H + 1H + 15m
  - هر ۴ ساعت (00/04/08/12/16/20) → 4H + 1H + 15m
  - هر ۱ ساعت                    → 1H + 15m
  - هر وقت روند هر تایم‌فریم عوض شد → هشدار فوری «تغییر روند» (کول‌داون ۲ ساعت per تایم‌فریم)
  - ایجنت: تشخیص اسکلپ روی ۱۵m → پیشنهاد معاملاتی مکانیکی (ورود/ضرر/۳ هدف/حجم/تایم‌استاپ)
    و پیگیری نتیجه تا بسته شدن + نمره‌دهی عمومی برد/باخت

اصول نگارش پیام (بازطراحی به درخواست کاربر):
  - زبان فارسی ساده، بدون اصطلاح فنی بی‌توضیح
  - هر عدد با توضیح یک‌جمله‌ای معنی‌اش
  - فاصله بین بخش‌ها + جداکننده + بخش‌بندی بلندمدت/کوتاه‌مدت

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
import agent_brain
from agent_brain import agent_tick, scoreboard_line

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")

STATE_FILE = 'monitor_state.json'
FLIP_COOLDOWN_MIN = 120       # کول‌داون هشدار تغییر روند (per تایم‌فریم)
DAILY_HOUR = 8                # گزارش کامل روزانه: اولین اجرای بعد از 08:00 تهران
FOUR_HOURS = (0, 4, 8, 12, 16, 20)  # اسلات‌های ۴ ساعته تهران

FA_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')

# ---------- اجزای ثابت پیام ----------
DIV = '─────────────────'
FOOTER = ('ℹ️ درصدها آمار عملکرد گذشته همین سیستم در وضعیت‌های مشابه است '
          '(بررسی دو کندل بعد) — آمار است، نه تضمین آینده.')
TF_ICON = {'1w': '📅', '1d': '📅', '4h': '⏱', '1h': '⏱', '15m': '⏱'}
WEEKDAY_FA = {'Monday': 'دوشنبه', 'Tuesday': 'سه‌شنبه', 'Wednesday': 'چهارشنبه',
              'Thursday': 'پنجشنبه', 'Friday': 'جمعه', 'Saturday': 'شنبه',
              'Sunday': 'یکشنبه'}
CVD_PLAIN = {'buy': 'خریداران غالب‌اند', 'sell': 'فروشندگان غالب‌اند',
             'flat': 'خرید و فروش متعادل است'}


def fa(x) -> str:
    """تبدیل ارقام لاتین به فارسی"""
    return str(x).translate(FA_DIGITS)


def fmt_time(dt) -> str:
    wd = WEEKDAY_FA.get(dt.strftime('%A'), '')
    return f'{wd} {dt.strftime("%Y-%m-%d")} | ساعت {dt.strftime("%H:%M").translate(FA_DIGITS)}'


# ============================================================
# تلگرام
# ============================================================
# حد تلگرام برای هر پیام HTML: 4096 کاراکتر
TG_MAX_LEN = 3800  # مارجین امن برای کاراکترهای فارسی و HTML tags

def _tg_send_chunk(text: str) -> bool:
    """ارسال یک chunk به تلگرام (بدون split)."""
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("\n" + "=" * 50 + "\n[DRY RUN]\n" + text + "\n" + "=" * 50)
        return True
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        r = requests.post(url, data={
            'chat_id': TELEGRAM_CHAT_ID, 'text': text, 'parse_mode': 'HTML',
        }, timeout=30)
        if r.status_code == 200:
            return True
        logger.error(f"خطای تلگرام {r.status_code}: {r.text[:200]}")
        return False
    except Exception as e:
        logger.error(f"خطا در ارسال: {e}")
        return False


def send_telegram(message: str) -> bool:
    """اصلاح باگ #5: به‌جای truncate، پیام به چند بخش split می‌شود.
    truncate کردن می‌توانست حد ضرر/هدف ۳/دلایل آخر را گم کند."""
    if len(message) <= TG_MAX_LEN:
        ok = _tg_send_chunk(message)
        if ok:
            logger.info("✓ پیام تلگرام ارسال شد")
        return ok
    # split با احترام به خطوط (در حد ممکن از وسط خط نشکنیم)
    lines = message.split('\n')
    chunks = []
    cur = ''
    for ln in lines:
        candidate = (cur + '\n' + ln) if cur else ln
        if len(candidate) > TG_MAX_LEN and cur:
            chunks.append(cur)
            cur = ln
        else:
            cur = candidate
    if cur:
        chunks.append(cur)
    ok_count = 0
    for i, c in enumerate(chunks):
        prefix = f'({i+1}/{len(chunks)}) ' if len(chunks) > 1 else ''
        if _tg_send_chunk(prefix + c):
            ok_count += 1
    logger.info(f"✓ پیام تلگرام ارسال شد: {ok_count}/{len(chunks)} بخش")
    return ok_count == len(chunks)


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
# بلوک‌های متن
# ============================================================
def conf_lines(tf: str, direction: str, raw_conf: float) -> list:
    """درصد اطمینان + توضیح ساده اینکه این عدد واقعا یعنی چه.

    اصلاح باگ #8: برای NEUTRAL، تعریف «برد» = «قیمت در ۲ کندل بعد کم‌نوسان ماند»،
    نه سودآوری واقعی. این شفاف اعلام می‌شود تا کاربر بداند درصد بالا در NEUTRAL
    به معنی «فرصت سود» نیست، بلکه «دقت تشخیص رنج» است.
    """
    calib = calibrated_conf(tf, direction, raw_conf)
    if calib is None:
        return [
            f'🎯 اطمینان (تخمینی): <b>{fa(int(round(raw_conf)))}٪</b>',
            f'↳ بر اساس قدرت اندیکاتورها — آمار تاریخی کافی برای این تایم‌فریم هنوز نداریم',
        ]
    conf, n, how = calib
    conf = int(round(conf))
    if direction == 'UP':
        outcome = 'قیمت بالا رفت'
        caveat = ''
    elif direction == 'DOWN':
        outcome = 'قیمت پایین رفت'
        caveat = ''
    else:
        outcome = 'بازار کم‌نوسان ماند (قیمت در محدوده ماند)'
        caveat = f'\n↳ توجه: این «برد» یعنی تشخیص درست رنج بود، نه فرصت سود'
    if how in ('جهت+بازه', 'جهت'):
        expl = f'↳ در {fa(n)} وضعیت مشابه گذشته، در {fa(conf)}٪ موارد {outcome}'
    else:
        expl = f'↳ در {fa(n)} وضعیت گذشتهٔ این تایم‌فریم، در {fa(conf)}٪ موارد فراخوان سیستم درست بود'
    lines = [
        f'🎯 اطمینان: <b>{fa(conf)}٪</b>',
        expl,
    ]
    if caveat:
        lines.append(caveat)
    return lines


def detail_lines(detail) -> list:
    """جزئیات به زبان ساده — با نسخه قدیمی موتور (رشته) هم امن، کرش نمی‌کند."""
    if not detail or isinstance(detail, str):
        return []
    out = []
    adx_v = detail.get('adx')
    if adx_v is not None:
        dom = {'+': 'خریداران غالب', '-': 'فروشندگان غالب'}.get(detail.get('di_dom'))
        if adx_v < 20:
            out.append(f'▪ قدرت روند: {fa(adx_v)} از ۱۰۰ — روند ضعیف')
        elif dom:
            out.append(f'▪ قدرت روند: {fa(adx_v)} از ۱۰۰ ({dom})')
        else:
            out.append(f'▪ قدرت روند: {fa(adx_v)} از ۱۰۰')
    cvd = detail.get('cvd')
    if cvd:
        out.append(f'▪ در معاملات واقعی بایننس فعلاً {CVD_PLAIN[cvd]}')
    st = detail.get('struct')
    if st and st != 'نامشخص':
        out.append(f'▪ ساختار حرکت قیمت: {st}')
    atr = detail.get('atr_pct')
    if atr:
        out.append(f'▪ دامنه نوسان معمول هر کندل: حدود {fa(round(atr, 1))}٪')
    return out


def tf_block(tf: str, sig: dict, prev_dir, show_detail=False) -> list:
    """بلاک یک تایم‌فریم — چند خط خوانا به جای یک خط فشرده."""
    fa_name = TIMEFRAMES[tf]['fa']
    icon = TF_ICON[tf]
    if 'error' in sig:
        return [f'{icon} <b>{fa_name}:</b> ⚠️ خطا در دریافت داده — در گزارش بعدی بررسی می‌شود']
    direction = sig['direction']
    lines = [f'{icon} <b>{fa_name}:</b> {DIR_FA[direction]}']
    lines.extend(conf_lines(tf, direction, sig.get('raw_conf', 50)))
    lines.append(f'▪ وضعیت بازار: {sig.get("regime_fa", "نامشخص")}')
    if prev_dir and prev_dir != direction:
        lines.append(f'⚠️ جهت نسبت به گزارش قبلی عوض شد: از {DIR_FA.get(prev_dir, prev_dir)} به {DIR_FA[direction]}')
    if show_detail:
        lines.extend(detail_lines(sig.get('detail')))
    return lines


def price_lines(price: dict) -> list:
    if not price:
        return []
    ch = price['change_24h_pct']
    arrow = '🟢' if ch >= 0 else '🔴'
    word = 'رشد' if ch >= 0 else 'کاهش'
    return [
        f'💰 قیمت لحظه‌ای: <b>${price["last"]:.4f}</b>',
        f'{arrow} نسبت به ۲۴ ساعت قبل: {word} {fa(abs(ch))}٪',
    ]


# ============================================================
# ساخت پیام‌ها
# ============================================================
def build_full_report(signals, prev_dirs, now, state=None) -> str:
    lines = [
        '📊 <b>گزارش کامل روزانه — XRP/USDT</b>',
        f'🗓 {fmt_time(now)}',
        '',
    ]
    lines.extend(price_lines(signals.get('price', {})))
    lines += ['', DIV, '<b>🔸 روند بلندمدت</b>', '']
    for tf in ('1w', '1d'):
        lines.extend(tf_block(tf, signals.get(tf, {'error': 1}), prev_dirs.get(tf), show_detail=True))
        lines.append('')
    lines += [DIV, '<b>🔸 روند کوتاه‌مدت</b>', '']
    for tf in ('4h', '1h', '15m'):
        lines.extend(tf_block(tf, signals.get(tf, {'error': 1}), prev_dirs.get(tf), show_detail=False))
        lines.append('')
    lines += [DIV, '<b>💼 وضعیت ایجنت</b>', '']
    if state:
        prop = state.get('proposal')
        if prop and prop.get('status') not in ('CLOSED', None):
            side_fa = 'خرید (لانگ) 🟢' if prop['side'] == 'LONG' else 'فروش (شورت) 🔴'
            grade_fa = 'با روند روزانه' if prop.get('grade') == 'with_trend' else 'روزانه خنثی'
            lines.append(f'⚡ اسکلپ فعال: {side_fa} ({grade_fa})')
            lines.append(f'▪ ورود ${prop["entry"]:.4f} | حد ضرر ${prop["stop"]:.4f}')
            lines.append(f'▪ هدف ۱ ${prop["tp1"]:.4f} | هدف ۲ ${prop["tp2"]:.4f} | هدف ۳ ${prop.get("tp3", prop["tp2"]):.4f}')
            lines.append('▪ تایم‌استاپ ۹۰ دقیقه از زمان ورود')
            if prop.get('be_moved'):
                lines.append('▪ هدف اول خورده — حد ضرر روی نقطه ورود (سر به سر)')
        else:
            lines.append('در حال شکار اسکلپ روی ۱۵ دقیقه — وقتی مومنتوم ۱۵m با ۱H هم‌جهت و موافق روند روزانه بشود، پیشنهاد می‌فرستم')
        lines.append(scoreboard_line(state))
    lines += [DIV, FOOTER]
    return '\n'.join(lines)


def build_4h_report(signals, prev_dirs, now) -> str:
    lines = [
        '📊 <b>گزارش ۴ ساعته — XRP/USDT</b>',
        f'🗓 {fmt_time(now)}',
        '',
    ]
    lines.extend(price_lines(signals.get('price', {})))
    lines.append('')
    for tf in ('4h', '1h', '15m'):
        lines.extend(tf_block(tf, signals.get(tf, {'error': 1}), prev_dirs.get(tf), show_detail=False))
        lines.append('')
    lines.append(FOOTER)
    return '\n'.join(lines)


def build_hourly_report(signals, prev_dirs, now) -> str:
    lines = [
        '⏱ <b>گزارش ساعتی — XRP/USDT</b>',
        f'🗓 {fmt_time(now)}',
        '',
    ]
    for tf in ('1h', '15m'):
        lines.extend(tf_block(tf, signals.get(tf, {'error': 1}), prev_dirs.get(tf), show_detail=(tf == '1h')))
        lines.append('')
    lines.append(FOOTER)
    return '\n'.join(lines)


def build_flip_alert(signals, tf, prev_dir, now) -> str:
    sig = signals.get(tf, {})
    fa_name = TIMEFRAMES[tf]['fa']
    direction = sig.get('direction', '?')
    lines = [
        '🔁 <b>هشدار تغییر روند — XRP/USDT</b>',
        '',
        f'{TF_ICON[tf]} تایم‌فریم: <b>{fa_name}</b>',
        f'جهت قبلی: {DIR_FA.get(prev_dir, prev_dir)}',
        f'جهت جدید: <b>{DIR_FA.get(direction, direction)}</b>',
        '',
    ]
    if 'error' not in sig:
        lines.extend(conf_lines(tf, direction, sig.get('raw_conf', 50)))
        lines.append(f'▪ وضعیت بازار: {sig.get("regime_fa", "نامشخص")}')
        lines.extend(detail_lines(sig.get('detail')))
    lines.append('')
    lines.extend(price_lines(signals.get('price', {})))
    lines.append(f'🗓 {fmt_time(now)}')
    return '\n'.join(lines)


# ============================================================
# main
# ============================================================
def main():
    now = tehran_now()
    state = load_state()
    prev_dirs = dict(state.get('directions', {}))
    force = os.getenv('FORCE', '').strip().lower() in ('1', 'true', 'yes')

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

    if force:
        # تست فوری: گزارش کامل بدون توجه به ضدتکرار (اسلات‌ها به‌روزرسانی نمی‌شوند)
        msg = build_full_report(signals, prev_dirs, now, state)
        send_telegram(msg)
        covered.update(('1w', '1d', '4h', '1h', '15m'))
        sent_any = True
    elif is_daily_due:
        msg = build_full_report(signals, prev_dirs, now, state)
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

    # ---------- ایجنت: پیگیری/بستن/ساخت پیشنهاد معاملاتی ----------
    for m in agent_tick(state, signals, now):
        send_telegram(m)
        sent_any = True

    save_state(state)
    logger.info(f"✅ انجام شد | پیام ارسالی: {sent_any} | تغییر روند: {changed or 'ندارد'} | force: {force}")

    # اگر هیچ داده‌ای نگرفتیم، خطا بده تا در Actions دیده شود
    if all('error' in signals.get(tf, {'error': 1}) for tf in tf_keys):
        sys.exit(1)


if __name__ == '__main__':
    main()
