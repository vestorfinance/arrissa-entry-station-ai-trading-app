"""
Government bond-yield integration: a background fetcher reads two sources every
15 minutes and OVERWRITES one row per instrument, like `sentiment`, this is a
live gauge with a short rolling history, not a growing time series, so nothing
accumulates unbounded.

  · Yahoo Finance carries the CBOE yield indices (3M, 5Y, 10Y, 30Y) in 15-minute
    bars: the LIVE level, moving through the US session.
  · The US Treasury's daily par yield curve is the SHAPE: every tenor 1Y–30Y with
    weeks of daily history, published once a business day.

The live value is written over the daily row for the same tenor, so a yield has
both a current number and a real trend. Outside the US session neither source
moves, and the fetcher idles rather than re-reading a number that cannot change.

Each stored yield carries the tradable symbols its rates move (`affected_symbols`)
plus the last ≤30 bars of history. Reads never fetch: the API serves whatever the
fetcher last saved, and refuses to serve it once it is older than two missed polls
(hours, when the market is shut and nothing newer can exist).

The core fetch + classification + yield→symbol mapping lives in
bond-yields-fetcher/bond_yields.py, reused here exactly as fed.py reuses
fed-watch-data-fetcher/fedwatch.py.
"""
import random
import sys
import threading
import time as _time
from datetime import datetime, timezone
from pathlib import Path

# The fetcher travels inside this module, a module carries its dependencies.
_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE / "fetcher"))

import bond_yields as by            # fetch_us_treasury, classify, bonds_for_instrument, …
from psycopg.types.json import Json

import db

POLL_MIN_S, POLL_MAX_S = 870, 930    # ~15 minutes, jittered off the exact mark
MAX_AGE_S = 2400                     # 40 min: two missed polls, not one late one
INTERVAL = "P1D"                     # daily closes: 30 points ≈ 6 weeks of yield trend
LOOKBACK_CAP = 30                    # the API's hard lookback limit (points)

# ── when new yields can actually exist ─────────────────────────────────────────
# Yahoo's yield indices move in 15-MINUTE BARS through the US session, so the
# fetch runs on the same 15-minute beat: any faster re-reads a bar that has not
# changed, any slower and the number on screen is a bar behind the market.
#
# Outside the session there is nothing new to read at all, and at the weekend
# nothing new exists in either source, Friday's close IS the current data until
# Monday, not a stale copy of something better. The fetcher used to poll every 90
# seconds around the clock and call anything over five minutes old "fetching is
# not working", which reported a healthy fetcher as broken every Saturday.
#
# So: poll on the beat while the market moves, idle when it doesn't, and judge
# freshness against what could exist rather than against the clock.
MARKET_FROM_UTC, MARKET_TO_UTC = 12, 22   # ~08:00–18:00 New York: the cash session
                                          # plus the Treasury's afternoon posting
IDLE_MIN_S, IDLE_MAX_S = 1800, 2700   # 30–45 min when nothing new can arrive
MAX_AGE_CLOSED_S = 4 * 3600           # …and the matching freshness allowance

_last_error = None
_last_error_at = None


def publishing_now(now=None) -> bool:
    """Are yields moving right now? Monday–Friday, during the New York session.
    US federal holidays are not modelled: on one, nothing new arrives and the
    fetcher keeps serving the last close, which is the correct answer anyway."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    if now.weekday() >= 5:                       # Saturday, Sunday
        return False
    return MARKET_FROM_UTC <= now.hour < MARKET_TO_UTC


def market_state(now=None) -> dict:
    """What the calendar says, in words a caller can pass straight to a user or a
    model: so 'Friday's curve, on a Sunday' reads as correct rather than broken."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    live = publishing_now(now)
    if live:
        why = ("the US session: the live tenors (3M, 5Y, 10Y, 30Y) update every 15 minutes; "
               "the rest of the curve is the last daily close")
    elif now.weekday() >= 5:
        why = ("the weekend: bond markets are shut, so Friday's close is the current data "
               "until Monday, not a stale copy of something newer")
    else:
        why = ("outside the US session, yields are not moving; the last close is the current "
               "data until New York opens")
    return {"live": live, "note": why,
            "window_utc": f"{MARKET_FROM_UTC:02d}:00–{MARKET_TO_UTC % 24:02d}:00 Mon–Fri"}


def max_age_for(now=None) -> int:
    """How old a saved reading may be before fetching is genuinely broken. Two
    missed 15-minute polls while the market moves; hours when it doesn't."""
    return MAX_AGE_S if publishing_now(now) else MAX_AGE_CLOSED_S


# ── persistence (overwrite in place, like sentiment) ─────────────────────────────
_COLS = ("name", "country", "currency", "tenor", "kind", "last", "prev_close",
         "change", "change_pct", "as_of", "interval", "history", "affected_symbols")


def _accumulated_history(conn, r):
    """History for a yield whose source publishes none.

    The Treasury sends weeks of daily bars; TradingView sends a single number and
    no past at all. A yield with one point has no trend, and a trend is most of
    what a yield is FOR, so for those, each fetch appends its reading to what is
    already stored, one point per distinct minute, capped at the lookback.

    Only applied when the incoming record is that single snapshot: a source that
    brought real history keeps it untouched."""
    incoming = r.get("history") or []
    if len(incoming) > 1:
        return incoming
    row = conn.execute("SELECT history FROM bond_yields WHERE pid = %s", (r["pid"],)).fetchone()
    past = (row and row["history"]) or []
    if len(past) > 1 or (past and incoming and past[-1]["t"] != incoming[0]["t"]):
        merged = [p for p in past if not incoming or p["t"] != incoming[0]["t"]] + incoming
        return merged[-LOOKBACK_CAP:]
    return incoming or past


def save(records: list, known_pids=None) -> int:
    """Upsert every fetched yield. Prune only instruments no longer in the KNOWN
    universe (`known_pids`), never instruments that merely failed to return data
    this cycle, so partial fetches (common when the source throttles a burst)
    accumulate across cycles instead of thrashing."""
    if not records:
        raise RuntimeError("fetch returned no yields")
    with db.connect() as conn:
        for r in records:
            r["history"] = _accumulated_history(conn, r)
            conn.execute(
                f"""INSERT INTO bond_yields (pid, {', '.join(_COLS)}, fetched_at)
                    VALUES (%s, {', '.join(['%s'] * len(_COLS))}, now())
                    ON CONFLICT (pid) DO UPDATE SET
                      {', '.join(f'{c} = EXCLUDED.{c}' for c in _COLS)},
                      fetched_at = EXCLUDED.fetched_at""",
                (r["pid"], r["name"], r["country"], r["currency"], r["tenor"],
                 r["kind"], r["last"], r["prev_close"], r["change"], r["change_pct"],
                 r["as_of"], r["interval"], Json(r["history"]),
                 r["affected_symbols"]),
            )
        if known_pids:
            conn.execute("DELETE FROM bond_yields WHERE pid <> ALL(%s)",
                         (list(known_pids),))
        # Drop rows nothing has refreshed in 6h, so reads never serve dead data as
        # if it were current, a source we stop pulling leaves rather than lingers.
        conn.execute("DELETE FROM bond_yields WHERE fetched_at < now() - interval '6 hours'")
        conn.commit()
    return len(records)


def fetch_once() -> dict:
    """Two sources, each doing the half it is good at.

    The US TREASURY curve is the shape: every tenor from 1Y to 30Y, with weeks of
    daily history behind it, but published once a business day, so between
    publications it is a fixed number however far the market moves.

    YAHOO is the level: the CBOE yield indices in 15-minute bars through the US
    session, for 3M, 5Y, 10Y and 30Y. Its value is written OVER the Treasury row
    for the same tenor, so a tenor gets the live number AND keeps the daily
    history: six weeks of trend rather than seven hours of it. Tenors Yahoo does
    not carry (1Y, 2Y, 3Y, 7Y, 20Y) keep the Treasury figure, and their `as_of`
    says so.

    Investing.com was removed on 2026-08-01: it 403s from this datacenter IP every
    cycle, so it fetched nothing and merely failed on a schedule. `by.fetch_snapshot`
    still exists and still honours BONDS_PROXY, so restoring the non-US legs (gilts,
    bunds, JGBs: which Yahoo does NOT carry) behind a proxy is a small change here."""
    errors = []
    got = {}

    def _try(name, fn):
        try:
            recs = fn()
        except Exception as e:
            errors.append(f"{name}: {e}")
            return []
        if not recs:
            errors.append(f"{name}: returned nothing")
        got[name] = len(recs)
        return recs

    curve = _try("us_treasury", lambda: by.fetch_us_treasury(lookback=LOOKBACK_CAP))
    tv = _try("tradingview", lambda: by.fetch_tradingview(lookback=LOOKBACK_CAP))
    # Yahoo is only called when TradingView has not produced a level, so a healthy
    # day costs one request instead of five to a source we don't need.
    tv_pids = {r["pid"] for r in tv}
    yahoo = []
    if not tv_pids:
        yahoo = _try("yahoo", lambda: by.fetch_yahoo(lookback=LOOKBACK_CAP))

    # HISTORY from the Treasury, LEVEL from whichever live source answered. Applied
    # in order of preference, so the last writer wins on the fields it owns.
    by_pid = {r["pid"]: r for r in curve}
    for r in tv + yahoo:
        base = by_pid.get(r["pid"])
        if base:
            base.update({k: r[k] for k in
                         ("last", "prev_close", "change", "change_pct", "as_of")})
        else:
            by_pid[r["pid"]] = r     # a yield only the live source has (every non-US one)
    records = list(by_pid.values())

    if not records:
        raise RuntimeError("no yields from any source (" + "; ".join(errors) + ")")

    # Pruning to "everything we hold that did not arrive" is only safe when every
    # source ANSWERED. One failed TradingView fetch would otherwise delete all 23
    # non-US yields: including the history they have been accumulating since,
    # which no source can hand back. When anything errored, the 6-hour age sweep
    # in save() does the pruning instead: slower to forget, and it cannot forget
    # something that is merely late.
    known = None
    if not errors:
        known = ({pid for _tenor, pid in by.UST_TENORS.values()}
                 | {pid for pid, _name in by.YAHOO_TENORS.values()}
                 | {r["pid"] for r in records})
    saved = save(records, known_pids=known)
    return {"ok": True, "yields": saved, "sources": got, "errors": errors or None}


# ── shaping ─────────────────────────────────────────────────────────────────────
def _shape(r, now, lookback=LOOKBACK_CAP):
    age = (now - r["fetched_at"]).total_seconds()
    history = r["history"] or []
    if lookback and lookback > 0:
        history = history[-lookback:]
    return {
        "pid": r["pid"],
        "name": r["name"],
        "country": r["country"],
        "currency": r["currency"],
        "tenor": r["tenor"],
        "kind": r["kind"],
        "last": r["last"],
        "prev_close": r["prev_close"],
        "change": r["change"],
        "change_pct": r["change_pct"],
        "as_of": r["as_of"],
        "interval": r["interval"],
        "affected_symbols": r["affected_symbols"],
        "history": history,
        "points": len(history),
        "fetched_at": r["fetched_at"].isoformat(),
        "age_seconds": round(age, 1),
    }


class Stale(Exception):
    """The saved yields are older than the freshness limit."""

    def __init__(self, message, age_seconds=None, fetched_at=None):
        super().__init__(message)
        self.age_seconds = age_seconds
        self.fetched_at = fetched_at


# ── queries (read the database, never fetch) ───────────────────────────────────
# `any` and `all` mean NO FILTER, not an instrument called ANY. A filter is
# normally turned off by omitting it, which works when a person is typing the
# call and fails the moment one is built from a variable: `symbol={{symbol}}`
# has to be able to say "every instrument", and leaving the parameter out is not
# something a value can do. So the word is a value.
_FILTER_OFF = {"any", "all", "*", "none", "everything"}


def _off(value) -> bool:
    return str(value or "").strip().lower() in _FILTER_OFF


def query(symbol=None, currency=None, tenor=None, kind=None, lookback=LOOKBACK_CAP,
          max_age_seconds: int = None) -> dict:
    """Saved bond yields, filtered.

    `symbol` is the strategic filter: pass an instrument (e.g. GBPUSD, gold,
    nasdaq) and you get only the yields that MOVE it, the sovereign yields of the
    currencies it depends on (GBPUSD → UK gilts + US treasuries). `lookback` caps
    how many recent bars each yield carries (1–30). Raises Stale when the newest
    row is past the freshness limit, which means the fetcher has stopped working."""
    lookback = max(1, min(int(lookback or LOOKBACK_CAP), LOOKBACK_CAP))

    q, args, where = "SELECT * FROM bond_yields", [], []
    resolved_ccys = None
    if symbol and not _off(symbol):
        resolved_ccys = by.instrument_currencies(symbol)
        if not resolved_ccys:
            return {"error": f"no sovereign yields drive {symbol}, it isn't an FX "
                             "pair, metal or rate-sensitive index we map yields to",
                    "hint": "try an FX pair (GBPUSD), a metal (gold) or an index (nasdaq)"}
        where.append("upper(currency) = ANY(%s)")
        args.append([c.upper() for c in resolved_ccys])
    if currency and not _off(currency):
        ccys = [c.strip().upper() for c in str(currency).split(",")
                if c.strip() and not _off(c)]
        where.append("upper(currency) = ANY(%s)")
        args.append(ccys)
    if tenor:
        tenors = [t.strip().upper() for t in str(tenor).split(",") if t.strip()]
        where.append("upper(tenor) = ANY(%s)")
        args.append(tenors)
    if kind:
        where.append("lower(kind) = %s")
        args.append(str(kind).lower())
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY currency, tenor"

    with db.connect() as conn:
        rows = conn.execute(q, args).fetchall()
        newest = conn.execute("SELECT max(fetched_at) AS t FROM bond_yields").fetchone()

    if not newest or not newest["t"]:
        raise Stale("no bond yields have been saved yet, the fetcher has never succeeded")
    now = datetime.now(timezone.utc)
    age = (now - newest["t"]).total_seconds()
    # Measured against what COULD exist: five minutes while a curve may be landing,
    # hours when none can. Judging a weekend by the weekday rule reported a working
    # fetcher as broken every Saturday.
    limit = max_age_seconds if max_age_seconds is not None else max_age_for(now)
    market = market_state(now)
    if limit and age > limit:
        raise Stale(
            f"bond yields are stale: last saved {age:.0f}s ago (limit {limit}s) "
            "fetching is not working",
            age_seconds=round(age, 1), fetched_at=newest["t"].isoformat())

    out = [_shape(r, now, lookback=lookback) for r in rows]
    res = {
        "source": ("Yahoo Finance (CBOE yield indices, 15-min bars) for the live tenors "
                   "+ home.treasury.gov (daily par yield curve) for the rest"),
        "fetched_at": newest["t"].isoformat(),
        "age_seconds": round(age, 1),
        # The curve's OWN date, and whether a newer one could exist. Without this a
        # reader sees Thursday's figures on a Saturday and cannot tell whether the
        # feed is behind or the market is simply shut.
        "as_of": out[0]["as_of"] if out else None,
        "market": market,
        "lookback": lookback,
        "count": len(out),
        "yields": out,
    }
    if symbol:
        res["symbol"] = by.resolve_instrument(symbol)
        res["driven_by"] = resolved_ccys       # the currency legs whose yields matter
        if not out:
            res["note"] = (f"{res['symbol']} is driven by {', '.join(resolved_ccys)} "
                           "rates, but no yields for those are currently tracked.")
    return res


def latest(lookback=LOOKBACK_CAP, max_age_seconds: int = MAX_AGE_S) -> dict:
    """Every tracked yield, freshest snapshot."""
    return query(lookback=lookback, max_age_seconds=max_age_seconds)


def tracked() -> list:
    """The yields currently held, with what each one moves."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT pid, name, currency, tenor, kind, affected_symbols "
            "FROM bond_yields ORDER BY currency, tenor").fetchall()
    return [{"pid": r["pid"], "name": r["name"], "currency": r["currency"],
             "tenor": r["tenor"], "kind": r["kind"],
             "affected_symbols": r["affected_symbols"]} for r in rows]


def status() -> dict:
    """Fetcher health: is data still arriving, over how many instruments."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT max(fetched_at) AS t, count(*) AS n FROM bond_yields").fetchone()
    age = (datetime.now(timezone.utc) - row["t"]).total_seconds() if row["t"] else None
    live = publishing_now()
    return {
        "running": _started,
        # Healthy against the limit that APPLIES now, the weekend rule, not the
        # weekday one, or a working fetcher reads as broken every Saturday.
        "healthy": bool(age is not None and age <= max_age_for()),
        "last_fetch_at": row["t"].isoformat() if row["t"] else None,
        "age_seconds": round(age, 1) if age is not None else None,
        "max_age_seconds": max_age_for(),
        "poll_interval_seconds": [POLL_MIN_S, POLL_MAX_S] if live else [IDLE_MIN_S, IDLE_MAX_S],
        "yields_saved": row["n"],
        "interval": INTERVAL,
        "lookback_cap": LOOKBACK_CAP,
        "market": market_state(),
        "last_error": _last_error,
        "last_error_at": _last_error_at.isoformat() if _last_error_at else None,
    }


# ── background fetcher ──────────────────────────────────────────────────────────
_started = False

# Switching a module off must actually switch it off. `_stop` is what makes the
# difference between "nothing reads this any more" and "this has stopped": the
# loop checks it, and waits on it instead of sleeping, so a disable takes effect
# at once rather than after the current interval.
_stop = threading.Event()


def stop_fetcher():
    """Stop the loop. Idempotent, and safe to call when it never started."""
    global _started
    _stop.set()
    _started = False


def start_fetcher():
    global _started
    if _started:
        return
    _started = True
    _stop.clear()
    threading.Thread(target=_loop, daemon=True).start()


def _loop():
    """Poll hard only when a new curve could appear; idle otherwise.

    It keeps polling slowly when the market is shut rather than stopping dead,
    the fetch is one 0.4s CSV, and a fetcher that stops leaves `fetched_at`
    ageing until the row is pruned and bonds returns NOTHING all weekend. Slow
    and alive beats stopped and empty."""
    global _last_error, _last_error_at
    while not _stop.is_set():
        started = _time.monotonic()
        live = publishing_now()
        try:
            fetch_once()
            _last_error, _last_error_at = None, None
            # 60–120s while a curve may be landing, 20–40 min when none can, minus
            # however long the fetch took, so a slow response can't stretch the gap
            # past the freshness window that applies.
            lo, hi = (POLL_MIN_S, POLL_MAX_S) if live else (IDLE_MIN_S, IDLE_MAX_S)
            wait = random.uniform(lo, hi) - (_time.monotonic() - started)
        except Exception as e:
            _last_error, _last_error_at = str(e), datetime.now(timezone.utc)
            # Retry sooner after a failure, so a couple of bad fetches still leave
            # room to recover before the staleness limit trips, but not on a loop
            # tight enough to hammer a source that is down out of hours.
            wait = random.uniform(20, 40) if live else random.uniform(300, 600)
        _stop.wait(max(wait, 5))
