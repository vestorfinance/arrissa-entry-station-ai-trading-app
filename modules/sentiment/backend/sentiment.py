"""
Myfxbook retail sentiment integration: a background fetcher pulls community
long/short positioning and OVERWRITES one row per symbol, this is a live gauge,
not a time series, so nothing accumulates.

Source: the official JSON API, and ONLY the API. Its daily quota (~150 requests)
is the design constraint, so the fetch interval is that budget divided by the
hours worth spending it on, see below. The HTML outlook page was the fallback
until 2026-08-01, when Cloudflare began 403ing it on every curl_cffi profile we
have; keeping it only turned a spent quota into an alarming error message.

Only instruments we would actually trade are kept (see SYMBOLS): the majors and
liquid crosses, gold/silver, oil/gas, BTC/ETH and the main indices. Myfxbook's
long tail of exotics (USDCZK, ZARJPY, XAUJPY, palladium, …) is dropped at write
time, so it never reaches the database.

Reads never fetch: the API serves whatever the fetcher last saved, and refuses
to serve it once it is more than 60 seconds old.

Reuses the scraper in myfxbook-sentiment/myfxbook_sentiment.py.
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

import myfxbook_sentiment as mfx     # the scraper module (fetch_sentiment)

import db

# ── the quota is the design constraint ─────────────────────────────────────────
# Myfxbook's API allows about 150 requests a DAY, and everything below is that one
# number divided by the hours worth spending it on.
#
# We do not spend it on the daily rollover hour, when the market is shut and
# positioning cannot change, which leaves 23 hours:
#
#     23 hours = 1380 minutes;  1380 / 150 = 9.2 minutes an interval.
#
# Rounded to 9.5 so the budget is not spent to the last call: 1380 / 9.5 = 145,
# leaving five for a restart, a manual refresh or a retry. The old setting called
# it every 30–60s cycle, some 1,400 a day, which spent the allowance before
# lunch and left the fetcher falling through to an HTML page Cloudflare blocks.
#
# Nor do we spend it at the weekend: retail positioning is frozen from Friday's
# close to Sunday's open, so a call then buys a copy of what we already hold.
API_INTERVAL_S = 570                 # 9.5 minutes ⇒ 145 calls across a 23-hour day
DAILY_BUDGET = 150                   # what the source allows, for the arithmetic above
API_COOLDOWN_S = 1800                # after a daily-quota hit, skip the API for 30 min

# ── when the market is open ────────────────────────────────────────────────────
# The FX week turns on New York's 17:00, which is 21:00 UTC on summer time and
# 22:00 UTC on winter time, so the hour is DERIVED from the New York clock
# rather than hard-coded, and the DST switch needs no maintenance.
#
#   · every day: the rollover hour itself is shut;
#   · the week: opens Sunday at the hour AFTER rollover, closes Friday at it.
CLOSED_HOURS = 1                     # the rollover break, in hours
# Read tolerance while the market is open: three missed windows. Tighter than
# that and a read between refreshes would 503 on data that is perfectly current
# for a source that changes a few times an hour.
MAX_AGE_S = 1800
# …and while it is shut, nothing newer can exist, so age is not a fault. Long
# enough to cover a whole weekend without a single read failing.
MAX_AGE_CLOSED_S = 60 * 3600
API_EXTRA_MAX_AGE_S = 1800           # drop API-only symbols once their cache is this old

_last_error = None
_last_error_at = None
_api_cooldown_until = 0.0            # monotonic time until which we skip the API
_api_last_attempt = 0.0             # monotonic time of the last API attempt
_api_rows = []                      # cached last successful API fetch (for coverage)
_api_rows_at_m = 0.0                # monotonic time that cache was taken
_api_rows_at_w = None               # wall-clock time that cache was taken (real age)
_last_source = None                 # 'html' | 'html+api', how the last save was built

# ── the tradable universe ───────────────────────────────────────────────────────
# Everything Myfxbook reports that isn't in here is discarded. Index/energy/crypto
# names cover the variants different Myfxbook sources use for the same market.
_MAJORS = ["EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD"]
_CROSSES = [
    "EURGBP", "EURJPY", "EURCHF", "EURAUD", "EURCAD", "EURNZD",
    "GBPJPY", "GBPCHF", "GBPAUD", "GBPCAD", "GBPNZD",
    "AUDJPY", "AUDCHF", "AUDCAD", "AUDNZD",
    "NZDJPY", "NZDCHF", "NZDCAD",
    "CADJPY", "CADCHF", "CHFJPY",
]
_METALS = ["XAUUSD", "XAGUSD"]
_ENERGY = ["USOIL", "XTIUSD", "XBRUSD", "XNGUSD"]     # WTI ×2 feeds, Brent, nat gas
_CRYPTO = ["BTCUSD", "ETHUSD"]
_INDICES = ["US30", "US500", "SP500", "NAS100", "US2000", "GER30", "UK100",
            "FRA40", "EURO50", "JPN225", "AUS200", "HK50", "CN50", "IT40", "SPA35"]

CATEGORY = {s: c for group, c in (
    (_MAJORS, "major"), (_CROSSES, "cross"), (_METALS, "metal"),
    (_ENERGY, "energy"), (_CRYPTO, "crypto"), (_INDICES, "index"),
) for s in group}
CATEGORIES = ("major", "cross", "metal", "energy", "crypto", "index")

# Friendly names → the symbol Myfxbook actually uses, so callers can ask for
# "gold" or "nasdaq". Note SP500 is a real Myfxbook symbol distinct from US500,
# so it is deliberately NOT aliased away.
ALIASES = {
    "GOLD": "XAUUSD", "XAU": "XAUUSD", "SILVER": "XAGUSD", "XAG": "XAGUSD",
    "OIL": "USOIL", "CRUDE": "USOIL", "WTI": "USOIL", "USCRUDE": "USOIL",
    "BRENT": "XBRUSD", "UKOIL": "XBRUSD", "UKCRUDE": "XBRUSD",
    "GAS": "XNGUSD", "NGAS": "XNGUSD", "NATGAS": "XNGUSD", "NATURALGAS": "XNGUSD",
    "BTC": "BTCUSD", "BITCOIN": "BTCUSD", "XBTUSD": "BTCUSD",
    "ETH": "ETHUSD", "ETHEREUM": "ETHUSD",
    "SPX": "US500", "SPX500": "US500",
    "DOW": "US30", "DJIA": "US30", "DJI30": "US30", "WS30": "US30",
    "NASDAQ": "NAS100", "NDX": "NAS100", "NDX100": "NAS100", "USTEC": "NAS100",
    "DAX": "GER30", "GER40": "GER30", "DAX30": "GER30", "DAX40": "GER30",
    "DE30": "GER30", "DE40": "GER30",
    "FTSE": "UK100", "UKX": "UK100",
    "NIKKEI": "JPN225", "JP225": "JPN225",
    "CAC": "FRA40", "CAC40": "FRA40", "FR40": "FRA40",
    "ASX": "AUS200", "ASX200": "AUS200",
    "STOXX": "EURO50", "STOXX50": "EURO50", "EU50": "EURO50", "EUSTX50": "EURO50",
    "IBEX": "SPA35", "IBEX35": "SPA35", "MIB": "IT40", "FTSEMIB": "IT40",
    "CHINA50": "CN50", "CHN50": "CN50", "HSI": "HK50", "HANGSENG": "HK50",
    "RUSSELL": "US2000", "RUT": "US2000",
}


def resolve_symbol(query: str) -> str:
    """Normalise a user's symbol: 'eur/usd' → EURUSD, 'gold' → XAUUSD."""
    q = (query or "").upper().replace("/", "").replace("-", "").replace("_", "").replace(" ", "")
    return ALIASES.get(q, q)


# ── the FX week, in UTC ────────────────────────────────────────────────────────
def rollover_hour_utc(now=None) -> int:
    """The UTC hour the trading day turns over: 21 on New York summer time, 22 on
    winter time. Read from the New York clock itself, so the March and November
    switches happen on their own and nothing here needs editing twice a year."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        offset = now.astimezone(ZoneInfo("America/New_York")).utcoffset()
        return 21 if offset and offset.total_seconds() == -4 * 3600 else 22
    except Exception:
        return 21 if 3 <= now.month <= 10 else 22     # crude fallback, right most of the year


def market_open(now=None) -> bool:
    """Is retail positioning capable of changing right now?

    Shut for a few minutes at rollover every day, and from Friday's rollover until
    Sunday's: the weekend, when the book is frozen and a fetch buys a copy of
    what we already hold."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    h, wd = now.hour, now.weekday()          # Monday = 0 … Sunday = 6
    close_h = rollover_hour_utc(now)
    # Quotes resume a few minutes after rollover, not an hour after: shutting the whole hour
    # skipped the first hour of every trading day (the same mistake market_hours had).
    mins, close_m = h * 60 + now.minute, close_h * 60
    reopen_m = close_m + 5

    if wd == 5:                              # Saturday: shut all day
        return False
    if wd == 4 and h >= close_h:             # Friday: shut from the close
        return False
    if wd == 6:                              # Sunday: shut until the week opens
        return mins >= reopen_m
    return not (close_m <= mins < reopen_m)  # the short daily pause


def market_state(now=None) -> dict:
    """The calendar in words, so 'Friday's numbers on a Sunday' reads as correct
    rather than as a broken fetcher."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    close_h = rollover_hour_utc(now)
    live = market_open(now)
    if live:
        why = "the FX week is open, positioning is moving"
    elif now.weekday() in (4, 5, 6):
        why = ("the weekend: the book is frozen from Friday's close until Sunday's open, "
               "so the last reading is the current one")
    else:
        why = "the daily rollover hour, the market is shut and positioning cannot change"
    return {"open": live, "note": why,
            "rollover_utc": f"{close_h:02d}:00–{(close_h + CLOSED_HOURS) % 24:02d}:00",
            "season": "summer (New York DST)" if close_h == 21 else "winter"}


def max_age_for(now=None) -> int:
    """How stale a reading may be before the fetcher is genuinely broken,
    measured against our own interval while the market is open, and against the
    weekend when it is shut."""
    return MAX_AGE_S if market_open(now) else MAX_AGE_CLOSED_S


# ── persistence (overwrite in place) ────────────────────────────────────────────
_COLS = ("category", "long_percent", "short_percent", "long_volume", "short_volume",
         "long_positions", "short_positions", "total_positions", "avg_long_price",
         "avg_short_price", "long_distance_pips", "short_distance_pips",
         "popularity_percent", "current_price", "source")


def save(rows: list) -> int:
    """Upsert the tradable subset of a fetch, then drop any symbol that stopped
    being reported: the table always mirrors the latest fetch exactly."""
    # Drop symbols Myfxbook lists but has no positioning for (0% long AND 0%
    # short, e.g. SP500/EURO50), saving those would look like real sentiment.
    keep = [r for r in rows
            if (r.get("symbol") or "").upper() in CATEGORY
            and (r.get("long_percent") or r.get("short_percent"))]
    if not keep:
        raise RuntimeError("fetch returned no tracked symbols")
    with db.connect() as conn:
        for r in keep:
            sym = r["symbol"].upper()
            # `_ts` lets a merged, cached API row keep its TRUE age; None ⇒ now().
            conn.execute(
                f"""INSERT INTO sentiment (symbol, {', '.join(_COLS)}, fetched_at)
                    VALUES (%s, {', '.join(['%s'] * len(_COLS))}, COALESCE(%s, now()))
                    ON CONFLICT (symbol) DO UPDATE SET
                      {', '.join(f'{c} = EXCLUDED.{c}' for c in _COLS)},
                      fetched_at = EXCLUDED.fetched_at""",
                (sym, CATEGORY[sym], r.get("long_percent"), r.get("short_percent"),
                 r.get("long_volume"), r.get("short_volume"),
                 r.get("long_positions"), r.get("short_positions"), r.get("total_positions"),
                 r.get("avg_long_price"), r.get("avg_short_price"),
                 r.get("long_distance_pips"), r.get("short_distance_pips"),
                 r.get("popularity_percent"), r.get("current_price"),
                 r.get("source", "myfxbook"), r.get("_ts")),
            )
        conn.execute("DELETE FROM sentiment WHERE symbol <> ALL(%s)",
                     ([r["symbol"].upper() for r in keep],))
        conn.commit()
    return len(keep)


def fetch_once(force: bool = False) -> dict:
    """Refresh the table, at the rate the SOURCE allows rather than the rate we
    would like.

    Myfxbook's JSON API has a DAILY REQUEST QUOTA, a few hundred, not unlimited,
    whatever an earlier comment here claimed. Calling it once per 30–60s cycle
    burned the whole day's allowance before lunch ("API limit reached [requests
    today: 148]"), after which the fetcher fell through to the HTML outlook page,
    which Cloudflare now 403s on EVERY curl_cffi profile we have. So the visible
    symptom was an HTML error, and the actual cause was spending the quota.

    So the API is called on API_INTERVAL_S, which is sized to fit inside the
    quota with room to spare, and every other cycle is a no-op. Retail
    positioning moves in hours; nothing is lost by reading it every ten minutes.

    The HTML outlook page is no longer used at all. Cloudflare 403s it on every
    curl_cffi profile we have (all ten tried, all refused), so keeping it as a
    fallback only converted a quota problem into a scary error message. API
    only: and paced so the API never runs out."""
    global _api_cooldown_until, _api_last_attempt, _last_source
    now_m = _time.monotonic()
    now_w = datetime.now(timezone.utc)

    # Spend nothing on a shut market: positioning is frozen, so a call would buy
    # a copy of what we already hold, and the quota is the scarce thing here.
    if not force and not market_open(now_w):
        return {"ok": True, "symbols": 0, "via": "cached", "skipped": True,
                "market": market_state(now_w)["note"],
                "api_cooldown_s": max(0, round(_api_cooldown_until - now_m))}

    rows = None
    used = None
    due = force or (now_m - _api_last_attempt) >= API_INTERVAL_S

    # 1. API: primary, on its own clock, and rested after a quota hit.
    if due and mfx._load_credentials() and now_m >= _api_cooldown_until:
        _api_last_attempt = now_m
        try:
            rows = mfx.fetch_sentiment_api()
            used = "api"
        except mfx.RateLimited:
            _api_cooldown_until = now_m + API_COOLDOWN_S     # quota hit: rest the API
        except Exception:
            pass                                             # transient: try again next window

    # Nothing fetched and what we hold is still fresh: that is a healthy idle
    # cycle, not a failure. Don't touch the HTML page just to prove it is blocked.
    if rows is None and not force and _held_age() < max_age_for(now_w):
        return {"ok": True, "symbols": 0, "via": "cached", "skipped": True,
                "api_cooldown_s": max(0, round(_api_cooldown_until - now_m))}

    if rows is None:
        # Nothing to save. Say why, rather than raise: the rows we hold are the
        # best that exist, and a quota rest is a wait, not a fault.
        resting = max(0, round(_api_cooldown_until - now_m))
        return {"ok": False, "symbols": 0, "via": None,
                "reason": ("resting off the daily quota for another "
                           f"{resting // 60} min" if resting else
                           "the API did not answer this window"),
                "api_cooldown_s": resting}

    for r in rows:
        r["_ts"] = now_w
    _last_source = used
    saved = save(rows)
    return {"ok": True, "symbols": saved, "via": used,
            "api_cooldown_s": max(0, round(_api_cooldown_until - now_m))}


def _held_age() -> float:
    """Seconds since the newest saved row. Large when the table is empty, so an
    empty table always counts as stale."""
    try:
        with db.connect() as conn:
            row = conn.execute("SELECT max(fetched_at) AS t FROM sentiment").fetchone()
        if not row or not row["t"]:
            return 1e9
        return (datetime.now(timezone.utc) - row["t"]).total_seconds()
    except Exception:
        return 1e9


# ── shaping ─────────────────────────────────────────────────────────────────────
def _bias(long_pct):
    if long_pct is None:
        return None
    return "long" if long_pct >= 60 else "short" if long_pct <= 40 else "mixed"


def _shape(r, now):
    age = (now - r["fetched_at"]).total_seconds()
    out = {
        "symbol": r["symbol"],
        "category": r["category"],
        "long_percent": r["long_percent"],
        "short_percent": r["short_percent"],
        "bias": _bias(r["long_percent"]),
        "current_price": r["current_price"],
        "avg_long_price": r["avg_long_price"],
        "avg_short_price": r["avg_short_price"],
        "fetched_at": r["fetched_at"].isoformat(),
        "age_seconds": round(age, 1),
        "source": r["source"],
    }
    # source-dependent extras: omitted when that source didn't provide them
    for k in ("long_volume", "short_volume", "long_positions", "short_positions",
              "total_positions", "popularity_percent",
              "long_distance_pips", "short_distance_pips"):
        if r[k] is not None:
            out[k] = r[k]
    return out


class Stale(Exception):
    """The saved sentiment is older than the freshness limit."""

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


def query(symbol=None, symbols=None, category=None, bias=None, min_positions=0,
          max_age_seconds: int = None) -> dict:
    """Saved sentiment, filtered. Raises Stale when the newest row is past the
    freshness limit, which means the fetcher has stopped working.

    `min_positions` filters out thinly-traded symbols: Myfxbook's index rows are
    often built on a handful of open positions, so "100% long" there can mean one
    trade. FX and metals carry thousands."""
    wanted = []
    for raw in ([symbol] if symbol else []) + list(symbols or []):
        for part in str(raw).split(","):
            if part.strip() and not _off(part):
                wanted.append(resolve_symbol(part))

    q, args = "SELECT * FROM sentiment", []
    where = []
    if wanted:
        where.append("symbol = ANY(%s)")
        args.append(wanted)
    if category:
        cats = [c.strip().lower() for c in str(category).split(",") if c.strip()]
        bad = [c for c in cats if c not in CATEGORIES]
        if bad:
            return {"error": f"unknown category {bad[0]}, use {', '.join(CATEGORIES)}"}
        where.append("category = ANY(%s)")
        args.append(cats)
    if min_positions:
        # NULL total_positions = the source (HTML scrape) doesn't report counts,
        # that's "unknown", not "thin", so keep it. Only rows with a KNOWN low count
        # (API-sourced, e.g. a thin index) are filtered out.
        where.append("(total_positions >= %s OR total_positions IS NULL)")
        args.append(int(min_positions))
    if where:
        q += " WHERE " + " AND ".join(where)
    q += " ORDER BY long_percent DESC NULLS LAST"

    with db.connect() as conn:
        rows = conn.execute(q, args).fetchall()
        newest = conn.execute("SELECT max(fetched_at) AS t FROM sentiment").fetchone()

    if not newest or not newest["t"]:
        raise Stale("no sentiment has been saved yet, the fetcher has never succeeded")
    now = datetime.now(timezone.utc)
    age = (now - newest["t"]).total_seconds()
    # The limit that APPLIES now: our own interval while the market is open, the
    # weekend when it is shut, or a caller's explicit override.
    if max_age_seconds is None:
        max_age_seconds = max_age_for()
    if max_age_seconds and age > max_age_seconds:
        raise Stale(
            f"sentiment is stale: last saved {age:.0f}s ago (limit {max_age_seconds}s) "
            "fetching is not working",
            age_seconds=round(age, 1), fetched_at=newest["t"].isoformat())

    out = [_shape(r, now) for r in rows]
    if bias:
        want = str(bias).lower()
        out = [d for d in out if d["bias"] == want]
    missing = [s for s in wanted if s not in {d["symbol"] for d in out}]
    if wanted and not out:
        return {"error": f"no sentiment for {', '.join(missing)}, "
                         f"not tracked or not reported by Myfxbook",
                "tracked_symbols": [t["symbol"] for t in tracked()]}
    res = {
        "source": "myfxbook",
        "fetched_at": newest["t"].isoformat(),
        "age_seconds": round(age, 1),
        "count": len(out),
        "sentiment": out,
    }
    if missing:
        res["missing"] = missing     # asked for, but not tracked/reported
    return res


def one(symbol: str, max_age_seconds: int = None) -> dict:
    """Sentiment for a single symbol, flat (no wrapper list)."""
    res = query(symbol=symbol, max_age_seconds=max_age_seconds)
    if res.get("error"):
        return res
    return res["sentiment"][0]


def tracked() -> list:
    """The symbols currently held, with their category."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT symbol, category FROM sentiment ORDER BY category, symbol").fetchall()
    return [{"symbol": r["symbol"], "category": r["category"]} for r in rows]


def status() -> dict:
    """Fetcher health: is data still arriving, over how many symbols."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT max(fetched_at) AS t, count(*) AS n FROM sentiment").fetchone()
    age = (datetime.now(timezone.utc) - row["t"]).total_seconds() if row["t"] else None
    return {
        "running": _started,
        "healthy": bool(age is not None and age <= max_age_for()),
        "last_fetch_at": row["t"].isoformat() if row["t"] else None,
        "age_seconds": round(age, 1) if age is not None else None,
        "max_age_seconds": max_age_for(),
        "market": market_state(),
        "api_interval_seconds": API_INTERVAL_S,
        "api_calls_per_day": round(23 * 3600 / API_INTERVAL_S),
        "api_daily_budget": DAILY_BUDGET,
        "poll_interval_seconds": [API_INTERVAL_S, API_INTERVAL_S],
        "symbols_saved": row["n"],
        "symbols_allowed": len(CATEGORY),
        "source": _last_source,
        "api_cooldown_s": max(0, round(_api_cooldown_until - _time.monotonic())),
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
    global _last_error, _last_error_at
    rate_strikes = 0                     # consecutive Cloudflare rate-limit hits
    while not _stop.is_set():
        started = _time.monotonic()
        try:
            fetch_once()
            _last_error, _last_error_at = None, None
            rate_strikes = 0
            # jittered 30–60s between saves, minus however long the fetch took.
            # Sleep to the next window while the market is open; while it is shut
            # there is nothing to come back for, so check back a quarter hour only
            # to notice the open.
            wait = (API_INTERVAL_S if market_open() else 900) - (_time.monotonic() - started)
        except Exception as e:
            msg = str(e)
            _last_error, _last_error_at = msg, datetime.now(timezone.utc)
            # A failed call still SPENDS a request, so a fast retry loop is the
            # one thing that could put us back over the limit. Wait the normal
            # window whatever went wrong; only a genuine rate-limit waits longer.
            rate_strikes = rate_strikes + 1 if ("429" in msg or "limit" in msg.lower()) else 0
            wait = API_COOLDOWN_S if rate_strikes else API_INTERVAL_S
        _stop.wait(max(wait, 3))
