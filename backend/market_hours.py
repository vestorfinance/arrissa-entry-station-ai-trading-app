"""
When a market is open, one definition, shared.

The FX week turns on New York's 17:00: 21:00 UTC on summer time, 22:00 UTC on
winter time. The hour is DERIVED from the New York clock rather than written
down, so the March and November switches happen on their own and nothing here
needs editing twice a year.

    · every weekday: a short pause at rollover (ROLLOVER_BREAK_MIN minutes);
    · the week opens Sunday a few minutes after rollover and closes Friday at it.

It used to open the week an hour AFTER rollover and shut the first hour of every day, so for that
hour a goal saw only crypto while the broker was quoting forex (found Sunday 8 Nov 2026, 22:09 UTC).

Crypto keeps its own hours, it does not stop, which is the whole reason this
module exists rather than a single boolean: on a Saturday the honest answer for
EURUSD and for BTCUSD are different answers.
"""
from datetime import datetime, timezone

ROLLOVER_BREAK_MIN = 5  # the pause at New York's 17:00 before quotes resume
CLOSED_HOURS = 1        # kept for anything that still reads it; the break is ROLLOVER_BREAK_MIN

# Instruments that trade through the weekend. Matched on the resolved symbol, so
# BTCUSD, ETHUSD and anything else crypto the broker names.
_ALWAYS_OPEN_PREFIXES = ("BTC", "ETH", "XRP", "SOL", "ADA", "DOGE", "LTC", "BNB",
                         "DOT", "AVAX", "LINK", "MATIC", "TRX", "SHIB")
_ALWAYS_OPEN_CATEGORIES = {"crypto"}


def rollover_hour_utc(now=None) -> int:
    """The UTC hour the trading day turns over: 21 on New York summer time, 22 on
    winter. Read from the New York clock itself, so DST needs no maintenance."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    try:
        from zoneinfo import ZoneInfo
        offset = now.astimezone(ZoneInfo("America/New_York")).utcoffset()
        return 21 if offset and offset.total_seconds() == -4 * 3600 else 22
    except Exception:
        return 21 if 3 <= now.month <= 10 else 22      # crude, right most of the year


def fx_open(now=None) -> bool:
    """Is the ordinary (non-crypto) market trading right now?"""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    h, wd = now.hour, now.weekday()                    # Monday = 0 … Sunday = 6
    close_h = rollover_hour_utc(now)
    mins, close_m = h * 60 + now.minute, close_h * 60
    reopen_m = close_m + ROLLOVER_BREAK_MIN

    if wd == 5:                                        # Saturday: shut all day
        return False
    if wd == 4 and h >= close_h:                       # Friday: shut from the close
        return False
    if wd == 6:                                        # Sunday: shut until the open
        return mins >= reopen_m
    return not (close_m <= mins < reopen_m)            # the short daily rollover pause


def always_open(symbol: str = None, category: str = None) -> bool:
    """Does this instrument trade through the weekend?"""
    if category and category.lower() in _ALWAYS_OPEN_CATEGORIES:
        return True
    s = (symbol or "").upper()
    return any(s.startswith(p) for p in _ALWAYS_OPEN_PREFIXES)


def is_open(symbol: str = None, category: str = None, now=None) -> bool:
    """Is THIS instrument tradable right now? Crypto: always. Everything else
    follows the FX week."""
    return True if always_open(symbol, category) else fx_open(now)


def state(now=None) -> dict:
    """The calendar in words, for a caller that has to explain itself."""
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    close_h = rollover_hour_utc(now)
    live = fx_open(now)
    if live:
        why = "the FX week is open"
    elif now.weekday() in (4, 5, 6):
        why = ("the weekend: FX, metals, indices and energy are shut from Friday's close "
               "until Sunday's open; only crypto trades")
    else:
        why = "the daily rollover hour, everything but crypto is shut for the hour"
    return {
        "fx_open": live,
        "crypto_open": True,
        "note": why,
        "rollover_utc": f"{close_h:02d}:00–{(close_h + CLOSED_HOURS) % 24:02d}:00",
        "season": "summer (New York DST)" if close_h == 21 else "winter",
    }


def split(universe: dict, now=None) -> tuple:
    """{symbol: category} → (tradable, closed). The only thing callers need."""
    tradable, closed = {}, {}
    for sym, cat in (universe or {}).items():
        (tradable if is_open(sym, cat, now) else closed)[sym] = cat
    return tradable, closed


def next_open(now=None):
    """When the ordinary market next trades, or `now` if it already does.

    Exists so a goal that looks during the daily rollover hour can sleep until the
    market is back. It used to sleep twelve hours instead."""
    from datetime import timedelta
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    t = now.replace(second=0, microsecond=0)
    for _ in range(4 * 24 * 4):                     # four days of 15-minute steps
        if fx_open(t):
            return t
        t += timedelta(minutes=15)
    return t


def minutes_to_week_close(now=None):
    """Minutes until Friday's close, for a goal that must not hold the weekend."""
    from datetime import timedelta
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    close_h = rollover_hour_utc(now)
    days = (4 - now.weekday()) % 7
    close = (now + timedelta(days=days)).replace(hour=close_h, minute=0, second=0, microsecond=0)
    if close <= now:
        close += timedelta(days=7)
    return (close - now).total_seconds() / 60


# Trading sessions in their OWN local time, so daylight saving needs no upkeep.
_SESSIONS = (("Tokyo", "Asia/Tokyo", 9, 18),
             ("London", "Europe/London", 8, 17),
             ("New York", "America/New_York", 8, 17))


def sessions(now=None) -> dict:
    """Which sessions are trading, and which opens next.

    {active: [name], next: {name, in_minutes, at}, closing: {name, in_minutes}}"""
    from datetime import timedelta
    from zoneinfo import ZoneInfo
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    active, upcoming, closing = [], [], []
    for name, tz, start, end in _SESSIONS:
        local = now.astimezone(ZoneInfo(tz))
        opens = local.replace(hour=start, minute=0, second=0, microsecond=0)
        closes = local.replace(hour=end, minute=0, second=0, microsecond=0)
        if opens <= local < closes and fx_open(now):
            active.append(name)
            closing.append((closes - local).total_seconds() / 60)
        for add in range(0, 5):
            cand = opens + timedelta(days=add)
            if cand > local and fx_open(cand.astimezone(timezone.utc)):
                upcoming.append(((cand - local).total_seconds() / 60, name,
                                 cand.astimezone(timezone.utc)))
                break
    upcoming.sort(key=lambda u: u[0])
    nxt = upcoming[0] if upcoming else None
    return {"active": active,
            "next": ({"name": nxt[1], "in_minutes": round(nxt[0]), "at": nxt[2].isoformat()}
                     if nxt else None),
            "closes_in_minutes": round(min(closing)) if closing else None}
