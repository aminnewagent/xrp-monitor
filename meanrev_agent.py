# -*- coding: utf-8 -*-
"""
ایجنت mean-reversion XRP/USDT — فرضیه‌ی واحد، تمیز، الگوریتمیک.

فرضیه (H2 — تأییدشده با backtest causal روی ۱۰۴ روز):
  XRP در تایم‌فریم ۱۵ دقیقه بعد از حرکت افراطی به میانگین برمی‌گردد.
  ورود: وقتی RSI(14) ≥ ۸۰ (اشباع خرید) → SHORT (fade)
        وقتی RSI(14) ≤ ۲۰ (اشباع فروش) → LONG (fade)
  فیلتر: فاصله‌ی قیمت از EMA20 باید ≥ ۱×ATR باشد (نه فقط RSI حدی در بازار فلت).

  چرا این کار می‌کند: XRP ۱۵m mean-reverting است. RSI حدی + فاصله از میانگین =
  حرکت افراطی که غالباً برمی‌گردد. این همان نقطه‌ای است که ایجنت قدیم نقضش می‌کرد
  (با مومنتوم وارد می‌شد، نه خلاف).

مدل ریسک (مطابق backtest که +۰.۲۷R داد):
  entry = close کندل سیگنال
  stop = 1.5×ATR(15m)    (معقول — نه تنگ)
  TP = 2R                (single target، بدون BE-move)
  time-stop = ۳ ساعت (۱۲ کندل)
  cooldown = ۶۰ دقیقه
  حجم = درصد ریسک ثابت از سرمایه (بدون اهرم)

اصلاحات نمره‌دهی (صداقت آمار):
  #A/#A+: extremeهای ذخیره‌شده از زمان ورود + fetch کندل‌های اخیر (حفره skip اسلات)
  #B: SL-first محافظه‌کارانه در کندل مبهم

نتایج backtest causal (۱۰۴ روز، ۱۰۰۰۰ کندل):
  FULL: n=80, قطعی ۵۲.۷٪, EV +۰.۲۷R
  RECENT ۳۱ روز: n=27, قطعی ۴۷.۸٪, EV +۰.۲۱R
  (خط سر به سر 1:2 R:R = ۳۳.۳٪)

هشدار: چارچوب مکانیکی است، نه توصیه مالی. تأخیر ~۱۵ دقیقه. بعد از اسپرد، انتظار ~+۰.۲۲R خالص.
"""
import os
from datetime import datetime, timedelta

from trend_engine import tehran_now, recent_15m_extremes, fa, SYMBOL_DISPLAY

CAPITAL_DEFAULT = 1000.0
RISK_PCT_DEFAULT = 1.0
PROPOSAL_COOLDOWN_MIN = 60
PROPOSAL_EXPIRE_MIN = 180     # time-stop 3 ساعت
ATR_STOP_MULT = 1.5
RRR = 2.0
MIN_STOP_PCT = 0.8

# پارامترهای فرضیه‌ی H2
RSI_OVERBOUGHT = 80
RSI_OVERSOLD = 20
DIST_ATR_MIN = 1.0            # حداقل فاصله از EMA20 به کسرِ ATR


def _num(env, default):
    try:
        return float(os.getenv(env, '') or default)
    except (TypeError, ValueError):
        return default


def get_capital():
    return _num('TRADING_CAPITAL_USDT', CAPITAL_DEFAULT)


def get_risk_pct():
    return _num('RISK_PER_TRADE_PCT', RISK_PCT_DEFAULT)


# ============================================================
# سیگنال H2 — mean-reversion
# ============================================================
def h2_signal(df, at_index=None):
    """در آخرین کندل (یا at_index) سیگنال mean-reversion را چک کن.
    برمی‌گرداند: {'side': 'LONG'/'SHORT', 'reason': str} یا None."""
    import numpy as np
    rsi = df['rsi'].values
    c = df['close'].values
    e20 = df['ema20'].values
    a = df['atr'].values
    n = len(df)
    t = (n - 1) if at_index is None else at_index
    if t < 0 or t >= n:
        return None
    if np.isnan(rsi[t]) or np.isnan(a[t]) or a[t] <= 0 or np.isnan(e20[t]):
        return None
    dist = abs(c[t] - e20[t]) / a[t]
    if dist < DIST_ATR_MIN:
        return None
    if rsi[t] >= RSI_OVERBOUGHT:
        return {'side': 'SHORT',
                'reason': f'RSI {int(rsi[t])} (اشباع خرید) + فاصله {dist:.1f}×ATR از EMA20 — انتظار بازگشت به میانگین'}
    if rsi[t] <= RSI_OVERSOLD:
        return {'side': 'LONG',
                'reason': f'RSI {int(rsi[t])} (اشباع فروش) + فاصله {dist:.1f}×ATR از EMA20 — انتظار بازگشت به میانگین'}
    return None


# ============================================================
# ساخت پیشنهاد
# ============================================================
def build_proposal(market_state, now):
    if 'error' in market_state:
        return None
    df = market_state['df']
    price = market_state['price']['last']
    atr = market_state['atr']
    if not atr or atr <= 0:
        return None

    sig = h2_signal(df)
    if sig is None:
        return None
    side = sig['side']

    stop_dist = ATR_STOP_MULT * atr
    min_stop = price * MIN_STOP_PCT / 100.0
    if stop_dist < min_stop:
        stop_dist = min_stop

    if side == 'LONG':
        stop = price - stop_dist
        tp = price + RRR * stop_dist
    else:
        stop = price + stop_dist
        tp = price - RRR * stop_dist

    capital = get_capital()
    risk_pct = get_risk_pct()
    requested_risk = capital * risk_pct / 100.0
    max_qty = capital / price
    max_risk = max_qty * stop_dist
    risk_amt = min(requested_risk, max_risk)
    qty = risk_amt / stop_dist
    notional = qty * price
    size_note = ''
    if notional > capital:
        qty = capital / price; notional = capital
        risk_amt = qty * stop_dist
        size_note = ' — حجم به کل سرمایه محدود شد'
    elif risk_amt < requested_risk:
        actual = risk_amt / capital * 100
        size_note = f' — ریسک واقعی به {fa(round(actual, 2))}٪ کاهش یافت'

    stop_pct = stop_dist / price * 100
    return {
        'side': side, 'entry': round(price, 4),
        'stop': round(stop, 4), 'tp': round(tp, 4),
        'r': round(stop_dist, 4),
        'qty': round(qty, 1), 'notional': round(notional, 2),
        'risk_amt': round(risk_amt, 2),
        'rsi': int(df['rsi'].iloc[-1]) if not _is_nan(df['rsi'].iloc[-1]) else None,
        'capital': capital, 'risk_pct': risk_pct,
        'created': now.isoformat(), 'status': 'OPEN',
        'max_high': None, 'min_low': None,
        'reason': sig['reason'],
        'stop_pct': round(stop_pct, 2),
        'size_note': size_note,
    }


def _is_nan(v):
    try:
        import math
        return math.isnan(v)
    except Exception:
        return False


def proposal_message(p):
    side_fa = 'خرید (لانگ) 🟢' if p['side'] == 'LONG' else 'فروش (شورت) 🔴'
    lines = [
        f'⚡ <b>پیشنهاد mean-reversion — {SYMBOL_DISPLAY}</b>',
        'فرضیه: بازگشت به میانگین بعد از حرکت افراطی (RSI حدی + فاصله از EMA)',
        'چارچوب مکانیکی برای ترید دستی — تصمیم و مسئولیت با توست',
        '',
        f'جهت: <b>{side_fa}</b>',
        f'ناحیه ورود: حدود <b>${p["entry"]:.4f}</b>',
        f'حد ضرر: <b>${p["stop"]:.4f}</b> (فاصله {fa(p["stop_pct"])}٪)',
        f'🎯 هدف: <b>${p["tp"]:.4f}</b> (۲R)',
        f'⏱ تایم‌استاپ: ۳ ساعت — اگر نه به هدف رسید نه ضرر، ببند',
        f'حجم: <b>{fa(int(p["qty"]))} XRP</b> (معادل ${fa(int(p["notional"]))}) '
        f'— ریسک {fa(p["risk_pct"])}٪ از سرمایه ${fa(int(p["capital"]))}{p["size_note"]}',
        '',
        f'چرا: {p["reason"]}',
        '',
        'ابطال: اگر کندل ۱۵m خلاف جهت ببندد یا حد ضرر بخورد، بدون استدلال خارج شو.',
        'وقتی معامله بسته شد، نتیجه را با آمار کلی می‌فرستم.',
    ]
    return '\n'.join(lines)


# ============================================================
# پیگیری و نمره‌دهی
# ============================================================
def _fav_pct(p, exit_price):
    pct = (exit_price / p['entry'] - 1) * 100
    return pct if p['side'] == 'LONG' else -pct


def _bump(state, kind):
    sb = state.setdefault('scoreboard', {'total': 0, 'win': 0, 'loss': 0, 'be': 0})
    sb['total'] += 1
    if kind == 'win': sb['win'] += 1
    elif kind == 'loss': sb['loss'] += 1
    else: sb['be'] += 1


def scoreboard_line(state):
    sb = state.get('scoreboard') or {}
    if not sb.get('total'):
        return '📋 آمار: هنوز معامله‌ای بسته نشده'
    w, l, b = sb.get('win', 0), sb.get('loss', 0), sb.get('be', 0)
    tot = w + l
    rate = f'{fa(int(round(w / tot * 100)))}٪' if tot else '—'
    return f'📋 آمار: {fa(w)} برد، {fa(l)} باخت، {fa(b)} سر به سر — نرخ برد {rate}'


def close_and_report(state, p, exit_price, kind, now):
    fav = _fav_pct(p, exit_price)
    stop_pct = p['r'] / p['entry'] * 100
    r_mult = fav / stop_pct if stop_pct else 0.0
    side_fa = 'خرید (لانگ)' if p['side'] == 'LONG' else 'فروش (شورت)'

    if kind == 'TP':
        _bump(state, 'win'); title, emoji = 'هدف رسید — برد', '📗'
        verdict = f'برد {fa(round(fav, 1))}٪ (+۲R)'
    elif kind == 'SL':
        _bump(state, 'loss'); title, emoji = 'حد ضرر خورد', '📕'
        verdict = f'باخت {fa(round(abs(fav), 1))}٪ (−۱R)'
    else:
        if r_mult >= 0.3:
            _bump(state, 'win'); title, emoji = 'تایم‌استاپ — در جهت درست بود', '📗'
            verdict = f'برد {fa(round(fav, 1))}٪ ({fa(round(r_mult, 1))}R)'
        elif r_mult <= -0.3:
            _bump(state, 'loss'); title, emoji = 'تایم‌استاپ — جهت اشتباه بود', '📕'
            verdict = f'باخت {fa(round(abs(fav), 1))}٪ ({fa(round(r_mult, 1))}R)'
        else:
            _bump(state, 'be'); title, emoji = 'تایم‌استاپ — بی‌نتیجه', '⚪'
            verdict = f'{fa(round(fav, 1))}٪ (~۰R)'

    lines = [
        f'{emoji} <b>نتیجه معامله قبلی — {title}</b>',
        '',
        f'جهت: {side_fa} | ورود: ${p["entry"]:.4f} | خروج: ${exit_price:.4f}',
        f'نتیجه: <b>{verdict}</b>',
        '',
        scoreboard_line(state),
        'هر معامله ثبت می‌شود — آمار صادقانه.',
    ]
    state['proposal'] = None
    state['last_proposal_close'] = now.isoformat()
    return '\n'.join(lines)


# ============================================================
# تیک ایجنت
# ============================================================
def agent_tick(state, market_state, now):
    msgs = []
    if 'error' in market_state:
        return msgs
    price = market_state['price']['last']
    candle_high = market_state.get('last_high')
    candle_low = market_state.get('last_low')

    # --- پیگیری معامله‌ی باز ---
    p = state.get('proposal')
    if p and price:
        rc_max = rc_min = None
        try:
            created = datetime.fromisoformat(p['created'])
            rc_max, rc_min = recent_15m_extremes(created)
        except Exception:
            pass
        cand_h = [x for x in [p.get('max_high'), candle_high, price, rc_max] if x is not None]
        cand_l = [x for x in [p.get('min_low'), candle_low, price, rc_min] if x is not None]
        if cand_h: p['max_high'] = round(max(cand_h), 4)
        if cand_l: p['min_low'] = round(min(cand_l), 4)
        max_h = p.get('max_high') or price
        min_l = p.get('min_low') or price
        if p['side'] == 'LONG':
            hit_sl = min_l <= p['stop']
            hit_tp = max_h >= p['tp']
        else:
            hit_sl = max_h >= p['stop']
            hit_tp = min_l <= p['tp']
        if hit_sl:
            msgs.append(close_and_report(state, p, p['stop'], 'SL', now))
        elif hit_tp:
            msgs.append(close_and_report(state, p, p['tp'], 'TP', now))

    # --- تایم‌استاپ ---
    p = state.get('proposal')
    if p and price:
        try:
            created = datetime.fromisoformat(p['created'])
            if (now - created) > timedelta(minutes=PROPOSAL_EXPIRE_MIN):
                msgs.append(close_and_report(state, p, price, 'EXPIRED', now))
        except Exception:
            pass

    # --- معامله‌ی جدید ---
    if not state.get('proposal') and price:
        lc = state.get('last_proposal_close')
        if lc:
            try:
                if (now - datetime.fromisoformat(lc)) < timedelta(minutes=PROPOSAL_COOLDOWN_MIN):
                    return msgs
            except Exception:
                pass
        newp = build_proposal(market_state, now)
        if newp:
            state['proposal'] = newp
            msgs.append(proposal_message(newp))
    return msgs
