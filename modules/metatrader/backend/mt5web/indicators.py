"""Technical indicators computed from OHLC bars.

Each function returns a list the same length as the input, with ``None`` in the
lookback region before the indicator has enough data. Formulas follow MetaTrader
conventions (Wilder smoothing for RSI/ATR, typical-price CCI, slowed Stochastic).
"""

from __future__ import annotations

import math


def sma(values: list[float], period: int) -> list:
    out = [None] * len(values)
    if period <= 0:
        return out
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= period:
            s -= values[i - period]
        if i >= period - 1:
            out[i] = s / period
    return out


def ema(values: list[float], period: int) -> list:
    out = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    k = 2.0 / (period + 1)
    prev = sum(values[:period]) / period  # seed with SMA
    out[period - 1] = prev
    for i in range(period, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def lwma(values: list[float], period: int) -> list:
    """Linear weighted MA (LWMA/WMA): weights 1..period, newest heaviest."""
    out = [None] * len(values)
    if period <= 0:
        return out
    denom = period * (period + 1) / 2
    for i in range(period - 1, len(values)):
        acc = 0.0
        for j in range(period):
            acc += values[i - period + 1 + j] * (j + 1)
        out[i] = acc / denom
    return out


def moving_average(values: list[float], period: int, method: str = "s") -> list:
    m = (method or "s")[:1].lower()
    if m == "e":
        return ema(values, period)
    if m in ("l", "w"):
        return lwma(values, period)
    return sma(values, period)


def rsi(closes: list[float], period: int = 14) -> list:
    out = [None] * len(closes)
    if period <= 0 or len(closes) <= period:
        return out
    gains = losses = 0.0
    for i in range(1, period + 1):
        ch = closes[i] - closes[i - 1]
        gains += max(ch, 0.0)
        losses += max(-ch, 0.0)
    avg_g, avg_l = gains / period, losses / period
    out[period] = 100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l)
    for i in range(period + 1, len(closes)):
        ch = closes[i] - closes[i - 1]
        avg_g = (avg_g * (period - 1) + max(ch, 0.0)) / period
        avg_l = (avg_l * (period - 1) + max(-ch, 0.0)) / period
        out[i] = 100.0 if avg_l == 0 else 100 - 100 / (1 + avg_g / avg_l)
    return out


def _true_range(highs, lows, closes):
    tr = [None] * len(closes)
    for i in range(len(closes)):
        if i == 0:
            tr[i] = highs[i] - lows[i]
        else:
            tr[i] = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]),
                        abs(lows[i] - closes[i - 1]))
    return tr


def atr(highs, lows, closes, period: int = 14) -> list:
    out = [None] * len(closes)
    if period <= 0 or len(closes) <= period:
        return out
    tr = _true_range(highs, lows, closes)
    prev = sum(tr[1:period + 1]) / period
    out[period] = prev
    for i in range(period + 1, len(closes)):
        prev = (prev * (period - 1) + tr[i]) / period
        out[i] = prev
    return out


def stddev(values: list[float], period: int = 20) -> list:
    out = [None] * len(values)
    for i in range(period - 1, len(values)):
        window = values[i - period + 1:i + 1]
        m = sum(window) / period
        out[i] = math.sqrt(sum((x - m) ** 2 for x in window) / period)
    return out


def bollinger(closes, period: int = 20, dev: float = 2.0):
    mid = sma(closes, period)
    sd = stddev(closes, period)
    upper = [None] * len(closes)
    lower = [None] * len(closes)
    for i in range(len(closes)):
        if mid[i] is not None and sd[i] is not None:
            upper[i] = mid[i] + dev * sd[i]
            lower[i] = mid[i] - dev * sd[i]
    return upper, mid, lower


def envelopes(closes, period: int = 14, dev_pct: float = 0.1, method: str = "s"):
    base = moving_average(closes, period, method)
    upper = [None] * len(closes)
    lower = [None] * len(closes)
    for i in range(len(closes)):
        if base[i] is not None:
            upper[i] = base[i] * (1 + dev_pct / 100.0)
            lower[i] = base[i] * (1 - dev_pct / 100.0)
    return upper, base, lower


def stochastic(highs, lows, closes, k_period=14, d_period=3, slowing=3):
    n = len(closes)
    raw = [None] * n
    for i in range(k_period - 1, n):
        hh = max(highs[i - k_period + 1:i + 1])
        ll = min(lows[i - k_period + 1:i + 1])
        raw[i] = 50.0 if hh == ll else (closes[i] - ll) / (hh - ll) * 100
    raw_vals = [x for x in raw if x is not None]
    slowed_full = sma(raw_vals, slowing)
    slowed = [None] * n
    j = 0
    for i in range(n):
        if raw[i] is not None:
            slowed[i] = slowed_full[j]
            j += 1
    sv = [x for x in slowed if x is not None]
    d_full = sma(sv, d_period)
    d = [None] * n
    j = 0
    for i in range(n):
        if slowed[i] is not None:
            d[i] = d_full[j]
            j += 1
    return slowed, d  # %K (slowed), %D


def cci(highs, lows, closes, period: int = 14) -> list:
    out = [None] * len(closes)
    tp = [(highs[i] + lows[i] + closes[i]) / 3 for i in range(len(closes))]
    for i in range(period - 1, len(closes)):
        window = tp[i - period + 1:i + 1]
        m = sum(window) / period
        mean_dev = sum(abs(x - m) for x in window) / period
        out[i] = 0.0 if mean_dev == 0 else (tp[i] - m) / (0.015 * mean_dev)
    return out


def williams_r(highs, lows, closes, period: int = 14) -> list:
    out = [None] * len(closes)
    for i in range(period - 1, len(closes)):
        hh = max(highs[i - period + 1:i + 1])
        ll = min(lows[i - period + 1:i + 1])
        out[i] = 0.0 if hh == ll else (hh - closes[i]) / (hh - ll) * -100
    return out


# --- more trend / MAs ------------------------------------------------------
def smma(values: list[float], period: int) -> list:
    """Smoothed MA (Wilder)."""
    out = [None] * len(values)
    if period <= 0 or len(values) < period:
        return out
    prev = sum(values[:period]) / period
    out[period - 1] = prev
    for i in range(period, len(values)):
        prev = (prev * (period - 1) + values[i]) / period
        out[i] = prev
    return out


def _ema_of(series, period):
    """EMA over a series that may contain leading None."""
    out = [None] * len(series)
    k = 2.0 / (period + 1)
    prev = None
    for i, v in enumerate(series):
        if v is None:
            continue
        prev = v if prev is None else v * k + prev * (1 - k)
        out[i] = prev
    return out


def dema(values, period):
    e1 = ema(values, period)
    e2 = _ema_of(e1, period)
    return [None if e1[i] is None or e2[i] is None else 2 * e1[i] - e2[i]
            for i in range(len(values))]


def tema(values, period):
    e1 = ema(values, period)
    e2 = _ema_of(e1, period)
    e3 = _ema_of(e2, period)
    return [None if None in (e1[i], e2[i], e3[i]) else 3 * e1[i] - 3 * e2[i] + e3[i]
            for i in range(len(values))]


def ama(closes, period=10, fast=2, slow=30):
    """Kaufman Adaptive Moving Average."""
    out = [None] * len(closes)
    if len(closes) <= period:
        return out
    fsc, ssc = 2 / (fast + 1), 2 / (slow + 1)
    prev = closes[period - 1]
    out[period - 1] = prev
    for i in range(period, len(closes)):
        direction = abs(closes[i] - closes[i - period])
        vol = sum(abs(closes[k] - closes[k - 1]) for k in range(i - period + 1, i + 1))
        er = direction / vol if vol else 0.0
        sc = (er * (fsc - ssc) + ssc) ** 2
        prev = prev + sc * (closes[i] - prev)
        out[i] = prev
    return out


def frama(highs, lows, closes, period=14):
    """Fractal Adaptive Moving Average (period should be even)."""
    out = [None] * len(closes)
    if period < 2 or len(closes) < period:
        return out
    half = period // 2
    prev = closes[period - 1]
    out[period - 1] = prev
    for i in range(period, len(closes)):
        w = slice(i - period + 1, i + 1)
        h1 = max(highs[i - period + 1:i - half + 1]); l1 = min(lows[i - period + 1:i - half + 1])
        h2 = max(highs[i - half + 1:i + 1]); l2 = min(lows[i - half + 1:i + 1])
        h3 = max(highs[w]); l3 = min(lows[w])
        n1 = (h1 - l1) / half; n2 = (h2 - l2) / half; n3 = (h3 - l3) / period
        if n1 > 0 and n2 > 0 and n3 > 0:
            d = (math.log(n1 + n2) - math.log(n3)) / math.log(2)
        else:
            d = 1.0
        alpha = max(0.01, min(1.0, math.exp(-4.6 * (d - 1))))
        prev = alpha * closes[i] + (1 - alpha) * prev
        out[i] = prev
    return out


def vidya(closes, cmo_period=9, ema_period=12):
    """Chande's Variable Index Dynamic Average."""
    out = [None] * len(closes)
    if len(closes) <= cmo_period:
        return out
    k = 2 / (ema_period + 1)
    prev = closes[cmo_period - 1]
    out[cmo_period - 1] = prev
    for i in range(cmo_period, len(closes)):
        up = dn = 0.0
        for j in range(i - cmo_period + 1, i + 1):
            ch = closes[j] - closes[j - 1]
            up += max(ch, 0.0); dn += max(-ch, 0.0)
        cmo = 0.0 if (up + dn) == 0 else abs((up - dn) / (up + dn))
        a = k * cmo
        prev = closes[i] * a + prev * (1 - a)
        out[i] = prev
    return out


# --- oscillators -----------------------------------------------------------
def macd(closes, fast=12, slow=26, signal=9):
    ef, es = ema(closes, fast), ema(closes, slow)
    main = [None if ef[i] is None or es[i] is None else ef[i] - es[i]
            for i in range(len(closes))]
    vals = [x for x in main if x is not None]
    sig_full = sma(vals, signal)  # MT5 signal line = SMA of the MACD line
    sig = [None] * len(closes); j = 0
    for i in range(len(closes)):
        if main[i] is not None:
            sig[i] = sig_full[j]; j += 1
    hist = [None if main[i] is None or sig[i] is None else main[i] - sig[i]
            for i in range(len(closes))]
    return {"main": main, "signal": sig, "histogram": hist}


def osma(closes, fast=12, slow=26, signal=9):
    m = macd(closes, fast, slow, signal)
    return m["histogram"]


def momentum(closes, period=14):
    out = [None] * len(closes)
    for i in range(period, len(closes)):
        if closes[i - period]:
            out[i] = closes[i] / closes[i - period] * 100
    return out


def adx(highs, lows, closes, period=14):
    n = len(closes)
    plus_dm = [0.0] * n; minus_dm = [0.0] * n; tr = _true_range(highs, lows, closes)
    for i in range(1, n):
        up = highs[i] - highs[i - 1]; dn = lows[i - 1] - lows[i]
        plus_dm[i] = up if (up > dn and up > 0) else 0.0
        minus_dm[i] = dn if (dn > up and dn > 0) else 0.0
    str_ = smma(tr, period); sp = smma(plus_dm, period); sm = smma(minus_dm, period)
    plus_di = [None] * n; minus_di = [None] * n; dx = [None] * n
    for i in range(n):
        if str_[i] and sp[i] is not None and sm[i] is not None and str_[i] != 0:
            plus_di[i] = 100 * sp[i] / str_[i]; minus_di[i] = 100 * sm[i] / str_[i]
            s = plus_di[i] + minus_di[i]
            dx[i] = 0.0 if s == 0 else 100 * abs(plus_di[i] - minus_di[i]) / s
    dxv = [x for x in dx if x is not None]
    adx_full = smma(dxv, period); adx_line = [None] * n; j = 0
    for i in range(n):
        if dx[i] is not None:
            adx_line[i] = adx_full[j]; j += 1
    return {"adx": adx_line, "plus_di": plus_di, "minus_di": minus_di}


def parabolic_sar(highs, lows, step=0.02, maximum=0.2):
    n = len(highs)
    out = [None] * n
    if n < 2:
        return out
    up = highs[1] >= highs[0]
    sar = lows[0] if up else highs[0]
    ep = highs[0] if up else lows[0]
    af = step
    out[0] = sar
    for i in range(1, n):
        sar = sar + af * (ep - sar)
        if up:
            sar = min(sar, lows[i - 1], lows[i - 2] if i >= 2 else lows[i - 1])
            if lows[i] < sar:
                up = False; sar = ep; ep = lows[i]; af = step
            elif highs[i] > ep:
                ep = highs[i]; af = min(af + step, maximum)
        else:
            sar = max(sar, highs[i - 1], highs[i - 2] if i >= 2 else highs[i - 1])
            if highs[i] > sar:
                up = True; sar = ep; ep = highs[i]; af = step
            elif lows[i] < ep:
                ep = lows[i]; af = min(af + step, maximum)
        out[i] = sar
    return out


def demarker(highs, lows, period=14):
    n = len(highs)
    demax = [0.0] * n; demin = [0.0] * n
    for i in range(1, n):
        demax[i] = max(highs[i] - highs[i - 1], 0.0)
        demin[i] = max(lows[i - 1] - lows[i], 0.0)
    a = sma(demax, period); b = sma(demin, period)
    out = [None] * n
    for i in range(n):
        if a[i] is not None and b[i] is not None:
            out[i] = 0.0 if (a[i] + b[i]) == 0 else a[i] / (a[i] + b[i])
    return out


def bulls_power(highs, closes, period=13):
    e = ema(closes, period)
    return [None if e[i] is None else highs[i] - e[i] for i in range(len(closes))]


def bears_power(lows, closes, period=13):
    e = ema(closes, period)
    return [None if e[i] is None else lows[i] - e[i] for i in range(len(closes))]


def force_index(closes, volumes, period=13):
    raw = [None] * len(closes)
    for i in range(1, len(closes)):
        raw[i] = volumes[i] * (closes[i] - closes[i - 1])
    vals = [x for x in raw if x is not None]
    smoothed = sma(vals, period)
    out = [None] * len(closes); j = 0
    for i in range(len(closes)):
        if raw[i] is not None:
            out[i] = smoothed[j]; j += 1
    return out


def rvi(opens, highs, lows, closes, period=10):
    n = len(closes)
    vu = [None] * n; vd = [None] * n
    for i in range(3, n):
        vu[i] = ((closes[i] - opens[i]) + 2 * (closes[i - 1] - opens[i - 1])
                 + 2 * (closes[i - 2] - opens[i - 2]) + (closes[i - 3] - opens[i - 3])) / 6
        vd[i] = ((highs[i] - lows[i]) + 2 * (highs[i - 1] - lows[i - 1])
                 + 2 * (highs[i - 2] - lows[i - 2]) + (highs[i - 3] - lows[i - 3])) / 6
    main = [None] * n
    for i in range(3 + period - 1, n):
        num = sum(vu[i - period + 1:i + 1]); den = sum(vd[i - period + 1:i + 1])
        main[i] = 0.0 if den == 0 else num / den
    sig = [None] * n
    for i in range(3, n):
        if None not in (main[i], main[i - 1], main[i - 2], main[i - 3]):
            sig[i] = (main[i] + 2 * main[i - 1] + 2 * main[i - 2] + main[i - 3]) / 6
    return {"main": main, "signal": sig}


def trix(closes, period=14):
    e1 = ema(closes, period); e2 = _ema_of(e1, period); e3 = _ema_of(e2, period)
    out = [None] * len(closes)
    for i in range(1, len(closes)):
        if e3[i] is not None and e3[i - 1]:
            out[i] = (e3[i] - e3[i - 1]) / e3[i - 1] * 100
    return out


def awesome(highs, lows):
    median = [(highs[i] + lows[i]) / 2 for i in range(len(highs))]
    f, s = sma(median, 5), sma(median, 34)
    return [None if f[i] is None or s[i] is None else f[i] - s[i]
            for i in range(len(highs))]


def accelerator(highs, lows):
    ao = awesome(highs, lows)
    vals = [x for x in ao if x is not None]
    sm = sma(vals, 5); ao_sma = [None] * len(ao); j = 0
    for i in range(len(ao)):
        if ao[i] is not None:
            ao_sma[i] = sm[j]; j += 1
    return [None if ao[i] is None or ao_sma[i] is None else ao[i] - ao_sma[i]
            for i in range(len(ao))]


# --- volume indicators -----------------------------------------------------
def obv(closes, volumes):
    out = [None] * len(closes)
    if not closes:
        return out
    acc = 0.0; out[0] = 0.0
    for i in range(1, len(closes)):
        if closes[i] > closes[i - 1]:
            acc += volumes[i]
        elif closes[i] < closes[i - 1]:
            acc -= volumes[i]
        out[i] = acc
    return out


def accumulation_distribution(highs, lows, closes, volumes):
    out = [None] * len(closes); acc = 0.0
    for i in range(len(closes)):
        rng = highs[i] - lows[i]
        clv = 0.0 if rng == 0 else ((closes[i] - lows[i]) - (highs[i] - closes[i])) / rng
        acc += clv * volumes[i]
        out[i] = acc
    return out


def mfi(highs, lows, closes, volumes, period=14):
    n = len(closes); tp = [(highs[i] + lows[i] + closes[i]) / 3 for i in range(n)]
    pos = [0.0] * n; neg = [0.0] * n
    for i in range(1, n):
        mf = tp[i] * volumes[i]
        if tp[i] > tp[i - 1]:
            pos[i] = mf
        elif tp[i] < tp[i - 1]:
            neg[i] = mf
    out = [None] * n
    for i in range(period, n):
        p = sum(pos[i - period + 1:i + 1]); q = sum(neg[i - period + 1:i + 1])
        out[i] = 100.0 if q == 0 else 100 - 100 / (1 + p / q)
    return out


def market_facilitation_index(highs, lows, volumes):
    """Bill Williams BW MFI = (high - low) / volume."""
    return [None if not volumes[i] else (highs[i] - lows[i]) / volumes[i]
            for i in range(len(highs))]


# --- Bill Williams ---------------------------------------------------------
def _shift_forward(series, n):
    out = [None] * len(series)
    for i in range(len(series)):
        if 0 <= i - n < len(series):
            out[i] = series[i - n]
    return out


def alligator(highs, lows, jaw=13, jaw_shift=8, teeth=8, teeth_shift=5,
              lips=5, lips_shift=3):
    median = [(highs[i] + lows[i]) / 2 for i in range(len(highs))]
    return {"jaw": _shift_forward(smma(median, jaw), jaw_shift),
            "teeth": _shift_forward(smma(median, teeth), teeth_shift),
            "lips": _shift_forward(smma(median, lips), lips_shift)}


def gator(highs, lows, **kw):
    a = alligator(highs, lows, **kw)
    up = [None] * len(highs); lo = [None] * len(highs)
    for i in range(len(highs)):
        if a["jaw"][i] is not None and a["teeth"][i] is not None:
            up[i] = abs(a["jaw"][i] - a["teeth"][i])
        if a["teeth"][i] is not None and a["lips"][i] is not None:
            lo[i] = -abs(a["teeth"][i] - a["lips"][i])
    return {"upper": up, "lower": lo}


def fractals(highs, lows):
    n = len(highs); up = [None] * n; dn = [None] * n
    for i in range(2, n - 2):
        if highs[i] > highs[i - 1] and highs[i] > highs[i - 2] \
                and highs[i] > highs[i + 1] and highs[i] > highs[i + 2]:
            up[i] = highs[i]
        if lows[i] < lows[i - 1] and lows[i] < lows[i - 2] \
                and lows[i] < lows[i + 1] and lows[i] < lows[i + 2]:
            dn[i] = lows[i]
    return {"up": up, "down": dn}


def ichimoku(highs, lows, closes, tenkan=9, kijun=26, senkou=52):
    n = len(closes)

    def midline(period):
        out = [None] * n
        for i in range(period - 1, n):
            out[i] = (max(highs[i - period + 1:i + 1]) + min(lows[i - period + 1:i + 1])) / 2
        return out

    t = midline(tenkan); k = midline(kijun); sb = midline(senkou)
    sa = [None if t[i] is None or k[i] is None else (t[i] + k[i]) / 2 for i in range(n)]
    return {"tenkan": t, "kijun": k,
            "senkou_a": _shift_forward(sa, kijun),
            "senkou_b": _shift_forward(sb, kijun),
            "chikou": [closes[i + kijun] if i + kijun < n else None for i in range(n)]}
