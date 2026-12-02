# -*- coding: utf-8 -*-
"""
لایه تصمیم ایجنت — تبدیل وضعیت روند به پیشنهاد معاملاتی مکانیکی
Agent Decision Layer (برای ترید دستی کاربر)

منطق ورود — شفاف و قابل توضیح، بدون جعبه سیاه:
  - خرید (لانگ):  روزانه UP + چهار ساعته UP + یک ساعته UP یا بدون جهت + ۴س در رنج نباشد
  - فروش (شورت): دقیقاً برعکس
  - حد ضرر: زیر آخرین کف سویینگ یک ساعته (خرید) / بالای آخرین سقف سویینگ (فروش)
    محدود بین ۱ تا ۲.۵ برابر دامنه نوسان معمول (ATR) تا نه خیلی تنگ باشد نه باز
  - هدف اول = ۱ برابر ریسک (۱R)، هدف دوم = ۲R
  - بعد از هدف اول: حد ضرر به نقطه ورود منتقل می‌شود (معامله دیگر ضرر ندارد)
  - حجم: درصد ریسک ثابت از سرمایه (متغیرهای TRADING_CAPITAL_USDT و RISK_PER_TRADE_PCT)

پاسخگویی (مهم‌ترین بخش): هر پیشنهاد ردیابی می‌شود؛ بعد از بسته شدن، نتیجه
با آمار برد/باخت اعلام می‌شود. اگر نرخ برد سیستم بد باشد، در پیام‌ها خودش را
معرفی می‌کند — هیچ ادعایی بدون آمار پشت آن نیست.

هشدار: این چارچوب مکانیکی است، نه توصیه مالی — تصمیم نهایی و مسئولیت با تریدر است.
"""

import os
from datetime import datetime, timedelta

from trend_engine import calibrated_conf, DIR_FA

CAPITAL_DEFAULT = 1000.0
RISK_PCT_DEFAULT = 1.0
PROPOSAL_COOLDOWN_MIN = 240   # بعد از بسته شدن یک پیشنهاد، این‌قدر صبر تا پیشنهاد بعدی
PROPOSAL_EXPIRE_HOURS = 48    # اگر در این مدت نه ضرر خورد نه هدف، منقضی و بسته می‌شود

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
    """detail فقط در نسخه‌های جدید موتور ساختاریافته است — با نسخه قدیمی هم امن."""
    det = sig.get('detail')
    return det if isinstance(det, dict) else {}


def is_range(sig) -> bool:
    return str(sig.get('regime_fa', '')).startswith('بازار رنج')


# ============================================================
# شرط ورود: هم‌راستایی چندلایه
# ============================================================
def _alignment(signals):
    """اگر شرط ورود برقرار بود (side, price) برمی‌گرداند، وگرنه (None, price)."""
    d = signals.get('1d', {})
    h4 = signals.get('4h', {})
    h1 = signals.get('1h', {})
    if any('error' in s for s in (d, h4, h1)):
        return None, None
    price_info = signals.get('price') or {}
    entry = price_info.get('last')
    if not entry or entry <= 0:
        return None, None
    if (d.get('direction') == 'UP' and h4.get('direction') == 'UP'
            and h1.get('direction') in ('UP', 'NEUTRAL') and not is_range(h4)):
        return 'LONG', entry
    if (d.get('direction') == 'DOWN' and h4.get('direction') == 'DOWN'
            and h1.get('direction') in ('DOWN', 'NEUTRAL') and not is_range(h4)):
        return 'SHORT', entry
    return None, entry


def build_reasons(side, d, h4, h1) -> list:
    out = [
        f"روند روزانه: {DIR_FA.get(d.get('direction'), '?')}",
        f"روند ۴ ساعته: {DIR_FA.get(h4.get('direction'), '?')}",
        f"روند ۱ ساعته: {DIR_FA.get(h1.get('direction'), '?')}",
    ]
    adx4 = _detail_of(h4).get('adx')
    if adx4:
        out.append(f'قدرت روند ۴ ساعته: {fa(adx4)} از ۱۰۰')
    cvd = _detail_of(h1).get('cvd')
    if cvd == 'buy':
        out.append('در معاملات واقعی بایننس خریداران غالب‌اند')
    elif cvd == 'sell':
        out.append('در معاملات واقعی بایننس فروشندگان غالب‌اند')
    return out


# ============================================================
# ساخت پیشنهاد
# ============================================================
def build_proposal(signals, now) -> dict | None:
    side, entry = _alignment(signals)
    if side is None:
        return None
    h1 = signals.get('1h', {})

    # حد ضرر ساختاری: کف/سقف سویینگ، محدود بین ۱ تا ۲.۵ برابر ATR
    atr_pct = _detail_of(h1).get('atr_pct') or 0.5
    atr_dist = entry * atr_pct / 100.0
    swing = h1.get('last_swing_low') if side == 'LONG' else h1.get('last_swing_high')
    struct_dist = abs(entry - swing) if swing else None
    stop_dist = clamp(struct_dist if struct_dist else 1.5 * atr_dist,
                      1.0 * atr_dist, 2.5 * atr_dist)
    if side == 'LONG':
        stop = entry - stop_dist
        tp1, tp2 = entry + stop_dist, entry + 2 * stop_dist
    else:
        stop = entry + stop_dist
        tp1, tp2 = entry - stop_dist, entry - 2 * stop_dist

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

    # اطمینان: میانگین درصد تایم‌فریم‌های جهت‌دار هم‌راستا
    confs = []
    for tf, sig in (('1d', signals.get('1d', {})), ('4h', signals.get('4h', {})),
                    ('1h', signals.get('1h', {}))):
        direc = sig.get('direction')
        if direc in ('UP', 'DOWN'):
            c = calibrated_conf(tf, direc, sig.get('raw_conf', 50))
            confs.append(c[0] if c else sig.get('raw_conf', 50))
    conf = int(round(sum(confs) / len(confs))) if confs else 50

    return {
        'side': side, 'entry': entry,
        'stop': round(stop, 4), 'tp1': round(tp1, 4), 'tp2': round(tp2, 4),
        'r': round(stop_dist, 4),
        'qty': round(qty, 1), 'notional': round(notional, 2),
        'conf': conf, 'capital': capital, 'risk_pct': risk_pct,
        'created': now.isoformat(), 'status': 'OPEN', 'be_moved': False,
        'reasons': build_reasons(side, signals.get('1d', {}), signals.get('4h', {}), h1),
        'size_note': size_note,
    }


def proposal_message(p) -> str:
    side_fa = 'خرید (لانگ) 🟢' if p['side'] == 'LONG' else 'فروش (شورت) 🔴'
    stop_pct = p['r'] / p['entry'] * 100
    lines = [
        '💡 <b>پیشنهاد معاملاتی — XRP/USDT</b>',
        'چارچوب مکانیکی برای ترید دستی خودت — تصمیم نهایی و مسئولیت با توست',
        '',
        f'جهت: <b>{side_fa}</b>',
        f'ناحیه ورود: حدود <b>${p["entry"]:.4f}</b>',
        f'حد ضرر: <b>${p["stop"]:.4f}</b> (فاصله {fa(round(stop_pct, 1))}٪)',
        f'هدف اول: <b>${p["tp1"]:.4f}</b> — بعد از رسیدن، حد ضرر را به نقطه ورود منتقل کن',
        f'هدف دوم: <b>${p["tp2"]:.4f}</b>',
        f'حجم: <b>{fa(int(p["qty"]))} XRP</b> (معادل ${fa(int(p["notional"]))}) '
        f'— ریسک {fa(p["risk_pct"])}٪ از سرمایه ${fa(int(p["capital"]))}{p["size_note"]}',
        f'اطمینان: {fa(p["conf"])}٪ — میانگین درصدهای تایم‌فریم‌های هم‌جهت',
        '',
        'دلایل:',
    ]
    lines += [f'▪ {r}' for r in p['reasons']]
    lines += [
        '',
        'ابطال: اگر کندل روزانه از حد ضرر بیرون بسته شود یا روند روزانه «بدون جهت» شود، '
        'ایده باطل است — بدون استدلال اضافه خارج شو.',
        'وقتی معامله بسته شد، نتیجه را با آمار کلی می‌فرستم — سیستم خودش را نمره می‌دهد.',
    ]
    return '\n'.join(lines)


# ============================================================
# پیگیری و نمره‌دهی
# ============================================================
def _fav_pct(p, exit_price) -> float:
    """درصد سود/ضرر به نفع پوزیشن."""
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
        return '📋 آمار عملکرد: هنوز پیشنهادی بسته نشده'
    w, l, b = sb.get('win', 0), sb.get('loss', 0), sb.get('be', 0)
    tot = w + l
    rate = f'{fa(int(round(w / tot * 100)))}٪' if tot else '—'
    return f'📋 آمار عملکرد تا امروز: {fa(w)} برد، {fa(l)} باخت، {fa(b)} سر به سر — نرخ برد {rate}'


def close_and_report(state, p, exit_price, kind, now) -> str:
    """بستن پیشنهاد + پیام نتیجه + به‌روزرسانی آمار. kind: TP2 / SL / EXPIRED"""
    fav = _fav_pct(p, exit_price)
    stop_pct = p['r'] / p['entry'] * 100
    r_mult = fav / stop_pct if stop_pct else 0.0
    side_fa = 'خرید (لانگ)' if p['side'] == 'LONG' else 'فروش (شورت)'

    if kind == 'TP2':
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
    else:  # EXPIRED
        if r_mult >= 0.3:
            _bump(state, 'win')
            title, emoji = 'مهلت تمام شد — در جهت درست', '📗'
            verdict = f'برد {fa(round(fav, 1))}٪ ({fa(round(r_mult, 1))}R)'
        elif r_mult <= -0.3:
            _bump(state, 'loss')
            title, emoji = 'مهلت تمام شد — جهت اشتباه بود', '📕'
            verdict = f'باخت {fa(round(abs(fav), 1))}٪ ({fa(round(r_mult, 1))}R)'
        else:
            _bump(state, 'be')
            title, emoji = 'مهلت تمام شد — بی‌نتیجه', '⚪'
            verdict = f'{fa(round(fav, 1))}٪ (~۰R)'

    lines = [
        f'{emoji} <b>نتیجه پیشنهاد قبلی — {title}</b>',
        '',
        f'جهت: {side_fa} | ورود: ${p["entry"]:.4f} | خروج: ${exit_price:.4f}',
        f'نتیجه: <b>{verdict}</b>',
        '',
        scoreboard_line(state),
        'هر پیشنهاد ثبت و نمره‌دهی می‌شود — اگر نرخ برد بد شود، خودم صریح می‌گویم.',
    ]
    state['proposal'] = None
    state['last_proposal_close'] = now.isoformat()
    return '\n'.join(lines)


# ============================================================
# تیک ایجنت — هر ۱۵ دقیقه در monitor_action اجرا می‌شود
# ============================================================
def agent_tick(state, signals, now) -> list:
    """پیگیری پیشنهاد باز + انقضا + ساخت پیشنهاد جدید. خروجی: پیام‌های آماده ارسال."""
    msgs = []
    price = (signals.get('price') or {}).get('last')

    # --- پیگیری پیشنهاد باز ---
    p = state.get('proposal')
    if p and price:
        if p['side'] == 'LONG':
            hit_sl = price <= p['stop']
            hit_tp1 = price >= p['tp1']
            hit_tp2 = price >= p['tp2']
        else:
            hit_sl = price >= p['stop']
            hit_tp1 = price <= p['tp1']
            hit_tp2 = price <= p['tp2']
        if hit_tp2:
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
                f'پیشنهاد {side_fa} | ورود ${p["entry"]:.4f}\n'
                'حد ضرر به نقطه ورود منتقل شد — این معامله دیگر ضرر ندارد.\n'
                f'هدف دوم: ${p["tp2"]:.4f}'
            )

    # --- انقضا ---
    p = state.get('proposal')
    if p and price:
        try:
            created = datetime.fromisoformat(p['created'])
            if (now - created) > timedelta(hours=PROPOSAL_EXPIRE_HOURS):
                msgs.append(close_and_report(state, p, price, 'EXPIRED', now))
        except Exception:
            pass

    # --- پیشنهاد جدید (فقط اگر باز نیست و کول‌داون گذشت) ---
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
