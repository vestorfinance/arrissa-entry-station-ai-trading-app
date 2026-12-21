"""The screens: what the market is doing, in numbers, for every instrument a goal may trade.

This used to read the candles and announce trades: a breakout scored 72, here is the
entry, here is the stop. That was a rule-based trading system with a language model
rubber-stamping it, and it took three trades on candle patterns without once looking at
the news. So this no longer has an opinion. It measures: price, ranges, averages,
volatility, and plain statements of what just happened ("closed above the 20-bar high").
No direction, no score, no entry, no stop. Deciding what any of it means is the model's
job, with everything else the platform knows in front of it.

It is plain arithmetic and costs nothing, so it can run every minute or two all session.
"""
import re
import time
from datetime import datetime, timezone

import market_hours

# (entry timeframe, bias timeframe) in minutes
STYLE_TF = {"scalp": (5, 15), "intraday": (15, 60), "swing": (60, 240), "position": (240, 1440)}
TF_NAME = {1: "M1", 5: "M5", 15: "M15", 30: "M30", 60: "H1", 240: "H4", 1440: "D1"}

# Seconds between scans. Shorter when time is short, because a goal with two hours
# left cannot afford to notice a setup late.
SCAN_EVERY = {"scalp": 60, "intraday": 120, "swing": 600, "position": 1800}

DEFAULT_UNIVERSE = ("XAUUSD", "XAGUSD", "EURUSD", "GBPUSD", "USDJPY", "AUDUSD", "USDCAD",
                    "US500", "USTEC", "US30", "DE30", "USOIL", "BTCUSD", "ETHUSD")
MAX_SYMBOLS = 14
ROTATE_MIN_SLOTS = 6     # screen places always kept for the rest of what it may trade, in turns
BARS = 120

# A market whose spread is a whole normal bar on the goal's own timeframe, or more, costs more to
# get into than a usual bar moves: it leaves the rotation and is measured again after RECHECK_S,
# because spreads move (a rollover spike passes). Owner: "avoid those with humongous amounts of
# dollars in spread and/or straight up untradable markets". Measured on the live account on
# 18 Dec, M5: LTC 14.4x, XRP 6.9x, SOL 5.5x, platinum 1.7x; then a gap down to natural gas 0.8x,
# NZDUSD 0.6x and EURGBP 0.5x at a quiet hour. A line at half a bar dropped those two common pairs;
# below a whole bar the model sees spread_atr and judges. Its own picks stay, named.
TOO_COSTLY = 1.0
RECHECK_S = 1800
_skip: dict = {}         # (account, SYMBOL, entry tf) -> {"until": epoch, "why": words}

# More of each class, screened only when the plan allows that class by name ("indices").
CLASS_EXTRAS = {
    "fx": ("NZDUSD", "USDCHF", "EURJPY", "GBPJPY", "EURGBP", "AUDJPY", "EURAUD"),
    "metals": ("XPTUSD",),
    "indices": ("UK100", "JP225", "AUS200", "FR40", "HK50", "STOXX50"),
    "energy": ("UKOIL", "XNGUSD"),
    "crypto": ("SOLUSD", "XRPUSD", "LTCUSD"),
}

# One instrument, the names brokers give it. The plans and the default screen speak
# Exness's names (US30, USTEC, DE30, USOIL). A broker calling the Dow DJ30, the Nasdaq
# NAS100 or oil WTI had them dropped from the screen without a word, which left a goal on
# "everything" watching only currency pairs. First name first: a broker that has it is
# given it, and the others are only tried when it does not.
ALSO_CALLED = (
    ("XAUUSD", "GOLD"),
    ("XAGUSD", "SILVER"),
    ("XPTUSD", "PLATINUM"),
    ("US500", "SPX500", "SP500", "USA500", "US500CASH", "SPX"),
    ("USTEC", "NAS100", "US100", "USTECH", "NDX100", "NQ100", "USA100", "NASDAQ", "NDX"),
    ("US30", "WS30", "DJ30", "DJI30", "USA30", "DOW30", "DJIA"),
    ("DE30", "DE40", "GER40", "GER30", "DAX40", "DAX"),
    ("UK100", "FTSE100", "UK100CASH", "FTSE"),
    ("JP225", "JPN225", "NIKKEI225", "NI225", "JAP225"),
    ("FR40", "FRA40", "CAC40"),
    ("AUS200", "AU200", "ASX200"),
    ("STOXX50", "EU50", "EUSTX50", "STOXX50E"),
    ("USOIL", "WTI", "XTIUSD", "USOUSD", "WTIUSD", "CRUDE"),
    ("UKOIL", "BRENT", "XBRUSD", "UKOUSD"),
    ("XNGUSD", "NGAS", "NATGAS"),
    ("BTCUSD", "BTCUSDT", "BITCOIN"),
    ("ETHUSD", "ETHUSDT", "ETHEREUM"),
)
_FAMILY = {n: fam for fam in ALSO_CALLED for n in fam}

# What a word in the plan means, for instruments the user ruled in or out by class.
CLASS_PREFIXES = {
    "crypto": ("BTC", "ETH", "XRP", "SOL", "ADA", "DOGE", "LTC", "BNB", "DOT", "AVAX",
               "LINK", "MATIC", "TRX", "SHIB", "BITCOIN", "ETHEREUM"),
    "metals": ("XAU", "XAG", "XPT", "XPD", "XCU", "GOLD", "SILVER", "PLATINUM"),
    "indices": ("US30", "US500", "USTEC", "NAS", "SPX", "DE30", "DE40", "GER", "UK100",
                "JP225", "STOXX", "HK50", "AUS200", "FR40", "US100", "WS30", "DJ30", "DJI",
                "USA30", "USA500", "USA100", "SP500", "NDX", "NQ100", "DAX", "DOW30", "FTSE",
                "JPN225", "NIKKEI", "NI225", "FRA40", "CAC40", "AU200", "ASX200", "EU50",
                "EUSTX50"),
    "energy": ("USOIL", "UKOIL", "XTI", "XBR", "XNG", "WTI", "BRENT", "USOUSD", "UKOUSD",
               "NGAS", "NATGAS", "CRUDE"),
    "fx": ("EUR", "GBP", "USD", "AUD", "NZD", "CAD", "CHF", "JPY"),
}
CLASS_WORDS = {"fx": "Currencies", "metals": "Metals", "indices": "Indices", "energy": "Energy",
               "crypto": "Crypto"}


def core(symbol) -> str:
    """The name without a broker's decoration: 'US30.cash' -> 'US30CASH', '[DJI30]' -> 'DJI30',
    '#US30' -> 'US30'. Suffixes stay; matching allows for them."""
    return re.sub(r"[^A-Z0-9]", "", str(symbol or "").upper())


def _names_for(name) -> tuple:
    n = core(name)
    return _FAMILY.get(n) or (n,)


def _same(sym_core, name) -> bool:
    """Is this broker symbol (its core) the instrument `name`? Exactly, or with a short
    broker suffix: XAUUSDM, US30CASH, GER40I."""
    return sym_core == name or (sym_core.startswith(name) and len(sym_core) - len(name) <= 5
                                and not (name[-1:].isdigit() and sym_core[len(name):len(name) + 1].isdigit()))


def in_class(symbol, cls) -> bool:
    s = core(symbol)
    if cls == "fx":
        # Six letters of two currencies. A prefix alone would call USTEC a currency.
        codes = CLASS_PREFIXES["fx"]
        return len(s) >= 6 and s[:3] in codes and s[3:6] in codes
    return any(s.startswith(p) for p in CLASS_PREFIXES.get(cls, ()))


def class_of(symbol) -> str | None:
    for c in ("metals", "energy", "crypto", "indices", "fx"):
        if in_class(symbol, c):
            return c
    return None


def _named(s, names) -> bool:
    """Does the symbol fall under any of these plan names, under whatever name the broker uses?"""
    raw, c = str(s or "").upper(), core(s)
    for a in names:
        a = str(a).upper()
        if raw.startswith(a) or a in raw:
            return True
        if any(_same(c, n) for n in _names_for(a)):
            return True
    return False


def allowed(symbol, hard) -> bool:
    """Does the plan let this goal trade this? One answer, used by the screens and by
    the guard alike, so the agent is never shown what it may not touch. A plan that says
    US30 means the Dow on a broker that calls it DJ30, for an allow and a ban alike."""
    s = str(symbol or "").upper()
    if _named(s, hard.get("instruments_deny") or []):
        return False
    if any(in_class(s, c) for c in (hard.get("deny_classes") or [])):
        return False
    allow = [str(a).upper() for a in (hard.get("instruments_allow") or [])]
    classes = hard.get("allow_classes") or []
    if allow or classes:
        return _named(s, allow) or any(in_class(s, c) for c in classes)
    return True


def resolve(t, name, instruments=None):
    """This broker's symbol for `name`, or None when it has no such instrument. A name with
    known aliases is tried under each of them in turn; any other goes through the chat's
    resolver (which also reads words like 'gold')."""
    import agent
    rows = instruments if instruments is not None else (t.instruments() or [])
    fam = _FAMILY.get(core(name))
    if fam:
        cores = [(core(i.get("symbol")), str(i.get("symbol"))) for i in rows]
        for n in fam:
            hits = [sym for c, sym in cores if _same(c, n)]
            if hits:
                hits.sort(key=lambda sym: (core(sym) != n, len(sym)))
                return hits[0]
        return None
    try:
        r = agent._resolve_symbol(t, name)
    except Exception:
        return None
    have = {str(i.get("symbol")).upper() for i in rows}
    return r if str(r).upper() in have else None


def _acct(t) -> str:
    return str(t if isinstance(t, (str, int)) else getattr(t, "account", "") or "")


def _skip_key(t, sym, etf):
    return (_acct(t), str(sym).upper(), etf)


def skipped(t, sym, etf=None) -> str | None:
    """Why this market is off the rotation on this account now, or None. `t` is the trader or
    the account number; any timeframe when `etf` is None."""
    now = time.time()
    for k, v in list(_skip.items()):
        if v["until"] <= now:
            _skip.pop(k, None)
            continue
        if k[:2] == _skip_key(t, sym, etf)[:2] and (etf is None or k[2] == etf):
            return v["why"]
    return None


def untradable(t, sym) -> str | None:
    """The broker's own word that no new trade can open on it (disabled, close only)."""
    try:
        mode = (t.instrument(sym) or {}).get("trade_mode")
    except Exception:
        return None
    m = str(mode).strip().lower() if mode is not None else ""
    if m in ("0", "3") or "disabl" in m or "close" in m:
        return "the broker allows no new trades on it"
    return None


def universe_report(goal, t, turn=None) -> dict:
    """What this goal screens now, as this broker names it, and what it cannot trade and why.
    The client sees this: "why only currency pairs?" deserves an answer on the page.

    Its own picks (watch_instruments, and instruments the client named) stay on the screen every
    scan. The places left go round everything else it may trade, every class and the second-tier
    markets too, a few at a time, so nothing it may trade is ever out of sight. Once a goal named
    EURUSD and GBPUSD it saw only those two for hours, and SOL, XRP, EURJPY or the other indices
    were never screened on "all" (owner, 18 Dec: "it must continuously look for other better
    things to trade, including crypto, just about anything, because we said all")."""
    plan = goal.get("plan") or {}
    hard, soft = plan.get("hard") or {}, plan.get("soft") or {}
    ranked = _ranked_report(goal, t, hard, soft)
    if ranked:
        return ranked
    picks = list(hard.get("instruments_allow") or []) + list(soft.get("watch_instruments") or [])
    extras = [x for c in CLASS_EXTRAS.values() for x in c]
    etf = STYLE_TF.get(soft.get("style") or "intraday", STYLE_TF["intraday"])[0]
    acct = (hard.get("accounts") or [None])[0] or _acct(t)
    rows = t.instruments() or []
    mine, rest, left, seen = [], [], [], set()
    for n in picks + list(DEFAULT_UNIVERSE) + extras:
        key = _FAMILY.get(core(n), (core(n),))[0]
        if key in seen:
            continue
        seen.add(key)
        said = n in picks or n in DEFAULT_UNIVERSE      # the extras are skipped quietly
        r = resolve(t, n, rows)
        if not r:
            if said:
                left.append({"name": n, "why": "this broker does not offer it under any name we know"})
            continue
        if r in mine or r in rest:
            continue
        if not allowed(r, hard):
            if said:
                left.append({"name": r, "why": "outside what this goal may trade"})
            continue
        if n not in picks:
            why = skipped(acct, r, etf)
            if why:
                left.append({"name": r, "why": why})
                continue
        (mine if n in picks else rest).append(r)
    keep = MAX_SYMBOLS - min(ROTATE_MIN_SLOTS, len(rest))
    for r in mine[keep:]:
        left.append({"name": r, "why": f"it keeps {keep} of its own picks on screen at once"})
    mine = mine[:keep]
    slots = MAX_SYMBOLS - len(mine)
    if len(rest) > slots:
        turn = int(time.time() // 60) if turn is None else int(turn)
        start = (turn * slots) % len(rest)
        now = [rest[(start + i) % len(rest)] for i in range(slots)]
    else:
        now = rest
    return {"watching": [{"symbol": r, "class": class_of(r)} for r in mine + now], "left_out": left,
            "own_picks": mine, "in_turns": [r for r in rest if r not in now]}


def top_10(goal) -> dict | None:
    """The goal's own top ten from the account's latest full-analysis ranking, or None."""
    try:
        import autopilot_rank
        return autopilot_rank.for_goal(goal)
    except Exception:
        return None


def _ranked_report(goal, t, hard, soft) -> dict | None:
    """The screen when there is a ranking: the instruments the client named, then the goal's top
    ten, and nothing else. The model's own watch picks stay only where they made the ten.
    Owner, 21 Dec: find the top ten by full analysis "then it must trade those"."""
    top = top_10(goal)
    if not top:
        return None
    style = soft.get("style") or "intraday"
    etf = STYLE_TF.get(style, STYLE_TF["intraday"])[0]
    acct = (hard.get("accounts") or [None])[0] or _acct(t)
    rows = t.instruments() or []
    named, left = [], []
    for n in hard.get("instruments_allow") or []:
        r = resolve(t, n, rows)
        if not r:
            left.append({"name": n, "why": "this broker does not offer it under any name we know"})
        elif r not in named and allowed(r, hard):
            named.append(r)
    ranked = []
    for x in top["top"]:
        r = str(x.get("symbol") or "")
        if not r or r in named or r in ranked:
            continue
        why = skipped(acct, r, etf)
        if why:
            left.append({"name": r, "why": why})
            continue
        ranked.append(r)
    watching = named + ranked
    return {"watching": [{"symbol": r, "class": class_of(r)} for r in watching], "left_out": left,
            "own_picks": named, "in_turns": [], "top_10": top}


def outside_top_10(goal, symbol) -> dict | None:
    """The goal's top ten when `symbol` is neither in it nor named by the client, else None.
    No ranking means no limit from it: the goal trades what its plan allows, as before."""
    top = top_10(goal)
    if not top:
        return None
    s = str(symbol or "").upper()
    if s in {str(x.get("symbol") or "").upper() for x in top["top"]}:
        return None
    if _named(s, ((goal.get("plan") or {}).get("hard") or {}).get("instruments_allow") or []):
        return None
    return top


def universe(goal, t) -> list:
    """What this goal is allowed to look at, as this broker names it."""
    return [w["symbol"] for w in universe_report(goal, t)["watching"]]


def offer(t, hard=None) -> dict:
    """What this account can trade, class by class, inside `hard`'s limits: the screen's
    instruments and the extras of every class. Continuum is shown this so it stops reaching
    for currency pairs by habit, and can say what the broker does not have."""
    hard = hard or {}
    rows = t.instruments() or []
    out, missing = {}, []
    for n in list(DEFAULT_UNIVERSE) + [x for c in CLASS_EXTRAS.values() for x in c]:
        r = resolve(t, n, rows)
        if not r:
            missing.append(n)
            continue
        if not allowed(r, hard):
            continue
        c = class_of(r) or "other"
        if r not in out.setdefault(c, []):
            out[c].append(r)
    return {"by_class": out, "not_on_this_broker": missing}


# ── indicators, on plain lists ────────────────────────────────────────────────
def ema(vals, n):
    if len(vals) < n:
        return None
    k = 2.0 / (n + 1)
    out = sum(vals[:n]) / n
    for v in vals[n:]:
        out = v * k + out * (1 - k)
    return out


def atr(rows, n=14):
    if len(rows) < n + 1:
        return None
    trs = [max(float(rows[i]["h"]) - float(rows[i]["l"]),
               abs(float(rows[i]["h"]) - float(rows[i - 1]["c"])),
               abs(float(rows[i]["l"]) - float(rows[i - 1]["c"]))) for i in range(1, len(rows))]
    return sum(trs[-n:]) / n


def rsi(vals, n=14):
    if len(vals) < n + 1:
        return None
    gains = losses = 0.0
    for a, b in zip(vals[-n - 1:-1], vals[-n:]):
        d = b - a
        gains += max(d, 0.0)
        losses += max(-d, 0.0)
    if losses == 0:
        return 100.0
    return 100.0 - 100.0 / (1.0 + gains / losses)


# ── the measurements ──────────────────────────────────────────────────────────
def analyse(entry_rows, bias_rows, bid, ask, day_rows=None) -> dict:
    """Measure one instrument from its candles. Pure: no broker, no database, so it can
    be tested with made-up bars. `rows` run oldest first with the open bar last."""
    closed = entry_rows[:-1]
    if len(closed) < 60:
        return {"readable": False}
    a = atr(closed)
    if not a:
        return {"readable": False}
    cs = [float(r["c"]) for r in closed]
    last = closed[-1]
    o, h, l, c = float(last["o"]), float(last["h"]), float(last["l"]), float(last["c"])
    prior = closed[-21:-1]
    hi20 = max(float(r["h"]) for r in prior)
    lo20 = min(float(r["l"]) for r in prior)
    span = max(h - l, 1e-12)
    spread = max(ask - bid, 0.0)
    out = {"readable": True, "atr": a, "ema20": ema(cs, 20), "ema50": ema(cs, 50),
           "high20": hi20, "low20": lo20, "rsi": rsi(cs), "spread_atr": spread / a,
           "range_pos": (bid - lo20) / max(hi20 - lo20, 1e-12), "bar_time": last.get("t"),
           "moves": []}
    higher = bias_rows[:-1]
    if higher:
        hc = [float(r["c"]) for r in higher]
        out.update(htf_close=hc[-1], htf_ema20=ema(hc, 20), htf_ema50=ema(hc, 50))

    # The day, because five-minute bars alone mislead. Nasdaq closing above its 20-bar high
    # on M5 is a very different thing the morning after a 7% fall, and the first sitting
    # with this board called exactly that bounce an accelerating downtrend.
    if day_rows and len(day_rows) >= 2:
        today, prior_day = day_rows[-1], day_rows[-2]
        if float(prior_day["c"]):
            out["day_change_pct"] = round((bid / float(prior_day["c"]) - 1) * 100, 2)
        if len(day_rows) >= 3 and float(day_rows[-3]["c"]):
            out["prev_day_change_pct"] = round((float(prior_day["c"]) / float(day_rows[-3]["c"]) - 1) * 100, 2)
        out.update(day_high=float(today["h"]), day_low=float(today["l"]))

    # What just happened, as statements of fact. Reading them is not done here.
    if c > hi20:
        out["moves"].append(f"closed above the 20-bar high {hi20:.5g}")
    if c < lo20:
        out["moves"].append(f"closed below the 20-bar low {lo20:.5g}")
    if bid > hi20 and c <= hi20:
        out["moves"].append(f"trading above the 20-bar high {hi20:.5g} now")
    if ask < lo20 and c >= lo20:
        out["moves"].append(f"trading below the 20-bar low {lo20:.5g} now")
    if l < lo20 <= c:
        out["moves"].append(f"traded through the 20-bar low {lo20:.5g} and closed back above it")
    if h > hi20 >= c:
        out["moves"].append(f"traded through the 20-bar high {hi20:.5g} and closed back below it")
    if span >= 1.8 * a:
        out["moves"].append(f"an outsized bar, {span / a:.1f} ATR")
    return out


def scan(goal, t) -> dict:
    """Go across the screens once. Returns {board, moves, failed, at, tf}."""
    style = ((goal.get("plan") or {}).get("soft") or {}).get("style") or "intraday"
    etf, btf = STYLE_TF.get(style, STYLE_TF["intraday"])
    board, moves, failed, idle, dropped = [], [], 0, [], []
    tf = TF_NAME.get(etf, str(etf))
    report = universe_report(goal, t)
    own = set(report.get("own_picks") or [])
    # The goal's own account first: Continuum asks by account number, whatever the trader object holds.
    acct = ((((goal.get("plan") or {}).get("hard") or {}).get("accounts") or [None])[0]) or _acct(t)
    for sym in [w["symbol"] for w in report["watching"]]:
        try:
            cat = next((i.get("category") for i in t.instruments()
                        if str(i.get("symbol")).upper() == str(sym).upper()), None)
            if not market_hours.is_open(sym, cat):
                idle.append(sym)
                continue
            bid, ask = float(t.price(sym, "bid")), float(t.price(sym, "ask"))
            read = analyse(t.raw_candles(sym, etf, BARS, "bid"),
                           t.raw_candles(sym, btf, BARS, "bid"), bid, ask,
                           t.raw_candles(sym, 1440, 3, "bid"))
        except Exception:
            failed += 1
            idle.append(sym)        # no live prices: its market has not opened, or the feed is down
            continue
        if not read.get("readable"):
            continue
        digits = _digits(t, sym)

        def rnd(v):
            return round(v, digits) if v is not None else None
        row = {"symbol": sym, "bid": rnd(bid), "ask": rnd(ask), "atr": rnd(read["atr"]),
               "ema20": rnd(read["ema20"]), "ema50": rnd(read["ema50"]),
               "high20": rnd(read["high20"]), "low20": rnd(read["low20"]),
               "rsi": round(read["rsi"], 1) if read.get("rsi") is not None else None,
               "where_in_range": round(read["range_pos"], 2),
               "spread_atr": round(read["spread_atr"], 3) if ask > bid else None,
               "day_change_pct": read.get("day_change_pct"),
               "prev_day_change_pct": read.get("prev_day_change_pct"),
               "day_high": rnd(read.get("day_high")), "day_low": rnd(read.get("day_low")),
               "htf_close": rnd(read.get("htf_close")), "htf_ema20": rnd(read.get("htf_ema20")),
               "htf_ema50": rnd(read.get("htf_ema50")),
               # What one ATR of stop costs at the smallest size, so "too small an account
               # for this instrument" is a number it can see rather than a refusal it hits.
               "min_lot_risk_per_atr": _min_lot_risk(t, sym, read["atr"]),
               "moves": [f"{tf} {m}" for m in read["moves"]], "_atr": read["atr"], "_bar": read["bar_time"]}
        board.append(row)
    # A quote with no spread is not known yet, never free: MT5 answers a market it has only just
    # started following from its last bar, which on some markets records none (platinum read
    # 1311.61/1311.61, then 1311.61/1315.61 two seconds later). Read those again now that their
    # ticks have had the rest of the scan to arrive.
    for row in board:
        if row["spread_atr"] is None:
            try:
                b, a = float(t.price(row["symbol"], "bid")), float(t.price(row["symbol"], "ask"))
            except Exception:
                continue
            if a > b:
                d = _digits(t, row["symbol"])
                row.update(bid=round(b, d), ask=round(a, d), spread_atr=round((a - b) / row["_atr"], 3))
    # Too costly, or closed to new trades: off the rotation for a while and named, with the reason.
    # Its own picks stay on the screen, named the same way.
    kept = []
    for row in board:
        sym, cost = row["symbol"], row["spread_atr"]
        why = untradable(t, sym) or (f"its spread is {cost:.1f}x its normal {tf} bar: getting in costs more "
                                     f"than a usual {tf} bar moves" if cost is not None and cost >= TOO_COSTLY else None)
        if why:
            dropped.append({"symbol": sym, "why": why, "kept_as_your_pick": sym in own})
            if sym not in own:
                _skip[_skip_key(acct, sym, etf)] = {"until": time.time() + RECHECK_S, "why": why}
                continue
        bar = row.pop("_bar")
        row.pop("_atr")
        kept.append(row)
        for what in row["moves"]:
            moves.append({"symbol": sym, "what": what, "bar_time": bar})
    board = kept
    return {"board": board, "moves": moves, "failed": failed, "style": style, "not_trading": idle,
            "too_costly": dropped,
            "universe": report, "at": datetime.now(timezone.utc).isoformat(),
            "tf": tf, "htf": TF_NAME.get(btf, str(btf))}


def _digits(t, sym) -> int:
    try:
        return int(t.instrument(sym)["digits"])
    except Exception:
        return 5


def _min_lot_risk(t, sym, risk_price):
    """Money at risk at this broker's smallest size for this stop distance."""
    try:
        ins = t.instrument(sym)
        vol = float(ins.get("volume_min") or 0.01)
        mpu = float(t.point_value(sym, vol)["money_per_price_unit"])
        return round(float(risk_price) * mpu, 2)
    except Exception:
        return None
