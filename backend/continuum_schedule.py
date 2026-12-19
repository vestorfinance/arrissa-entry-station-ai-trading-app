"""When the Continuum works: all the time, at set times every week, or one stretch from and to.

The owner's call, held in code like the other limits: outside its working time it makes no decision
and starts no goal. Times are the owner's own wall-clock times, in their own time zone, so "08:00"
stays eight in the morning for them through daylight saving.

Weekly times are any number of rows, each a set of days and a from and to. A row whose "to" is not
after its "from" runs past midnight (22:00 to 02:00), and rows that touch or overlap are one shift.
"""
from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
MODES = ("always", "weekly", "stretch")
AT_END = ("finish", "stop", "close")
MAX_WINDOWS = 21
KEYS = ("schedule_mode", "schedule_tz", "schedule_windows", "schedule_from", "schedule_to", "schedule_end",
        "no_weekends")
DEFAULTS = {"schedule_mode": "always", "schedule_tz": "UTC", "schedule_windows": [],
            "schedule_from": "", "schedule_to": "", "schedule_end": "finish", "no_weekends": False}
AT_END_WORDS = {
    "finish": "its running goals carry on to their own end, under their own limits",
    "stop": "its running goals are stopped; their positions stay open with their stops",
    "close": "its running goals are stopped and their positions closed",
}
_HM = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def zone(name):
    """The owner's zone, or UTC when it cannot be read."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(str(name or "UTC"))
    except Exception:
        return timezone.utc


def _hm(text):
    m = _HM.match(str(text or "").strip())
    return (int(m.group(1)), int(m.group(2))) if m else None


def _local(text, tz):
    """'2026-12-18T08:00' as that wall-clock time in the owner's zone, or None."""
    try:
        dt = datetime.fromisoformat(str(text or "").strip())
    except ValueError:
        return None
    return dt.replace(tzinfo=tz) if dt.tzinfo is None else dt.astimezone(tz)


# ── reading what the owner set ─────────────────────────────────────────────────
def clean(body: dict, current: dict, now=None) -> dict:
    """The schedule keys of a settings change, checked. Raises ValueError in words for the owner."""
    out = {k: current.get(k, DEFAULTS[k]) for k in KEYS}
    if "schedule_mode" in body:
        if body["schedule_mode"] not in MODES:
            raise ValueError("Choose when it works: all the time, at set times each week, or one stretch.")
        out["schedule_mode"] = body["schedule_mode"]
    if "schedule_end" in body:
        if body["schedule_end"] not in AT_END:
            raise ValueError("Choose what happens to its goals when its working time ends.")
        out["schedule_end"] = body["schedule_end"]
    if "schedule_tz" in body:
        name = str(body["schedule_tz"] or "UTC").strip()[:64]
        if zone(name) is timezone.utc and name.upper() != "UTC":
            raise ValueError(f"{name} is not a time zone this server knows.")
        out["schedule_tz"] = name
    if "schedule_windows" in body:
        rows = body["schedule_windows"] or []
        if not isinstance(rows, list):
            raise ValueError("The times it works need to be a list.")
        if len(rows) > MAX_WINDOWS:
            raise ValueError(f"Up to {MAX_WINDOWS} times a week.")
        clean_rows = []
        for i, r in enumerate(rows, 1):
            r = r if isinstance(r, dict) else {}
            days = [d for d in DAYS if d in {str(x).strip().lower()[:3] for x in (r.get("days") or [])}]
            if not days:
                raise ValueError(f"Time {i}: pick at least one day.")
            if not _hm(r.get("from")) or not _hm(r.get("to")):
                raise ValueError(f"Time {i}: write the times as hours and minutes, like 08:00.")
            f, t = _hm(r["from"]), _hm(r["to"])
            clean_rows.append({"days": days, "from": f"{f[0]:02d}:{f[1]:02d}", "to": f"{t[0]:02d}:{t[1]:02d}"})
        out["schedule_windows"] = clean_rows
    if "no_weekends" in body:
        out["no_weekends"] = bool(body["no_weekends"])
    for k in ("schedule_from", "schedule_to"):
        if k in body:
            out[k] = str(body[k] or "").strip()[:16]
    if out["schedule_mode"] == "weekly" and not out["schedule_windows"]:
        raise ValueError("Add at least one time it works, or choose all the time.")
    if out["schedule_mode"] == "stretch":
        tz = zone(out["schedule_tz"])
        a, b = _local(out["schedule_from"], tz), _local(out["schedule_to"], tz)
        if not a or not b:
            raise ValueError("Set when its stretch starts and when it ends.")
        if b <= a:
            raise ValueError("Its stretch has to end after it starts.")
        if b <= (now or datetime.now(timezone.utc)):
            raise ValueError("That stretch has already ended. Set one that ends in the future.")
    return out


# ── where now sits ─────────────────────────────────────────────────────────────
def _spans(s, now) -> list:
    """(start, end) of every shift near now, merged where they touch or overlap."""
    tz = zone(s.get("schedule_tz"))
    mode = s.get("schedule_mode")
    spans = []
    if mode == "stretch":
        a, b = _local(s.get("schedule_from"), tz), _local(s.get("schedule_to"), tz)
        if a and b and b > a:
            spans.append((a, b))
    elif mode == "weekly":
        today = now.astimezone(tz).date()
        for w in s.get("schedule_windows") or []:
            f, t = _hm(w.get("from")), _hm(w.get("to"))
            if not f or not t:
                continue
            length = ((t[0] * 60 + t[1]) - (f[0] * 60 + f[1])) % 1440 or 1440
            for k in range(-1, 9):
                d: date = today + timedelta(days=k)
                if DAYS[d.weekday()] in (w.get("days") or []):
                    start = datetime(d.year, d.month, d.day, f[0], f[1], tzinfo=tz)
                    spans.append((start, start + timedelta(minutes=length)))
    spans.sort()
    merged = []
    for a, b in spans:
        if merged and a <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], b))
        else:
            merged.append((a, b))
    return merged


# ── the weekend, when the owner blocks it ──────────────────────────────────────
def weekend(now) -> tuple:
    """(start, end) of the market weekend now falls in, or of the next one: Friday's close to
    Sunday's reopening, by the app's own market hours (the daily rollover pause is not a weekend)."""
    import market_hours as mh
    now = now.astimezone(timezone.utc)
    close_h = mh.rollover_hour_utc(now)
    friday = (now - timedelta(days=(now.weekday() - 4) % 7)).replace(hour=close_h, minute=0, second=0,
                                                                     microsecond=0)
    start = friday
    end = friday + timedelta(days=2, minutes=mh.ROLLOVER_BREAK_MIN)
    if now >= end:
        start, end = start + timedelta(days=7), end + timedelta(days=7)
    return start, end


def _plain_state(s, now) -> dict:
    mode = s.get("schedule_mode") or "always"
    if mode not in ("weekly", "stretch"):
        return {"mode": "always", "inside": True, "ends_at": None, "next_at": None, "over": False}
    spans = _spans(s, now)
    for a, b in spans:
        if a <= now < b:
            return {"mode": mode, "inside": True, "ends_at": b, "next_at": None, "over": False}
    nxt = min((a for a, _b in spans if a > now), default=None)
    return {"mode": mode, "inside": False, "ends_at": None, "next_at": nxt,
            "over": mode == "stretch" and nxt is None}


def now_state(s, now=None) -> dict:
    """{mode, inside, ends_at, next_at, over, weekend}: is now its working time, until when, or
    from when. With weekends blocked, the market weekend is cut out of whatever times are set."""
    now = now or datetime.now(timezone.utc)
    st = _plain_state(s, now)
    st["weekend"] = False
    if not s.get("no_weekends"):
        return st
    w0, w1 = weekend(now)
    if w0 <= now < w1:
        after = _plain_state(s, w1)
        nxt = w1 if after["inside"] else after["next_at"]
        return {"mode": st["mode"] if st["mode"] != "always" else "weekdays", "inside": False,
                "ends_at": None, "next_at": nxt, "over": st["over"] or (after["over"] and not after["inside"]),
                "weekend": True}
    if st["inside"]:
        st["ends_at"] = min(st["ends_at"], w0) if st["ends_at"] else w0
        if st["mode"] == "always":
            st["mode"] = "weekdays"
    elif st["next_at"] and w0 <= st["next_at"] < w1:
        after = _plain_state(s, w1)
        st["next_at"] = w1 if after["inside"] else after["next_at"]
    return st


# ── in words ───────────────────────────────────────────────────────────────────
def at(dt, s) -> str:
    """A moment as the owner reads it: their zone, with the day."""
    return dt.astimezone(zone(s.get("schedule_tz"))).strftime("%a %d %b %H:%M") if dt else ""


def _days(days) -> str:
    if list(days) == list(DAYS):
        return "every day"
    if list(days) == list(DAYS[:5]):
        return "Mon to Fri"
    if list(days) == list(DAYS[5:]):
        return "Sat and Sun"
    return ", ".join(d.capitalize() for d in days)


def describe(s) -> str:
    """The working time as one line: 'Mon to Fri 08:00-11:00; Sat 10:00-14:00 (Africa/Johannesburg)'."""
    mode = s.get("schedule_mode") or "always"
    tz = s.get("schedule_tz") or "UTC"
    if mode == "weekly":
        rows = "; ".join(f"{_days(w['days'])} {w['from']}-{w['to']}" for w in s.get("schedule_windows") or [])
        return f"{rows} ({tz})" + _no_weekends(s)
    if mode == "stretch":
        z = zone(tz)
        a, b = _local(s.get("schedule_from"), z), _local(s.get("schedule_to"), z)
        return f"one stretch, {at(a, s)} to {at(b, s)} ({tz})" + _no_weekends(s)
    return "all the time" + _no_weekends(s)


def _no_weekends(s) -> str:
    return ", never on weekends (Friday's close to Sunday's reopening)" if s.get("no_weekends") else ""


def status_words(s, st=None) -> str:
    """'Working until Thu 18 Dec 11:00', 'Off duty until Mon 22 Dec 08:00', or the stretch being over."""
    st = st or now_state(s)
    if st["mode"] == "always":
        return ""
    if st["inside"]:
        return f"Working until {at(st['ends_at'], s)}"
    if st["over"]:
        return "Its stretch is over: set a new one to run again"
    if st.get("weekend"):
        return f"Off for the weekend until {at(st['next_at'], s)}"
    return f"Off duty until {at(st['next_at'], s)}"
