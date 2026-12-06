"""
Smart, symbol-aware SL/TP + position-sizing engine.

Given only a symbol, a side and a trade *style* (scalp / intraday / swing /
position), this reads live candles off the trading session and works out, on its
own, WHERE the stop belongs (market structure — recent swing highs/lows — with an
ATR-based floor and a broker stop-level guard), WHERE the target belongs (a
reward:risk multiple of that stop, style-defaulted, plus the nearest opposing
structure as a reference), and — from a risk budget stated as a PERCENT of the
account or a fixed money amount — the exact LOT SIZE so that hitting the stop
loses precisely that budget.

It is broker-agnostic: it only calls the canonical Trader interface
(`raw_candles`, `instrument`, `point_size`, `price`, `risk_plan`), so both
ExnessTrader and TraderBase reuse it unchanged. All money it returns is in the
account's own currency (risk_plan cross-rates it).
"""

# Per-style presets. `tf` = timeframe the structure/ATR are read on; `bars` = how
# many candles to pull; `pivot` = the fractal half-width (a swing needs this many
# lower highs / higher lows on each side); `floor_atr` = the stop is never tighter
# than this × ATR (keeps it out of the noise); `buffer_atr` = padding beyond the
# swing so a wick doesn't clip the stop; `rr` = default reward:risk for the target.
STYLES = {
    "scalp":    {"tf": "M5",  "bars": 180, "atr_period": 14, "pivot": 2, "floor_atr": 1.0, "buffer_atr": 0.10, "rr": 1.5},
    "intraday": {"tf": "M15", "bars": 220, "atr_period": 14, "pivot": 3, "floor_atr": 1.2, "buffer_atr": 0.15, "rr": 2.0},
    "swing":    {"tf": "H1",  "bars": 320, "atr_period": 14, "pivot": 3, "floor_atr": 1.5, "buffer_atr": 0.25, "rr": 2.5},
    "position": {"tf": "H4",  "bars": 320, "atr_period": 14, "pivot": 4, "floor_atr": 2.0, "buffer_atr": 0.35, "rr": 3.0},
}
_STYLE_ALIASES = {
    "day": "intraday", "daytrade": "intraday", "day-trade": "intraday", "intra": "intraday",
    "scalping": "scalp", "quick": "scalp", "swings": "swing",
    "longterm": "position", "long-term": "position", "position-trade": "position", "invest": "position",
}
_TF_MIN = {"M1": 1, "M3": 3, "M5": 5, "M10": 10, "M15": 15, "M30": 30,
           "H1": 60, "H2": 120, "H4": 240, "D1": 1440, "W1": 10080}


def resolve_style(style) -> str:
    s = str(style or "intraday").lower().strip()
    s = _STYLE_ALIASES.get(s, s)
    return s if s in STYLES else "intraday"


def atr(candles, period: int = 14):
    """Average True Range (Wilder) in price units over the last `period` bars.
    `candles` are oldest-first dicts with o/h/l/c. None if not enough data."""
    if len(candles) < period + 1:
        return None
    trs = []
    for i in range(1, len(candles)):
        h, l = candles[i]["h"], candles[i]["l"]
        pc = candles[i - 1]["c"]
        trs.append(max(h - l, abs(h - pc), abs(l - pc)))
    # Wilder smoothing over the most recent `period` true ranges.
    window = trs[-period:]
    a = sum(window) / period
    for tr in trs[period:]:                    # continue smoothing if we have more
        a = (a * (period - 1) + tr) / period
    return a


def _pivots(candles, half: int):
    """Fractal swing points. Returns (highs, lows) as lists of (index, price) —
    a bar is a swing high when its high is the strict max of the [i-half, i+half]
    window (mirror for lows). Oldest-first input."""
    highs, lows = [], []
    n = len(candles)
    for i in range(half, n - half):
        hi = candles[i]["h"]
        lo = candles[i]["l"]
        win = candles[i - half:i + half + 1]
        if hi >= max(c["h"] for c in win) and sum(1 for c in win if c["h"] == hi) == 1:
            highs.append((i, hi))
        if lo <= min(c["l"] for c in win) and sum(1 for c in win if c["l"] == lo) == 1:
            lows.append((i, lo))
    return highs, lows


def plan(trader, symbol: str, side: str, *, style: str = "intraday",
         entry: float = None, risk_pct: float = None, risk_money: float = None,
         rr: float = None, basis: str = "equity", sl_mode: str = "structure") -> dict:
    """
    The full smart plan. Delegates the money maths to `trader.risk_plan`, so the
    returned volume / sl / tp / risk / reward / margin are all mutually consistent
    and in the account currency. Adds the structural + volatility reasoning it used.

    sl_mode: "structure" (swing + ATR floor, the default) | "atr" (pure ATR floor,
    ignore structure) | "swing" (structure only, no ATR floor unless no swing found).
    """
    is_buy = str(side).lower().startswith("buy")
    st = resolve_style(style)
    cfg = STYLES[st]
    tf_min = _TF_MIN.get(cfg["tf"], 15)

    ins = trader.instrument(symbol)
    digits = int(ins["digits"])
    pt = trader.point_size(symbol)

    # live prices + spread (padding so a wick/spread doesn't clip the stop)
    bid = float(trader.price(symbol, "bid"))
    ask = float(trader.price(symbol, "ask"))
    spread = max(0.0, ask - bid)
    if entry is None:
        entry = ask if is_buy else bid
    entry = float(entry)

    rows = trader.raw_candles(symbol, tf_min, cfg["bars"], "bid") or []
    a = atr(rows, cfg["atr_period"])
    highs, lows = _pivots(rows, cfg["pivot"]) if rows else ([], [])

    notes = []
    if a is None:
        # No usable candle history — fall back to a spread/points-based minimum so
        # we still return a valid, safe plan rather than failing.
        a = max(spread * 3, 20 * pt)
        notes.append("insufficient candle history for ATR — used a spread-based volatility floor")

    floor_dist = cfg["floor_atr"] * a
    buffer = cfg["buffer_atr"] * a + spread

    # broker minimum stop distance (stop_level is in points)
    stop_level_pts = float(ins.get("stop_level") or 0)
    min_broker_dist = stop_level_pts * pt + spread

    # ── choose the STOP ─────────────────────────────────────────────────────────
    swing_used = None
    sl_basis = "atr"
    if is_buy:
        candidates = [(i, p) for i, p in lows if p < entry]
        swing = max(candidates, key=lambda x: x[0]) if candidates else None   # most recent
    else:
        candidates = [(i, p) for i, p in highs if p > entry]
        swing = max(candidates, key=lambda x: x[0]) if candidates else None

    if sl_mode == "atr" or swing is None:
        sl_dist = floor_dist
        if swing is None and sl_mode != "atr":
            notes.append("no qualifying swing found on this timeframe — used the ATR stop")
    else:
        swing_used = round(swing[1], digits)
        struct_dist = abs(entry - swing[1]) + buffer
        if sl_mode == "swing":
            sl_dist = struct_dist
        else:                                   # "structure": swing, but never tighter than ATR floor
            sl_dist = max(struct_dist, floor_dist)
        sl_basis = "structure"

    sl_dist = max(sl_dist, min_broker_dist)     # respect the broker's stop-level
    sl_price = round(entry - sl_dist if is_buy else entry + sl_dist, digits)

    # ── choose the TARGET ───────────────────────────────────────────────────────
    use_rr = abs(float(rr)) if rr is not None else cfg["rr"]
    # nearest opposing structure in the profit direction (reference / alternative TP)
    if is_buy:
        opp = [(i, p) for i, p in highs if p > entry]
        struct_target = min(opp, key=lambda x: x[1])[1] if opp else None
    else:
        opp = [(i, p) for i, p in lows if p < entry]
        struct_target = max(opp, key=lambda x: x[1])[1] if opp else None

    # ── size + assemble via risk_plan (money maths, account currency) ───────────
    rp = trader.risk_plan(symbol, side, entry=entry,
                          risk_pct=risk_pct, risk_money=risk_money,
                          sl=sl_price, rr=use_rr, basis=basis)
    notes.extend(rp.get("notes") or [])

    tp = rp.get("tp") or {}
    struct_target_r = round(struct_target, digits) if struct_target is not None else None
    struct_target_rr = (round(abs(struct_target - entry) / sl_dist, 2)
                        if struct_target is not None and sl_dist > 0 else None)

    reason = (
        f"{st} {('long' if is_buy else 'short')} on {cfg['tf']}: stop {sl_basis}-based "
        f"{round(sl_dist / pt)} pts away ("
        + (f"below swing {swing_used}" if (is_buy and swing_used is not None)
           else f"above swing {swing_used}" if swing_used is not None
           else f"{cfg['floor_atr']}×ATR")
        + f"), target at {use_rr}R. Sized to risk "
        f"{rp['risk']['pct']}% ({rp['account_currency']} {abs(rp['risk']['money'])})."
    )

    return {
        "symbol": rp["symbol"], "side": rp["side"], "style": st,
        "timeframe": cfg["tf"], "entry": round(entry, digits),
        "account_currency": rp["account_currency"], "quote_currency": rp["quote_currency"],
        "exact": rp["exact"],
        "volume": rp["volume"], "volume_adjustment": rp["volume_adjustment"],
        "risk": rp["risk"], "reward": ({"money": tp.get("money"), "pct": tp.get("pct")} if tp else None),
        "rr": rp["rr"],
        "sl": {**rp["sl"], "basis": sl_basis, "swing_level": swing_used,
               "atr_floor_points": round(floor_dist / pt, 1),
               "broker_min_points": round(min_broker_dist / pt, 1)},
        "tp": ({**tp, "basis": "reward-risk",
                "structure_target": struct_target_r, "structure_target_rr": struct_target_rr}
               if tp else None),
        "atr": {"value": round(a, digits), "period": cfg["atr_period"], "timeframe": cfg["tf"]},
        "structure": {"nearest_swing_low": round(lows[-1][1], digits) if lows else None,
                      "nearest_swing_high": round(highs[-1][1], digits) if highs else None,
                      "swings_scanned": len(highs) + len(lows)},
        "spread_points": round(spread / pt, 1),
        "margin": rp["margin"], "sl_mode": sl_mode,
        "reason": reason, "notes": notes,
    }
