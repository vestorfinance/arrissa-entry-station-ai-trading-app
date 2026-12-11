"""
High Margin Requirement periods, from the events stream's `hmr` subscription, as times.

During an HMR period Exness caps the leverage on the instruments it names, so the
same position needs more margin. A period arrives as:

    {"period_id": "17", "event_type": "regular" | "periodic",
     "instruments": ["XAUUSD", ...], "leverage": "200",
     "start_time": "2026-12-11 13:25:00",   # regular: an absolute UTC time
     "end_time":   "2026-12-11 13:45:00"}

or, for a period that repeats every week:

     "start_time": "Fri, 20:55:00", "end_time": "Sun, 21:05:00"

`window()` turns either into a concrete (start, end) in epoch seconds: the
current occurrence of a weekly period while it is running, else its next one.
Times are UTC, as the rest of the API's are.
"""
from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone

_DAYS = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
_WEEKLY = re.compile(r"^\s*([A-Za-z]{3})[A-Za-z]*,?\s+(\d{1,2}):(\d{2})(?::(\d{2}))?\s*$")


def leverage_of(period: dict) -> int | None:
    s = str(period.get("leverage") or "").strip()
    if ":" in s:
        s = s.split(":", 1)[1]
    m = re.match(r"^\d+", s)
    return int(m.group(0)) if m else None


def _absolute(s: str):
    s = str(s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _weekly(s: str):
    m = _WEEKLY.match(str(s or ""))
    if not m or m.group(1).lower() not in _DAYS:
        return None
    return (_DAYS[m.group(1).lower()], int(m.group(2)), int(m.group(3)), int(m.group(4) or 0))


def window(period: dict, now: datetime | None = None):
    """(start_epoch, end_epoch) for this period, or None if its times are unreadable."""
    now = now or datetime.now(timezone.utc)
    if period.get("event_type") != "periodic":
        a, b = _absolute(period.get("start_time")), _absolute(period.get("end_time"))
        if a is None or b is None:
            return None
        return a.timestamp(), b.timestamp()
    a, b = _weekly(period.get("start_time")), _weekly(period.get("end_time"))
    if a is None or b is None:
        return None
    monday = (now - timedelta(days=now.weekday())).replace(hour=0, minute=0, second=0,
                                                          microsecond=0)

    def at(week_start, spec):
        d, h, m, s = spec
        return week_start + timedelta(days=d, hours=h, minutes=m, seconds=s)

    for wk in (-1, 0, 1):
        base = monday + timedelta(weeks=wk)
        start = at(base, a)
        end = at(base, b)
        if end <= start:                      # runs over the weekend into next week
            end += timedelta(weeks=1)
        if end > now:
            return start.timestamp(), end.timestamp()
    return None


def active(periods, instrument: str | None = None, now: datetime | None = None) -> list:
    """The periods running now (for `instrument`, when given)."""
    now = now or datetime.now(timezone.utc)
    t = now.timestamp()
    out = []
    for p in periods or []:
        if instrument and instrument not in (p.get("instruments") or []):
            continue
        w = window(p, now)
        if w and w[0] <= t < w[1]:
            out.append(p)
    return out


def cap(periods, instrument: str, now: datetime | None = None) -> int | None:
    """The lowest leverage cap in force on `instrument` now, or None."""
    caps = [leverage_of(p) for p in active(periods, instrument, now)]
    caps = [c for c in caps if c]
    return min(caps) if caps else None
