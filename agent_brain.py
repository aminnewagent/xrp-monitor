# -*- coding: utf-8 -*-
"""
لایه تصمیم ایجنت — تشخیص اسکلپ روی XRP/USDT (برای ترید دستی کاربر)
Agent Decision Layer — Scalp detection, not multi-TF confluence

چرا اسکلپ، نه هم‌راستایی چندلایه:
  شرط قدیمی (روزانه + ۴ساعته + ۱ساعته هم‌جهت) خیلی به‌ندرت برقرار می‌شد —
  کندل ۴ساعته کند بسته می‌شود و وقتی حرکتِ داخلِ کندل در جریان است،
  جهتِ بسته‌شده هنوز نیامده. نتیجه: ایجنت در حرکت‌های واقعی می‌خوابید.

منطق جدید — تریگر از تایم‌فریم سریع‌تر، تأیید نرم، احترام به روند بالاتر:

  تریگر (۱۵ دقیقه) — هر سه باید همزمان:
    1. Supertrend 15m در جهت معامله چرخیده باشد (+1 لانگ / -1 شورت)
    2. ADX 15m >= 20 (روند ضعیف = نه)
    3. DI غالب در جهت معامله (DI+ > DI- برای لانگ / برعکس)
    4. Choppiness Index 15m < 50 (بازار رنج = نه)

  تأیید (۱ ساعته) — نرم، فقط «مخالف نباشد»:
    - برای لانگ: ۱ ساعته DOWN نباشد (NEUTRAL یا UP)
    - برای شورت: ۱ ساعته UP نباشد (NEUTRAL یا DOWN)
    (۱ ساعته الزام به روند قوی نداریم — فقط با روند فعالِ خلاف نجنگیم)

  احترام (روزانه) — سخت، «خلاف نجنگیم»:
    - خلاف روند روزانه اسکلپ نمی‌زنیم (لانگ وقتی روزانه DOWN است = نه)
    - روزانه هم‌جهت → «با روند» (اعتماد بالاتر)
    - روزانه خنثی → «بایاس نامشخص» (اعتمان سقف ۵۵٪)

  حد ضرر: زیر/بالای آخرین سویینگ ۱۵ دقیقه، محدود ۰.۸ تا ۱.۵ برابر ATR(15m)
  اهداف: TP1 = 1R → حد ضرر به ورود | TP2 = 2R | TP3 = 3R
  تایم‌استاپ: ۹۰ دقیقه — اسکلپ باید تند حرکت کند، وگرنه مرده است
  کول‌داون: ۶۰ دقیقه بعد از بسته شدن هر پیشنهاد
  حجم: درصد ریسک ثابت از سرمایه (بدون اهرم)

پاسخگویی: هر پیشنهاد ردیابی و نمره‌دهی می‌شود. اگر نرخ برد بد شود،
در پیام‌ها صریح اعلام می‌شود — هیچ ادعایی بدون آمار پشتش نیست.

هشدار: چارچوب مکانیکی است، نه توصیه مالی — تصمیم نهایی و مسئولیت با تریدر.
تأخیر: چک هر ۱۵ دقیقه (کرون GitHub Actions) — ممکن است چند دقیقه دیر بیاید.
"""

import os
from datetime import datetime, timedelta

from trend_engine import calibrated_conf, DIR_FA

CAPITAL_DEFAULT = 1000.0
RISK_PCT_DEFAULT = 1.0
PROPOSAL_COOLDOWN_MIN = 60    # بعد از بسته شدن یک اسکلپ، این‌قدر صبر تا بعدی
PROPOSAL_EXPIRE_MIN = 90      # تایم‌استاپ: اسکلپ تند حرکت می‌کند، ۹۰ دقیقه بی‌نتیجه = ببند
SCALP_CONF_CAP_WITH = 70      # سقف اطمینان اسکلپ با روند روزانه
SCALP_CONF_CAP_NEUTRAL = 55   # سقف اطمینان اسکلپ وقتی روزانه خنثی است

FA_DIGITS = str.maketrans('0123456789', '۰۱۲۳۴۵۶۷۸۹')


def fa(x) -> str:
    return str(x).translate(FA_DIGITS)


def clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _num(env_name, default):
    try:
        return float(os.getenv(env_name, '') or default)
    except (TypeError, ValueError):
        return default


def get_capital() -> float:
    return _num('TRADING_CAPITAL_USDT', CAPITAL_DEFAULT)


def get_risk_pct() -> float:
    return _num('RISK_PER_TRADE_PCT', RISK_PCT_DEFAULT)


def _detail_of(sig) -> dict:
    det = sig.get('detail')
    return det if isinstance(det, dict) else {}


def _components_of(sig) -> dict:
    c = sig.get('components')
    return c if isinstance(c, dict) else {}


# ============================================================
# تشخیص ستاپ اسکلپ
# ============================================================
def _scalp_setup(signals):
    """تشخیص ستاپ اسکلپ.
    برمی‌گرداند: (side, entry, grade) یا (None, None, None).
    grade: 'with_trend' (روزانه هم‌جهت) یا 'neutral_bias' (روزانه خنثی)
    """
    m15 = signals.get('15m', {})
    h1 = signals.get('1h', {})
    d = signals.get('1d', {})
    if any('error' in s for s in (m15, h1, d)):
        return None, None, None
    price_info = signals.get('price') or {}
    entry = price_info.get('last')
    if not entry or entry <= 0:
        return None, None, None

    dm15 = _detail_of(m15)
    comps15 = _components_of(m15)
    adx15 = dm15.get('adx') or 0
    di15 = dm15.get('di_dom')
    chop15 = m15.get('chop')
    st15 = comps15.get('supertrend')

    # --- شرط ۱: مومنتوم ۱۵ دقیقه — شروع حرکت تازه ---
    # Supertrend چرخیده + ADX >= 20 + DI غالب + بازار رنج نباشد
    if st15 is None or adx15 < 20 or chop15 is None or chop15 >= 50:
        return None, None, None
    long_trigger = (st15 == 1 and di15 == '+')
    short_trigger = (st15 == -1 and di15 == '-')
    if not (long_trigger or short_trigger):
        return None, None, None

    # --- شرط ۲: ۱ ساعته مخالف نباشد (نرم) ---
    h1_dir = h1.get('direction')
    if long_trigger and h1_dir == 'DOWN':
        return None, None, None
    if short_trigger and h1_dir == 'UP':
        return None, None, None

    side = 'LONG' if long_trigger else 'SHORT'
    side_dir = 'UP' if side == 'LONG' else 'DOWN'

    # --- شرط ۳: روزانه — خلاف روند روزانه اسکلپ نمی‌زنیم ---
    d_dir = d.get('direction')
    if side == 'LONG' and d_dir == 'DOWN':
        return None, None, None
    if side == 'SHORT' and d_dir == 'UP':
        return None, None, None

    grade = 'with_trend' if d_dir == side_dir else 'neutral_bias'
    return side, entry, grade


def build_scalp_reasons(side, m15, h1, d, grade):
    dm15 = _detail_of(m15)
    side_dir_word = 'صعودی' if side == 'LONG' else 'نزولی'
    out = [
        f'۱۵ دقیقه: مومنتوم {side_dir_word} شروع شد (Supertrend چرخید + ADX بالای ۲۰)',
        f'قدرت روند ۱۵m: {fa(dm15.get("adx") or 0)} از ۱۰۰',
    ]
    di = dm15.get('di_dom')
    if di == '+':
        out.append('در ۱۵m خریداران غالب‌اند (DI+ از DI- بزرگ‌تر)')
    elif di == '-':
        out.append('در ۱۵m فروشندگان غالب‌اند (DI- از DI+ بزرگ‌تر)')
    cvd = dm15.get('cvd')
    if cvd == 'buy':
        out.append('در معاملات واقعی بایننس ۱۵m خریداران فعال‌ترند')
    elif cvd == 'sell':
        out.append('در معاملات واقعی بایننس ۱۵m فروشندگان فعال‌ترند')
    out.append(f'۱ ساعته: {DIR_FA.get(h1.get("direction"), "?")} — مخالف نیست')
    d_dir = d.get('direction')
    if grade == 'with_trend':
        out.append(f'روزانه: {DIR_FA.get(d_dir, "?")} — هم‌جهت با اسکلپ (با روند روزانه)')
    else:
        out.append(f'روزانه: {DIR_FA.get(d_dir, "?")} — خنثی (اسکلپ در بایاس نامشخص، ریسک بالاتر)')
    return out


# ============================================================
# ساخت پیشنهاد اسکلپ
# ============================================================
def build_proposal(signals, now) -> dict | None:
    side, entry, grade = _scalp_setup(signals)
    if side is None:
        return None
    m15 = signals.get('15m', {})
    h1 = signals.get('1h', {})
    d = signals.get('1d', {})
    dm15 = _detail_of(m15)

    # حد ضرر: از سویینگ ۱۵m، تنگ‌تر از قبل (۰.۸ تا ۱.۵ برابر ATR 15m)
    atr_pct = dm15.get('atr_pct') or 0.5
    atr_dist = entry * atr_pct / 100.0
    swing = m15.get('last_swing_low') if side == 'LONG' else m15.get('last_swing_high')
    struct_dist = abs(entry - swing) if swing else None
    stop_dist = clamp(struct_dist if struct_dist else 1.0 * atr_dist,
                      0.8 * atr_dist, 1.5 * atr_dist)
    if side == 'LONG':
        stop = entry - stop_dist
        tp1 = entry + stop_dist
        tp2 = entry + 2 * stop_dist
        tp3 = entry + 3 * stop_dist
    else:
        stop = entry + stop_dist
        tp1 = entry - stop_dist
        tp2 = entry - 2 * stop_dist
        tp3 = entry - 3 * stop_dist

    # حجم بر پایه ریسک ثابت (بدون اهرم)
    capital = get_capital()
    risk_pct = get_risk_pct()
    risk_amt = capital * risk_pct / 100.0
    qty = risk_amt / stop_dist
    notional = qty * entry
    size_note = ''
    if notional > capital:
        qty = capital / entry
        notional = capital
        size_note = ' — بدون اهرم، حجم به کل سرمایه محدود شد'

    # اطمینان: پایه ۱۵m کالیبره + تقویت هم‌راستایی
    side_dir = 'UP' if side == 'LONG' else 'DOWN'
    c15 = calibrated_conf('15m', side_dir, m15.get('raw_conf', 50))
    conf = c15[0] if c15 else m15.get('raw_conf', 50)
    conf = int(round(conf))
    cap = SCALP_CONF_CAP_WITH if grade == 'with_trend' else SCALP_CONF_CAP_NEUTRAL
    if h1.get('direction') == side_dir:
        conf = min(conf + 5, cap)
    if grade == 'with_trend':
        conf = min(conf + 5, cap)
    else:
        conf = min(conf, cap)

    return {
        'side': side, 'entry': entry, 'grade': grade,
        'stop': round(stop, 4), 'tp1': round(tp1, 4),
        'tp2': round(tp2, 4), 'tp3': round(tp3, 4),
        'r': round(stop_dist, 4),
        'qty': round(qty, 1), 'notional': round(notional, 2),
        'conf': conf, 'capital': capital, 'risk_pct': risk_pct,
        'created': now.isoformat(), 'status': 'OPEN', 'be_moved': False,
        'reasons': build_scalp_reasons(side, m15, h1, d, grade),
        'size_note': size_note,
    }


def proposal_message(p) -> str:
    side_fa = 'خرید (لانگ) 🟢' if p['side'] == 'LONG' else 'فروش (شورت) 🔴'
    stop_pct = p['r'] / p['entry'] * 100
    grade_fa = 'با روند روزانه' if p.get('grade') == 'with_trend' else 'روزانه خنثی (ریسک بالاتر)'
    lines = [
        '⚡ <b>پیشنهاد اسکلپ — XRP/USDT</b>',
        'چارچوب مکانیکی برای ترید دستی — تصمیم و مسئولیت با توست',
        '',
        f'جهت: <b>{side_fa}</b> (نوع: {grade_fa})',
        f'ناحیه ورود: حدود <b>${p["entry"]:.4f}</b>',
        f'حد ضرر: <b>${p["stop"]:.4f}</b> (فاصله {fa(round(stop_pct, 1))}٪)',
        f'🎯 هدف ۱: <b>${p["tp1"]:.4f}</b> — بعد از رسیدن، حد ضرر را به نقطه ورود منتقل کن',
        f'🎯 هدف ۲: <b>${p["tp2"]:.4f}</b>',
        f'🎯 هدف ۳: <b>${p["tp3"]:.4f}</b> (اگر مومنتوم پایدار ماند)',
        f'⏱ تایم‌استاپ: ۹۰ دقیقه — اگر تا ۹۰ دقیقه نه به هدف رسید نه ضرر خورد، ببند',
        f'حجم: <b>{fa(int(p["qty"]))} XRP</b> (معادل ${fa(int(p["notional"]))}) '
        f'— ریسک {fa(p["risk_pct"])}٪ از سرمایه ${fa(int(p["capital"]))}{p["size_note"]}',
        f'اطمینان: {fa(p["conf"])}٪',
        '',
        'چرا این پیشنهاد:',
    ]
    lines += [f'▪ {r}' for r in p['reasons']]
    lines += [
        '',
        'ابطال فوری: اگر کندل ۱۵m خلاف جهت ببندد یا حد ضرر بخورد، بدون استدلال خارج شو.',
        'وقتی معامله بسته شد، نتیجه را با آمار کلی می‌فرستم — سیستم خودش را نمره می‌دهد.',
    ]
    return '\n'.join(lines)


# ============================================================
# پیگیری و نمره‌دهی
# ============================================================
def _fav_pct(p, exit_price) -> float:
    pct = (exit_price / p['entry'] - 1) * 100
    return pct if p['side'] == 'LONG' else -pct


def _bump(state, kind):
    sb = state.setdefault('scoreboard', {'total': 0, 'win': 0, 'loss': 0, 'be': 0})
    sb['total'] += 1
    if kind == 'win':
        sb['win'] += 1
    elif kind == 'loss':
        sb['loss'] += 1
    else:
        sb['be'] += 1


def scoreboard_line(state) -> str:
    sb = state.get('scoreboard') or {}
    if not sb.get('total'):
        return '📋 آمار عملکرد: هنوز اسکلپی بسته نشده'
    w, l, b = sb.get('win', 0), sb.get('loss', 0), sb.get('be', 0)
    tot = w + l
    rate = f'{fa(int(round(w / tot * 100)))}٪' if tot else '—'
    return f'📋 آمار تا الان: {fa(w)} برد، {fa(l)} باخت، {fa(b)} سر به سر — نرخ برد {rate}'


def close_and_report(state, p, exit_price, kind, now) -> str:
    """بستن اسکلپ + پیام نتیجه + به‌روزرسانی آمار. kind: TP3 / TP2 / SL / EXPIRED"""
    fav = _fav_pct(p, exit_price)
    stop_pct = p['r'] / p['entry'] * 100
    r_mult = fav / stop_pct if stop_pct else 0.0
    side_fa = 'خرید (لانگ)' if p['side'] == 'LONG' else 'فروش (شورت)'

    if kind == 'TP3':
        _bump(state, 'win')
        title, emoji = 'هدف سوم رسید — برد کامل', '📗'
        verdict = f'برد {fa(round(fav, 1))}٪ (+۳R)'
    elif kind == 'TP2':
        _bump(state, 'win')
        title, emoji = 'هدف دوم رسید — برد کامل', '📗'
        verdict = f'برد {fa(round(fav, 1))}٪ (+۲R)'
    elif kind == 'SL':
        if p.get('be_moved'):
            _bump(state, 'be')
            title, emoji = 'بعد از هدف اول برگشت به نقطه ورود', '⚪'
            verdict = 'سر به سر (۰R) — بدون ضرر'
        else:
            _bump(state, 'loss')
            title, emoji = 'حد ضرر خورد', '📕'
            verdict = f'باخت {fa(round(abs(fav), 1))}٪ ({fa(round(r_mult, 1))}R)'
    else:  # EXPIRED (تایم‌استاپ ۹۰ دقیقه)
        if r_mult >= 0.3:
            _bump(state, 'win')
            title, emoji = 'تایم‌استاپ — در جهت درست بود', '📗'
            verdict = f'برد {fa(round(fav, 1))}٪ ({fa(round(r_mult, 1))}R)'
        elif r_mult <= -0.3:
            _bump(state, 'loss')
            title, emoji = 'تایم‌استاپ — جهت اشتباه بود', '📕'
            verdict = f'باخت {fa(round(abs(fav), 1))}٪ ({fa(round(r_mult, 1))}R)'
        else:
            _bump(state, 'be')
            title, emoji = 'تایم‌استاپ — بی‌نتیجه', '⚪'
            verdict = f'{fa(round(fav, 1))}٪ (~۰R)'

    lines = [
        f'{emoji} <b>نتیجه اسکلپ قبلی — {title}</b>',
        '',
        f'جهت: {side_fa} | ورود: ${p["entry"]:.4f} | خروج: ${exit_price:.4f}',
        f'نتیجه: <b>{verdict}</b>',
        '',
        scoreboard_line(state),
        'هر اسکلپ ثبت و نمره‌دهی می‌شود — اگر نرخ برد بد شود، خودم صریح می‌گویم.',
    ]
    state['proposal'] = None
    state['last_proposal_close'] = now.isoformat()
    return '\n'.join(lines)


# ============================================================
# تیک ایجنت — هر ۱۵ دقیقه در monitor_action اجرا می‌شود
# ============================================================
def agent_tick(state, signals, now) -> list:
    """پیگیری اسکلپ باز + تایم‌استاپ + ساخت اسکلپ جدید. خروجی: پیام‌های آماده ارسال."""
    msgs = []
    price = (signals.get('price') or {}).get('last')

    # --- پیگیری اسکلپ باز ---
    p = state.get('proposal')
    if p and price:
        tp3 = p.get('tp3', p['tp2'])
        if p['side'] == 'LONG':
            hit_sl = price <= p['stop']
            hit_tp1 = price >= p['tp1']
            hit_tp2 = price >= p['tp2']
            hit_tp3 = price >= tp3
        else:
            hit_sl = price >= p['stop']
            hit_tp1 = price <= p['tp1']
            hit_tp2 = price <= p['tp2']
            hit_tp3 = price <= tp3
        if hit_tp3:
            msgs.append(close_and_report(state, p, tp3, 'TP3', now))
        elif hit_tp2:
            msgs.append(close_and_report(state, p, p['tp2'], 'TP2', now))
        elif hit_sl:
            msgs.append(close_and_report(state, p, p['stop'], 'SL', now))
        elif hit_tp1 and not p.get('be_moved'):
            p['be_moved'] = True
            p['status'] = 'TP1_HIT'
            p['stop'] = p['entry']
            side_fa = 'خرید (لانگ)' if p['side'] == 'LONG' else 'فروش (شورت)'
            msgs.append(
                '🎯 <b>هدف اول رسید</b>\n\n'
                f'اسکلپ {side_fa} | ورود ${p["entry"]:.4f}\n'
                'حد ضرر به نقطه ورود منتقل شد — این معامله دیگر ضرر ندارد.\n'
                f'هدف دوم: ${p["tp2"]:.4f} | هدف سوم: ${tp3:.4f}'
            )

    # --- تایم‌استاپ ۹۰ دقیقه ---
    p = state.get('proposal')
    if p and price:
        try:
            created = datetime.fromisoformat(p['created'])
            if (now - created) > timedelta(minutes=PROPOSAL_EXPIRE_MIN):
                msgs.append(close_and_report(state, p, price, 'EXPIRED', now))
        except Exception:
            pass

    # --- اسکلپ جدید (فقط اگر باز نیست و کول‌داون گذشت) ---
    if not state.get('proposal') and price:
        lc = state.get('last_proposal_close')
        if lc:
            try:
                if (now - datetime.fromisoformat(lc)) < timedelta(minutes=PROPOSAL_COOLDOWN_MIN):
                    return msgs
            except Exception:
                pass
        newp = build_proposal(signals, now)
        if newp:
            state['proposal'] = newp
            msgs.append(proposal_message(newp))
    return msgs
