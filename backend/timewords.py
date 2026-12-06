"""
When should a scheduled action run: from the words a person or a model uses.

`schedule_action` used to take an exact ISO datetime or separate
hours/minutes/seconds numbers, and nothing else. The assistant is not told the
time, so it reached for the obvious thing, run_at "in 1 minute", and got
"run_at must be ISO datetime". This reads what anyone would write:

    now | in 1 minute | 30s | 90 sec | 2h30m | an hour | half an hour
    5 minutes from now | +15m | at 15:30 | 3pm | tomorrow 08:00 UTC
    2026-12-06T15:30:00Z | 2026-12-06 15:30

Clock times and ISO times without a zone are read in the server's local time,
which is what a zone-less ISO time always meant here; add UTC, Z or +02:00 to
be exact. A time more than a minute in the past is refused rather than run at
once: "close it" firing now because a date came out a day early is the worst
way this can fail.
"""
import re
from datetime import datetime, timedelta, timezone

_UNITS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
}
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
          "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10, "fifteen": 15,
          "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45, "sixty": 60}
_PAIR = re.compile(r"(\d+(?:\.\d+)?|" + "|".join(sorted(map(re.escape, _WORDS), key=len, reverse=True))
                   + r")\s*(" + "|".join(sorted(_UNITS, key=len, reverse=True)) + r")(?![a-z])")
_CLOCK = re.compile(r"^(?:(today|tomorrow)\s+)?(?:at\s+)?(\d{1,2})(?::(\d{2}))?(?::(\d{2}))?\s*(am|pm)?"
                    r"\s*(utc|gmt|z)?$")
_PAST_GRACE_S = 60

EXAMPLES = "'in 1 minute', '30s', '2h30m', 'at 15:30', 'tomorrow 08:00 UTC' or an ISO time"


def _now():
    return datetime.now().astimezone()


def _relative(t: str):
    """Seconds from now for 'in 1 minute', '2h30m', '5 minutes from now', '+15m',
    'half an hour'; None when the words are not a duration."""
    t = re.sub(r"^(in|after|\+)\s*", "", t)
    t = re.sub(r"\s*(from now|later|time|'s time)$", "", t).strip()
    if t in ("half an hour", "half hour", "30 mins"):
        return 1800.0
    if t in ("a quarter of an hour", "quarter of an hour", "quarter hour"):
        return 900.0
    pairs = _PAIR.findall(t)
    if not pairs:
        return None
    # Everything must be accounted for: "2h30m" and "1 hour 5 minutes" yes,
    # "2h then close" no, so a sentence is never half-read into a wrong time.
    leftover = _PAIR.sub("", t).replace("and", "").replace(",", "")
    if leftover.strip():
        return None
    total = 0.0
    for num, unit in pairs:
        n = float(_WORDS.get(num, num)) if num in _WORDS else float(num)
        total += n * _UNITS[unit]
    return total


def _clock(t: str, now: datetime):
    m = _CLOCK.match(t)
    if not m:
        return None
    day, hh, mm, ss, ampm, zone = m.groups()
    h, mi, se = int(hh), int(mm or 0), int(ss or 0)
    if ampm:
        if not 1 <= h <= 12:
            return None
        h = (h % 12) + (12 if ampm == "pm" else 0)
    elif mm is None:
        return None                       # a bare "15" is a number, not a time
    if h > 23 or mi > 59 or se > 59:
        return None
    base = now.astimezone(timezone.utc) if zone else now
    at = base.replace(hour=h, minute=mi, second=se, microsecond=0)
    if day == "tomorrow":
        at += timedelta(days=1)
    elif day is None and at <= base:
        at += timedelta(days=1)           # "at 08:00" after 08:00 means tomorrow's
    return at


def parse(text, now: datetime = None) -> datetime:
    """An aware datetime for `text`, or ValueError saying what it accepts."""
    now = now or _now()
    raw = str(text or "").strip()
    t = raw.lower().strip().rstrip(".")
    if not t:
        raise ValueError(f"Say when, e.g. {EXAMPLES}.")
    if t in ("now", "immediately", "right now", "asap", "straight away"):
        return now

    secs = _relative(t)
    if secs is not None:
        if secs <= 0:
            raise ValueError(f"'{raw}' is not in the future. Say when, e.g. {EXAMPLES}.")
        return now + timedelta(seconds=secs)

    at = _clock(t, now)
    if at is None:
        try:
            iso = raw.replace(" ", "T", 1) if re.match(r"^\d{4}-\d{2}-\d{2} \d", raw) else raw
            at = datetime.fromisoformat(re.sub(r"[Zz]$", "+00:00", iso))
        except ValueError:
            raise ValueError(f"Could not read the time '{raw}'. Say when, e.g. {EXAMPLES} "
                             f"(server time now: {now.isoformat(timespec='seconds')}).") from None
        if at.tzinfo is None:
            at = at.astimezone()          # zone-less: the server's local time, as before

    if at < now - timedelta(seconds=_PAST_GRACE_S):
        raise ValueError(f"'{raw}' has already passed (server time now: "
                         f"{now.isoformat(timespec='seconds')}). Say when, e.g. {EXAMPLES}.")
    return max(at, now)


def from_parts(when=None, run_at=None, hours=None, minutes=None, seconds=None,
               now: datetime = None) -> datetime:
    """Whichever way the time was given: words or ISO in `when`/`run_at`, or
    numbers (which may arrive as strings, "1", or fractions, 1.5)."""
    now = now or _now()
    text = when if str(when or "").strip() else run_at
    if str(text or "").strip():
        return parse(text, now)
    total = 0.0
    for v, k in ((hours, 3600), (minutes, 60), (seconds, 1)):
        if v in (None, ""):
            continue
        try:
            total += float(v) * k
        except (TypeError, ValueError):
            raise ValueError(f"'{v}' is not a number. Say when, e.g. {EXAMPLES}.") from None
    if total <= 0:
        raise ValueError(f"Say when to run it, e.g. {EXAMPLES}.")
    return now + timedelta(seconds=total)
