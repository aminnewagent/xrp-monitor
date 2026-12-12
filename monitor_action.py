# -*- coding: utf-8 -*-
"""
ربات mean-reversion XRP/USDT — اجرا هر ۱۵ دقیقه (GitHub Actions).
زمان‌بندی Tehran + تلگرام + agent loop. XRP بازار ۲۴/۷ است.
"""
import os, sys, json, logging
from datetime import timedelta

try:
    import requests, pandas as pd
except ImportError:
    import subprocess
    subprocess.run([sys.executable, '-m', 'pip', 'install', 'requests', 'pandas', 'numpy', '--quiet'], check=True)
    import requests, pandas as pd

from trend_engine import get_market_state, tehran_now, fa, SYMBOL_DISPLAY
import meanrev_agent
from meanrev_agent import agent_tick, scoreboard_line, h2_signal

logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
TELEGRAM_CHAT_ID = os.getenv("TELEGRAM_CHAT_ID", "")
STATE_FILE = 'monitor_state.json'
DAILY_HOUR = 8
FOUR_HOURS = (0, 4, 8, 12, 16, 20)

WEEKDAY_FA = {'Monday': 'دوشنبه', 'Tuesday': 'سه‌شنبه', 'Wednesday': 'چهارشنبه',
              'Thursday': 'پنجشنبه', 'Friday': 'جمعه', 'Saturday': 'شنبه', 'Sunday': 'یکشنبه'}
DIV = '─────────────────'
TG_MAX_LEN = 3800
FA_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')


def fmt_time(dt):
    wd = WEEKDAY_FA.get(dt.strftime('%A'), '')
    return f'{wd} {dt.strftime("%Y-%m-%d")} | ساعت {dt.strftime("%H:%M").translate(FA_DIGITS)}'


def _tg_send_chunk(text):
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_ID:
        print("\n" + "="*50 + "\n[DRY RUN]\n" + text + "\n" + "="*50)
        return True
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        r = requests.post(url, data={'chat_id': TELEGRAM_CHAT_ID, 'text': text, 'parse_mode': 'HTML'}, timeout=30)
        if r.status_code == 200: return True
        logger.error(f"تلگرام {r.status_code}: {r.text[:200]}")
        return False
    except Exception as e:
        logger.error(f"خطا: {e}"); return False


def send_telegram(message):
    if len(message) <= TG_MAX_LEN:
        ok = _tg_send_chunk(message)
        if ok: logger.info("✓ پیام ارسال شد")
        return ok
    lines = message.split('\n'); chunks = []; cur = ''
    for ln in lines:
        cand = (cur + '\n' + ln) if cur else ln
        if len(cand) > TG_MAX_LEN and cur:
            chunks.append(cur); cur = ln
        else: cur = cand
    if cur: chunks.append(cur)
    ok = sum(1 for i, c in enumerate(chunks) if _tg_send_chunk((f'({i+1}/{len(chunks)}) ' if len(chunks)>1 else '') + c))
    logger.info(f"✓ ارسال: {ok}/{len(chunks)} بخش")
    return ok == len(chunks)


def load_state():
    if os.path.exists(STATE_FILE):
        try:
            with open(STATE_FILE) as f: return json.load(f)
        except Exception: pass
    return {'directions': {}, 'last_daily': '', 'last_4h_slot': '', 'last_hourly_slot': ''}


def save_state(state):
    with open(STATE_FILE, 'w') as f:
        json.dump(state, f, indent=2, ensure_ascii=False)


def build_status_report(ms, now, state=None):
    price = ms.get('price', {})
    ch = price.get('change_24h_pct', 0)
    arrow = '🟢' if ch >= 0 else '🔴'
    word = 'رشد' if ch >= 0 else 'کاهش'
    lines = [
        f'📊 <b>وضعیت — {SYMBOL_DISPLAY}</b>',
        f'🗓 {fmt_time(now)}',
        '',
        f'💰 قیمت: <b>${price.get("last", 0):.4f}</b>',
        f'{arrow} نسبت به ۲۴ ساعت قبل: {word} {fa(abs(ch))}٪',
        '',
    ]
    if 'df' in ms:
        df = ms['df']
        import numpy as np
        rsi = df['rsi'].iloc[-1]
        rsi_v = int(rsi) if not np.isnan(rsi) else None
        dist = abs(df['close'].iloc[-1] - df['ema20'].iloc[-1]) / df['atr'].iloc[-1] if df['atr'].iloc[-1] > 0 else 0
        sig = h2_signal(df)
        lines.append(f'RSI(14): <b>{fa(rsi_v) if rsi_v else "—"}</b> | فاصله از EMA20: {fa(round(dist,2))}×ATR')
        if sig:
            tag = '🟢 LONG' if sig['side'] == 'LONG' else '🔴 SHORT'
            lines.append(f'سیگنال H2: <b>{tag}</b> — {sig["reason"]}')
        else:
            lines.append('سیگنال H2: صبر — RSI در محدوده‌ی عادی یا فاصله از EMA کافی نیست')
        lines.append('')
    if state:
        prop = state.get('proposal')
        if prop:
            side_fa = 'لانگ 🟢' if prop['side'] == 'LONG' else 'شورت 🔴'
            lines.append(f'⚡ معامله‌ی باز: {side_fa}')
            lines.append(f'▪ ورود ${prop["entry"]:.4f} | ضرر ${prop["stop"]:.4f} | هدف ${prop["tp"]:.4f}')
        lines.append(scoreboard_line(state))
    return '\n'.join(lines)


def main():
    now = tehran_now()
    state = load_state()
    force = os.getenv('FORCE', '').strip().lower() in ('1', 'true', 'yes')

    logger.info(f"📥 محاسبه وضعیت {SYMBOL_DISPLAY}...")
    ms = get_market_state()
    if 'error' in ms:
        logger.error(f"خطا: {ms['error']}")
        send_telegram(f"⚠️ خطا در دریافت داده‌ی {SYMBOL_DISPLAY}: {ms['error']}")
        sys.exit(1)

    date = now.strftime('%Y-%m-%d')
    hour_slot = f"{date}_{now.hour}"
    is_daily = (now.hour >= DAILY_HOUR and state.get('last_daily') != date)
    is_4h = (now.hour in FOUR_HOURS and state.get('last_4h_slot') != hour_slot)
    is_hourly = (state.get('last_hourly_slot') != hour_slot)

    sent = False
    if force:
        send_telegram(build_status_report(ms, now, state)); sent = True
    elif is_daily:
        send_telegram(build_status_report(ms, now, state))
        state['last_daily'] = date; state['last_4h_slot'] = hour_slot; state['last_hourly_slot'] = hour_slot; sent = True
    elif is_4h:
        send_telegram(build_status_report(ms, now, state))
        state['last_4h_slot'] = hour_slot; state['last_hourly_slot'] = hour_slot; sent = True
    elif is_hourly:
        # ساعتی: فقط اگر معامله‌ی باز است یا سیگنال H2 فعلی هست
        prop = state.get('proposal')
        has_sig = False
        if 'df' in ms:
            has_sig = h2_signal(ms['df']) is not None
        if prop or has_sig:
            send_telegram(build_status_report(ms, now, state)); sent = True
        state['last_hourly_slot'] = hour_slot

    # تیک ایجنت
    for m in agent_tick(state, ms, now):
        send_telegram(m); sent = True

    save_state(state)
    logger.info(f"✅ انجام شد | پیام: {sent} | force: {force}")


if __name__ == '__main__':
    main()
