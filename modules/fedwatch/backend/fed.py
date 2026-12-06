"""
CME FedWatch integration: a background fetcher polls the FedWatch Tool every
60–120 seconds (jittered) and saves each snapshot into Postgres; query helpers
expose the freshest snapshot or the state as at any past moment.

Freshness is judged on `fetched_at` (when WE polled), not on CME's own "Data as
of" stamp: that stamp only moves when CME recomputes, so a stale `fetched_at`
is the only reliable signal that the fetcher has stopped working.

Reuses the scraper in fed-watch-data-fetcher/fedwatch.py for fetch + parse.
"""
import random
import re
import sys
import threading
import time as _time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# The scraper travels INSIDE this module, a module must carry its own
# dependencies or a ZIP install arrives half-built.
_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE / "fetcher"))

import fedwatch as fw               # the fetcher module (get_fedwatch, parse_fedwatch)
from psycopg.types.json import Json

import db

POLL_MIN_S, POLL_MAX_S = 60, 120     # jittered so polls don't look machine-timed
MAX_AGE_S = 300                      # 5 min without a fresh save = fetcher is broken
CT = ZoneInfo("America/Chicago")     # CME stamps its data in Central Time

_last_error = None                   # last fetch failure, surfaced by status()
_last_error_at = None


# ── persistence ─────────────────────────────────────────────────────────────────
def _parse_as_of(s):
    """CME prints "23 Jul 2026 04:02:38" in Central Time."""
    try:
        return datetime.strptime(s.strip(), "%d %b %Y %H:%M:%S").replace(tzinfo=CT)
    except Exception:
        return None


def save_snapshot(data: dict) -> dict:
    """Insert one FedWatch snapshot. Returns the stored row's id and fetched_at."""
    summary = data.get("summary") or {}
    with db.connect() as conn:
        row = conn.execute(
            """INSERT INTO fedwatch_snapshots
                   (as_of, as_of_ts, current_rate, next_meeting, ease, no_change, hike, data)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id, fetched_at""",
            (data.get("as_of"), _parse_as_of(data.get("as_of") or ""),
             data.get("current_target_rate_bps"), data.get("next_meeting"),
             summary.get("ease"), summary.get("no_change"), summary.get("hike"),
             Json(data)),
        ).fetchone()
        conn.commit()
    return {"id": row["id"], "fetched_at": row["fetched_at"]}


def fetch_once() -> dict:
    """Fetch FedWatch and store it. Raises on failure (the caller decides)."""
    data = fw.get_fedwatch()
    saved = save_snapshot(data)
    return {"ok": True, "id": saved["id"], "fetched_at": saved["fetched_at"].isoformat()}


# ── shaping ─────────────────────────────────────────────────────────────────────
def _shape(row, now=None):
    now = now or datetime.now(timezone.utc)
    data = row["data"] or {}
    age = (now - row["fetched_at"]).total_seconds()
    return {
        "source": "cme_fedwatch",
        "snapshot_id": row["id"],
        "fetched_at": row["fetched_at"].isoformat(),
        "age_seconds": round(age, 1),
        "as_of": row["as_of"],                       # CME's own stamp (Central Time)
        "as_of_utc": row["as_of_ts"].astimezone(timezone.utc).isoformat() if row["as_of_ts"] else None,
        "current_target_rate_bps": row["current_rate"],
        "next_meeting": row["next_meeting"],
        "summary": {"ease": row["ease"], "no_change": row["no_change"], "hike": row["hike"]},
        "meetings": data.get("meetings", []),
        "probability_columns": data.get("probability_columns", []),
        "distribution": data.get("distribution", []),
    }


def _ago(seconds):
    return f"{seconds:.0f}s" if seconds < 90 else f"{seconds / 60:.1f} min"


class Stale(Exception):
    """The newest saved snapshot is older than the caller's freshness limit."""

    def __init__(self, message, age_seconds=None, fetched_at=None):
        super().__init__(message)
        self.age_seconds = age_seconds
        self.fetched_at = fetched_at


# ── queries ─────────────────────────────────────────────────────────────────────
def latest(max_age_seconds: int = MAX_AGE_S) -> dict:
    """The freshest snapshot. Raises Stale if nothing was saved recently enough,
    which means the fetcher is not running or the FedWatch fetch keeps failing."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM fedwatch_snapshots ORDER BY fetched_at DESC LIMIT 1").fetchone()
    if not row:
        raise Stale("no FedWatch data has been saved yet, the fetcher has never succeeded")
    out = _shape(row)
    if max_age_seconds and out["age_seconds"] > max_age_seconds:
        raise Stale(
            f"FedWatch data is stale: newest snapshot is {_ago(out['age_seconds'])} old "
            f"(limit {_ago(max_age_seconds)}), fetching is not working",
            age_seconds=out["age_seconds"], fetched_at=out["fetched_at"])
    out["stale"] = False
    return out


def at(when: datetime, window_minutes: int = 0) -> dict:
    """The state of FedWatch as at `when`: the newest snapshot saved at or before
    that moment. `window_minutes` (optional) rejects a match older than that."""
    if when.tzinfo is None:
        when = when.replace(tzinfo=timezone.utc)
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM fedwatch_snapshots WHERE fetched_at <= %s "
            "ORDER BY fetched_at DESC LIMIT 1", (when,)).fetchone()
        if not row:
            first = conn.execute(
                "SELECT fetched_at FROM fedwatch_snapshots ORDER BY fetched_at LIMIT 1").fetchone()
    if not row:
        earliest = first["fetched_at"].isoformat() if first else None
        return {"error": f"no FedWatch snapshot at or before {when.isoformat()}",
                "earliest_snapshot": earliest}
    out = _shape(row, now=when)
    out["requested_at"] = when.isoformat()
    out["age_seconds"] = round((when - row["fetched_at"]).total_seconds(), 1)
    if window_minutes and out["age_seconds"] > window_minutes * 60:
        return {"error": f"nearest snapshot at or before {when.isoformat()} is "
                         f"{_ago(out['age_seconds'])} older than requested "
                         f"(window {window_minutes} min)",
                "nearest_fetched_at": out["fetched_at"]}
    return out


def parse_when(at_str=None, date=None, time=None):
    """Parse a requested moment from `at` (ISO), or from separate `date`/`time`
    parts. Naive values are read as UTC. Returns None when nothing was given,
    raises ValueError when what was given can't be understood."""
    raw = (at_str or "").strip()
    if not raw:
        raw = f"{(date or '').strip()} {(time or '').strip()}".strip()
    if not raw:
        return None
    text = raw.replace("Z", "+00:00").replace("/", "-")
    if re.fullmatch(r"\d{4}-\d{1,2}-\d{1,2}", text):
        # a bare date means "as at the end of that day", the state it closed on
        day = datetime.strptime(text, "%Y-%m-%d")
        return day.replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d %H"):
        try:
            dt = datetime.fromisoformat(text) if fmt is None else datetime.strptime(text, fmt)
        except ValueError:
            continue
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    raise ValueError(f"can't read '{raw}' as a date/time: use e.g. 2026-07-23T14:30:00Z")


DEFAULT_HISTORY_LIMIT = 200      # a bare call: the most recent handful
MAX_HISTORY_ROWS      = 50000    # a hard ceiling, so one request cannot ask for everything


def history(minutes=0, hours=0, days=0, limit=DEFAULT_HISTORY_LIMIT, range=None) -> dict:
    """Snapshots over a window, newest first, for tracking how the probabilities
    moved. Only the headline numbers, not the full distribution.

    `range` accepts last-N-unit, the same as every other data API. It used to be
    absent here while the guide advertised it, so range=last-200-hours was
    accepted, ignored, and answered from the silent 60-minute default, 41 rows
    out of the 8,000 that existed. A parameter that is documented and dropped is
    worse than one that is missing, because the answer looks legitimate."""
    import pretend_time
    import time_range
    span = time_range.parse(range)
    asked_window = bool(span) or bool(minutes or hours or days)
    if span:
        total = int(span.total_seconds() // 60)
    else:
        total = (minutes or 0) + (hours or 0) * 60 + (days or 0) * 1440 or 60
    since = pretend_time.now() - timedelta(minutes=total)

    # A cap that silently keeps the NEWEST rows turns any window into "the last
    # few hours". This fetcher writes a snapshot every ninety seconds, so 200
    # rows is barely five of them: range=last-2000-hours answered with a single
    # day, and looked complete doing it. So when a window is asked for, the
    # default covers the window instead of truncating it, an explicit `limit`
    # is still obeyed, because someone who names a number means it.
    capped_by_default = (limit is None or limit <= 0)
    if asked_window and (capped_by_default or limit == DEFAULT_HISTORY_LIMIT):
        limit = MAX_HISTORY_ROWS
    elif capped_by_default:
        limit = DEFAULT_HISTORY_LIMIT
    limit = min(int(limit), MAX_HISTORY_ROWS)

    # Under replay the window has a FAR end too. Without it the query happily
    # returns rows up to the present and the response filter deletes them
    # afterwards: which wastes the read and, worse, breaks entirely for any row
    # the filter cannot time-stamp.
    until = pretend_time.get()
    with db.connect() as conn:
        if until:
            available = conn.execute(
                "SELECT count(*) n FROM fedwatch_snapshots "
                "WHERE fetched_at >= %s AND fetched_at <= %s", (since, until)).fetchone()["n"]
            rows = conn.execute(
                """SELECT id, fetched_at, as_of, current_rate, next_meeting, ease, no_change, hike
                   FROM fedwatch_snapshots WHERE fetched_at >= %s AND fetched_at <= %s
                   ORDER BY fetched_at DESC LIMIT %s""", (since, until, limit)).fetchall()
        else:
            available = conn.execute(
                "SELECT count(*) n FROM fedwatch_snapshots WHERE fetched_at >= %s",
                (since,)).fetchone()["n"]
            rows = conn.execute(
                """SELECT id, fetched_at, as_of, current_rate, next_meeting, ease, no_change, hike
                   FROM fedwatch_snapshots WHERE fetched_at >= %s
                   ORDER BY fetched_at DESC LIMIT %s""", (since, limit)).fetchall()

    truncated = available > len(rows)
    return {
        "since": since.isoformat(),
        "count": len(rows),
        # Say so when there is more. A truncated answer that does not announce
        # itself is indistinguishable from a complete one, which is how a window
        # that returned a single day read as "there is only one day of data".
        "available": available,
        "limit": limit,
        "truncated": truncated,
        "snapshots": [{
            "snapshot_id": r["id"],
            "fetched_at": r["fetched_at"].isoformat(),
            "as_of": r["as_of"],
            "current_target_rate_bps": r["current_rate"],
            "next_meeting": r["next_meeting"],
            "summary": {"ease": r["ease"], "no_change": r["no_change"], "hike": r["hike"]},
        } for r in rows],
    }


def status() -> dict:
    """Fetcher health: is data arriving, how much of it, and the last failure."""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT id, fetched_at FROM fedwatch_snapshots ORDER BY fetched_at DESC LIMIT 1"
        ).fetchone()
        counts = conn.execute(
            "SELECT count(*) AS total, "
            "count(*) FILTER (WHERE fetched_at >= now() - interval '1 hour') AS last_hour "
            "FROM fedwatch_snapshots").fetchone()
    age = (datetime.now(timezone.utc) - row["fetched_at"]).total_seconds() if row else None
    return {
        "running": _started,
        "healthy": bool(age is not None and age <= MAX_AGE_S),
        "last_fetch_at": row["fetched_at"].isoformat() if row else None,
        "age_seconds": round(age, 1) if age is not None else None,
        "max_age_seconds": MAX_AGE_S,
        "poll_interval_seconds": [POLL_MIN_S, POLL_MAX_S],
        "snapshots_total": counts["total"],
        "snapshots_last_hour": counts["last_hour"],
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
    while not _stop.is_set():
        started = _time.monotonic()
        try:
            fetch_once()
            _last_error, _last_error_at = None, None
            # jittered 60–120s between saves. The fetch itself is subtracted so a
            # slow QuikStrike round-trip can't stretch the gap past the window.
            wait = random.uniform(POLL_MIN_S, POLL_MAX_S) - (_time.monotonic() - started)
        except Exception as e:
            _last_error, _last_error_at = str(e), datetime.now(timezone.utc)
            # retry sooner after a failure, so a couple of bad fetches still leave
            # room to recover before the 5-minute staleness limit trips.
            wait = random.uniform(20, 40)
        _stop.wait(max(wait, 5))
