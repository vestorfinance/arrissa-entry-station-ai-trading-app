"""
Trading sessions: the clock, what is known about each instrument, and what its own bars prove.

Pure: no database, no broker, no network, so every rule here can be tested with made-up bars.
Times are aware UTC datetimes; bars are [{"t": epoch ms UTC, "o", "h", "l", "c"}], oldest first.

Sessions are kept in their OWN local time (Australia/Sydney, Asia/Tokyo, Europe/London,
America/New_York), so daylight saving needs no upkeep: London opens at 08:00 London time all
year, which is 08:00 UTC in winter and 07:00 UTC in summer, and the two hemispheres change on
different dates without anything here knowing.

Facts only. "Busier than usual" is a measured ratio put into words, never a call on what to do.
"""
import math
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
NY = ZoneInfo("America/New_York")

# name, time zone, opens, closes (local hour). "Tokyo" stands for the Asian session.
SESSIONS = (("Sydney", "Australia/Sydney", 7, 16),
            ("Tokyo", "Asia/Tokyo", 9, 18),
            ("London", "Europe/London", 8, 17),
            ("New York", "America/New_York", 8, 17))
MAIN = tuple(s[0] for s in SESSIONS)
OVERLAPS = (("London-New York overlap", "London", "New York"),
            ("Tokyo-London overlap", "Tokyo", "London"),
            ("Sydney-Tokyo overlap", "Sydney", "Tokyo"))
WEEKEND, OFF = "Weekend", "Off hours"
BUCKETS = MAIN + tuple(o[0] for o in OVERLAPS) + (WEEKEND, OFF)
_TZ = {name: ZoneInfo(tz) for name, tz, _a, _b in SESSIONS}
_HOURS = {name: (a, b) for name, _tz, a, b in SESSIONS}


def _utc(t=None) -> datetime:
    t = t or datetime.now(UTC)
    if isinstance(t, (int, float)):
        t = datetime.fromtimestamp(t / 1000 if t > 1e11 else t, UTC)
    return t.astimezone(UTC) if t.tzinfo else t.replace(tzinfo=UTC)


def sig(x, n=5):
    """Round to n significant digits: a price of 1.08712 and one of 97312.5 both keep their
    meaning, where a fixed number of decimals ruins one of them."""
    if x is None:
        return None
    x = float(x)
    if x == 0 or not math.isfinite(x):
        return 0.0 if x == 0 else None
    return round(x, max(0, n - 1 - int(math.floor(math.log10(abs(x))))))


def _mean(v):
    return sum(v) / len(v) if v else 0.0


# ── the clock ────────────────────────────────────────────────────────────────
def fx_open(t) -> bool:
    """The FX week: Sunday 17:00 to Friday 17:00 New York time."""
    ny = _utc(t).astimezone(NY)
    wd, h = ny.weekday(), ny.hour
    return not (wd == 5 or (wd == 4 and h >= 17) or (wd == 6 and h < 17))


def _week_open(t) -> datetime:
    """The most recent Sunday 17:00 New York at or before t: when this FX week began."""
    ny = _utc(t).astimezone(NY)
    sun = (ny - timedelta(days=(ny.weekday() - 6) % 7)).replace(hour=17, minute=0, second=0, microsecond=0)
    if sun > ny:
        sun -= timedelta(days=7)
    return sun.astimezone(UTC)


def window(bucket, t):
    """(start, end) in UTC of the stretch of `bucket` that contains t, or None when t is not in it.
    Sydney's Monday starts when the FX week opens, not at 07:00 Sydney, which is before it."""
    t = _utc(t)
    if bucket in _HOURS:
        if not fx_open(t):
            return None
        loc = t.astimezone(_TZ[bucket])
        a, b = _HOURS[bucket]
        if loc.weekday() >= 5 or not (a <= loc.hour < b):
            return None
        start = loc.replace(hour=a, minute=0, second=0, microsecond=0).astimezone(UTC)
        end = loc.replace(hour=b, minute=0, second=0, microsecond=0).astimezone(UTC)
        return max(start, _week_open(t)), end
    for name, x, y in OVERLAPS:
        if bucket == name:
            wa, wb = window(x, t), window(y, t)
            return (max(wa[0], wb[0]), min(wa[1], wb[1])) if wa and wb else None
    if bucket == WEEKEND:
        if fx_open(t):
            return None
        ny = t.astimezone(NY)
        fri = (ny - timedelta(days=(ny.weekday() - 4) % 7)).replace(hour=17, minute=0, second=0, microsecond=0)
        if fri > ny:
            fri -= timedelta(days=7)
        return fri.astimezone(UTC), (fri + timedelta(days=2)).astimezone(UTC)
    if bucket == OFF and fx_open(t) and not any(window(n, t) for n in MAIN):
        h = t.replace(minute=0, second=0, microsecond=0)
        return h, h + timedelta(hours=1)
    return None


def buckets_at(t) -> list:
    """Every bucket the moment t falls in: the main sessions open, the overlaps of those, or the
    weekend, or off hours."""
    t = _utc(t)
    if not fx_open(t):
        return [WEEKEND]
    got = [n for n in MAIN if window(n, t)]
    got += [o[0] for o in OVERLAPS if o[1] in got and o[2] in got]
    return got or [OFF]


def headline(t=None) -> str:
    """The one name for now: an overlap if one is on, else the session that opened last."""
    t = _utc(t)
    b = buckets_at(t)
    for o in OVERLAPS:
        if o[0] in b:
            return o[0]
    mains = [x for x in b if x in MAIN]
    if mains:
        return max(mains, key=lambda n: window(n, t)[0])
    return b[0]


def parse_session(text):
    """'london', 'Asia', 'the overlap', 'NY', 'tokyo london' -> a bucket name; '', 'now' -> 'now';
    'all' -> 'all'; anything else -> None."""
    s = re.sub(r"[^a-z ]", " ", str(text or "").lower())
    s = " ".join(w for w in s.split() if w not in ("session", "the", "s", "hours", "market"))
    if s in ("", "now", "current", "right now", "this"):
        return "now"
    if s in ("all", "every", "each", "everything"):
        return "all"
    if s in ("weekend", "saturday", "sunday"):
        return WEEKEND
    if s in ("off", "off hours", "dead", "rollover"):
        return OFF
    words = {"sydney": "Sydney", "australia": "Sydney", "australian": "Sydney", "wellington": "Sydney",
             "tokyo": "Tokyo", "asia": "Tokyo", "asian": "Tokyo", "japan": "Tokyo",
             "london": "London", "europe": "London", "european": "London", "uk": "London",
             "york": "New York", "ny": "New York", "us": "New York", "usa": "New York",
             "america": "New York", "american": "New York", "newyork": "New York"}
    named = []
    for w in s.split():
        if w in words and words[w] not in named:
            named.append(words[w])
    if "overlap" in s or len(named) >= 2:
        for name, x, y in OVERLAPS:
            if {x, y} <= set(named):
                return name
        return OVERLAPS[0][0] if not named or named == ["London"] or named == ["New York"] else None
    return named[0] if named else None


def _phase(mins_in, mins_left) -> str:
    if mins_in < 60:
        return "first hour"
    if mins_left <= 60:
        return "last hour"
    return "middle"


def _effective_open(name, day_local):
    """When `name` really opens on that local date: its hour, or the FX week's open if that is
    later (Sydney on Monday), or None on a weekend or a day the FX week has closed."""
    tz = _TZ[name]
    a, b = _HOURS[name]
    if day_local.weekday() >= 5:
        return None
    start = datetime(day_local.year, day_local.month, day_local.day, a, tzinfo=tz).astimezone(UTC)
    end = datetime(day_local.year, day_local.month, day_local.day, b, tzinfo=tz).astimezone(UTC)
    if fx_open(start):
        return start
    nxt = _week_open(start) + timedelta(days=7)
    return nxt if start < nxt < end else None


def next_opens(now=None, limit=4) -> list:
    """The next open of each main session, soonest first."""
    now = _utc(now)
    out = []
    for name in MAIN:
        tz = _TZ[name]
        for d in range(0, 9):
            day = (now.astimezone(tz) + timedelta(days=d)).date()
            at = _effective_open(name, day)
            if at and at > now:
                out.append({"name": name, "at": at.isoformat(),
                            "in_minutes": round((at - now).total_seconds() / 60),
                            "local": at.astimezone(tz).strftime("%a %H:%M %Z")})
                break
    out.sort(key=lambda r: r["in_minutes"])
    return out[:limit]


def rollover(now=None) -> dict:
    """The next daily rollover: 17:00 New York, Sunday to Thursday (Friday's is the week's close)."""
    now = _utc(now)
    ny = now.astimezone(NY)
    for d in range(0, 8):
        cand = (ny + timedelta(days=d)).replace(hour=17, minute=0, second=0, microsecond=0)
        if cand > ny and cand.weekday() != 5:
            kind = "the FX week closes" if cand.weekday() == 4 else (
                "the FX week opens" if cand.weekday() == 6 else "daily rollover: spreads widen for a few minutes "
                                                                 "and overnight swaps are charged")
            return {"at": cand.astimezone(UTC).isoformat(),
                    "in_minutes": round((cand - ny).total_seconds() / 60), "what": kind}
    return {}


# Home exchanges, for indices and for commodity floor hours. Holidays are not included.
EXCHANGES = {
    "NYSE": ("New York Stock Exchange", "America/New_York", (9, 30), (16, 0), None),
    "XETRA": ("Frankfurt (Xetra)", "Europe/Berlin", (9, 0), (17, 30), None),
    "LSE": ("London Stock Exchange", "Europe/London", (8, 0), (16, 30), None),
    "PARIS": ("Euronext Paris", "Europe/Paris", (9, 0), (17, 30), None),
    "MADRID": ("Madrid (BME)", "Europe/Madrid", (9, 0), (17, 30), None),
    "MILAN": ("Milan (Borsa Italiana)", "Europe/Rome", (9, 0), (17, 30), None),
    "AMSTERDAM": ("Euronext Amsterdam", "Europe/Amsterdam", (9, 0), (17, 30), None),
    "ZURICH": ("SIX Swiss Exchange", "Europe/Zurich", (9, 0), (17, 30), None),
    "TOKYO": ("Tokyo Stock Exchange", "Asia/Tokyo", (9, 0), (15, 30), ((11, 30), (12, 30))),
    "HONGKONG": ("Hong Kong Exchange", "Asia/Hong_Kong", (9, 30), (16, 0), ((12, 0), (13, 0))),
    "SYDNEY": ("Australian Securities Exchange", "Australia/Sydney", (10, 0), (16, 0), None),
    "SHANGHAI": ("Shanghai Stock Exchange", "Asia/Shanghai", (9, 30), (15, 0), ((11, 30), (13, 0))),
    "INDIA": ("National Stock Exchange of India", "Asia/Kolkata", (9, 15), (15, 30), None),
    "SINGAPORE": ("Singapore Exchange", "Asia/Singapore", (9, 0), (17, 0), None),
    "COMEX": ("COMEX metals, main hours", "America/New_York", (8, 20), (13, 30), None),
    "NYMEX": ("NYMEX energy, main hours", "America/New_York", (9, 0), (14, 30), None),
}


def _hm(local, hm):
    return local.replace(hour=hm[0], minute=hm[1], second=0, microsecond=0)


def exchange_state(key, now=None) -> dict:
    """Open, at lunch or closed, with the times that matter next."""
    name, tz, a, b, lunch = EXCHANGES[key]
    now = _utc(now)
    loc = now.astimezone(ZoneInfo(tz))
    o, c = _hm(loc, a), _hm(loc, b)
    out = {"exchange": name, "hours": f"{a[0]:02d}:{a[1]:02d} to {b[0]:02d}:{b[1]:02d} {loc.strftime('%Z')}"
                                       + (f", lunch {lunch[0][0]:02d}:{lunch[0][1]:02d} to "
                                          f"{lunch[1][0]:02d}:{lunch[1][1]:02d}" if lunch else ""),
           "local_time": loc.strftime("%a %H:%M %Z")}
    if loc.weekday() < 5 and o <= loc < c:
        if lunch and _hm(loc, lunch[0]) <= loc < _hm(loc, lunch[1]):
            out.update(state="lunch", reopens_in_minutes=round((_hm(loc, lunch[1]) - loc).total_seconds() / 60))
        else:
            out.update(state="open", closes_in_minutes=round((c - loc).total_seconds() / 60),
                       opened_minutes_ago=round((loc - o).total_seconds() / 60))
    else:
        nxt = o if loc < o and loc.weekday() < 5 else None
        d = 1
        while nxt is None and d < 8:
            cand = _hm(loc + timedelta(days=d), a)
            if cand.weekday() < 5:
                nxt = cand
            d += 1
        out.update(state="closed", opens_in_minutes=round((nxt - loc).total_seconds() / 60) if nxt else None)
    return out


def exchanges(now=None) -> dict:
    now = _utc(now)
    rows = {k: exchange_state(k, now) for k in EXCHANGES}
    return {"open": [dict(r, key=k) for k, r in rows.items() if r["state"] != "closed"],
            "next_to_open": sorted(({"key": k, "exchange": r["exchange"], "opens_in_minutes": r["opens_in_minutes"]}
                                    for k, r in rows.items() if r["state"] == "closed" and r.get("opens_in_minutes")),
                                   key=lambda r: r["opens_in_minutes"])[:4]}


# Known scheduled times, in their own local time. Typical times only: the Economic Calendar
# has the actual events and dates. weekdays None = Monday to Friday.
RECURRING = (
    ("Japanese data releases", "Asia/Tokyo", 8, 50, None, "JPY pairs, JP225", "release"),
    ("Tokyo fix", "Asia/Tokyo", 9, 55, None, "JPY pairs", "fix"),
    ("China data and the yuan fixing", "Asia/Shanghai", 9, 15, None, "CNH, AUD, NZD, HK50, CN50", "fix"),
    ("New Zealand data releases", "Pacific/Auckland", 10, 45, None, "NZD pairs", "release"),
    ("Australian data releases", "Australia/Sydney", 11, 30, None, "AUD pairs, AUS200", "release"),
    ("UK data releases", "Europe/London", 7, 0, None, "GBP pairs, UK100", "release"),
    ("Swiss data releases", "Europe/Zurich", 8, 30, None, "CHF pairs", "release"),
    ("German and euro area data", "Europe/Berlin", 10, 0, None, "EUR pairs, DE40, EU50", "release"),
    ("LBMA gold price, morning", "Europe/London", 10, 30, None, "gold", "fix"),
    ("LBMA silver price", "Europe/London", 12, 0, None, "silver", "fix"),
    ("ECB reference rates", "Europe/Berlin", 14, 15, None, "EUR pairs", "fix"),
    ("LBMA gold price, afternoon", "Europe/London", 15, 0, None, "gold", "fix"),
    ("London 4pm FX fix (WM/Reuters)", "Europe/London", 16, 0, None, "every FX pair, heaviest at month end", "fix"),
    ("US and Canadian data releases", "America/New_York", 8, 30, None, "USD and CAD pairs, gold, US indices", "release"),
    ("US data releases (ISM, confidence, sales)", "America/New_York", 10, 0, None, "USD pairs, gold, US indices", "release"),
    ("API crude inventories", "America/New_York", 16, 30, (1,), "WTI and Brent", "release"),
    ("EIA crude inventories", "America/New_York", 10, 30, (2,), "WTI and Brent", "release"),
    ("EIA natural gas storage", "America/New_York", 10, 30, (3,), "natural gas", "release"),
    ("CME crypto futures weekly close", "America/New_York", 17, 0, (4,),
     "BTC and ETH: price often drifts away from the CME close over the weekend", "exchange"),
    ("CME crypto futures reopen", "America/New_York", 18, 0, (6,), "BTC and ETH", "exchange"),
)


def schedule(now=None, hours=24) -> list:
    """Everything known to happen in the next `hours`: session opens and closes, overlaps,
    exchange opens, closes and lunches, the rollover, and the usual release and fix times."""
    now = _utc(now)
    hours = max(1, min(int(hours or 24), 168))
    end = now + timedelta(hours=hours)
    out = []

    def add(at, what, kind, affects=""):
        if now <= at <= end:
            out.append({"at": at.isoformat(), "in_minutes": round((at - now).total_seconds() / 60),
                        "what": what, "kind": kind, "affects": affects})

    for d in range(-1, hours // 24 + 3):
        for name in MAIN:
            tz = _TZ[name]
            day = (now.astimezone(tz) + timedelta(days=d)).date()
            at = _effective_open(name, day)
            if at:
                add(at, f"{name} opens", "session")
                close = datetime(day.year, day.month, day.day, _HOURS[name][1], tzinfo=tz).astimezone(UTC)
                add(close, f"{name} closes", "session")
        for key, (name, tz, a, b, lunch) in EXCHANGES.items():
            z = ZoneInfo(tz)
            day = (now.astimezone(z) + timedelta(days=d)).date()
            if day.weekday() >= 5:
                continue
            base = datetime(day.year, day.month, day.day, tzinfo=z)
            add((base + timedelta(hours=a[0], minutes=a[1])).astimezone(UTC), f"{name} opens", "exchange")
            add((base + timedelta(hours=b[0], minutes=b[1])).astimezone(UTC), f"{name} closes", "exchange")
            if lunch:
                add((base + timedelta(hours=lunch[0][0], minutes=lunch[0][1])).astimezone(UTC),
                    f"{name} lunch break", "exchange")
        for what, tz, hh, mm, days, affects, kind in RECURRING:
            z = ZoneInfo(tz)
            day = (now.astimezone(z) + timedelta(days=d)).date()
            if (days is None and day.weekday() >= 5) or (days is not None and day.weekday() not in days):
                continue
            add(datetime(day.year, day.month, day.day, hh, mm, tzinfo=z).astimezone(UTC), what, kind, affects)
    # Overlaps start when the later session opens and end when the earlier one closes.
    t = now.replace(minute=0, second=0, microsecond=0)
    prev = set(buckets_at(t))
    while t <= end:
        t += timedelta(minutes=30)
        cur = set(buckets_at(t))
        for name, _x, _y in OVERLAPS:
            if name in cur and name not in prev:
                add(t, f"{name} begins", "session")
            if name in prev and name not in cur:
                add(t, f"{name} ends", "session")
        prev = cur
    r = rollover(now)
    if r:
        add(datetime.fromisoformat(r["at"]), "17:00 New York: " + r["what"], "rollover", "every FX pair")
    seen, uniq = set(), []
    for row in sorted(out, key=lambda r: r["at"]):
        k = (row["at"], row["what"])
        if k not in seen:
            seen.add(k)
            uniq.append(row)
    return uniq


def _week_note(now) -> str:
    ny = now.astimezone(NY)
    if not fx_open(now):
        return "Weekend: FX, metals, energy and indices are shut; crypto trades on thinner books."
    if ny.weekday() == 6 or (ny.weekday() == 0 and now.astimezone(_TZ["Tokyo"]).hour < 12):
        return "The week's first hours: thin until Tokyo is under way, and weekend gaps get filled or extended."
    if ny.weekday() == 4 and ny.hour >= 12:
        return "Friday afternoon in New York: liquidity thins into the weekly close at 17:00 New York."
    return ""


def clock(now=None) -> dict:
    """Which session it is, exactly: what is open, how long each has run and has left, the
    overlaps, what opens next, the exchanges, the rollover and what is due in the next 4 hours."""
    now = _utc(now)
    b = buckets_at(now)
    head = headline(now)
    open_ = []
    for n in MAIN:
        w = window(n, now)
        if w:
            mins_in = (now - w[0]).total_seconds() / 60
            left = (w[1] - now).total_seconds() / 60
            open_.append({"name": n, "local_time": now.astimezone(_TZ[n]).strftime("%a %H:%M %Z"),
                          "opened": w[0].isoformat(), "closes": w[1].isoformat(),
                          "opened_minutes_ago": round(mins_in), "closes_in_minutes": round(left),
                          "phase": _phase(mins_in, left)})
    overlaps = []
    for name, _x, _y in OVERLAPS:
        if name in b:
            w = window(name, now)
            overlaps.append({"name": name, "ends_in_minutes": round((w[1] - now).total_seconds() / 60)})
    nxt = next_opens(now)
    if head == WEEKEND:
        fxo = _week_open(now) + timedelta(days=7)
        label = (f"Weekend: FX is shut, crypto trades. The FX week opens in "
                 f"{_dur((fxo - now).total_seconds() / 60)}, with Sydney.")
    elif overlaps:
        label = f"{overlaps[0]['name']}, {_dur(overlaps[0]['ends_in_minutes'])} left"
        if overlaps[0]["name"] == OVERLAPS[0][0]:
            label += ": the most liquid hours of the FX day"
    elif open_:
        cur = next(o for o in open_ if o["name"] == head)
        label = f"{head} session, {cur['phase']}, {_dur(cur['closes_in_minutes'])} left"
    else:
        label = "Between sessions: New York has closed and Sydney has not opened, the thinnest hours"
    if nxt and head != WEEKEND:
        label += f". Next: {nxt[0]['name']} in {_dur(nxt[0]['in_minutes'])}"
    return {"now_utc": now.isoformat(timespec="seconds"), "session": head, "label": label,
            "fx_open": fx_open(now), "open": open_, "overlaps": overlaps, "in": b,
            "next": nxt, "rollover": rollover(now), "exchanges": exchanges(now),
            "coming_up": schedule(now, 4), "week": _week_note(now),
            "read": "Sessions are kept in their own local time, so daylight saving is already "
                    "allowed for. Exchange holidays are not included. Release times are the usual "
                    "times: the Economic Calendar has the actual events."}


def _dur(mins) -> str:
    mins = int(round(float(mins or 0)))
    h, m = divmod(max(0, mins), 60)
    return f"{h}h{m:02d}" if h else f"{m} min"


# ── what is known ────────────────────────────────────────────────────────────
# A currency's home session(s) and the times its own news comes out.
CCY = {
    "USD": (("New York",), "US data 08:30 and 10:00 New York time"),
    "CAD": (("New York",), "Canadian data 08:30 New York time"),
    "MXN": (("New York",), "Mexican data around 07:00 to 09:00 New York time"),
    "BRL": (("New York",), "Brazilian data in the New York morning"),
    "EUR": (("London",), "German and euro area data 08:00 to 11:00 Frankfurt time, ECB fix 14:15"),
    "GBP": (("London",), "UK data 07:00 London time"),
    "CHF": (("London",), "Swiss data 08:30 Zurich time"),
    "SEK": (("London",), "Swedish data 08:00 Stockholm time"),
    "NOK": (("London",), "Norwegian data 08:00 Oslo time"),
    "DKK": (("London",), "Danish data in the European morning"),
    "PLN": (("London",), "Polish data in the European morning"),
    "HUF": (("London",), "Hungarian data in the European morning"),
    "CZK": (("London",), "Czech data in the European morning"),
    "TRY": (("London",), "Turkish data 10:00 Istanbul time"),
    "ZAR": (("London",), "South African data 11:30 Johannesburg time"),
    "ILS": (("London",), "Israeli data in the European afternoon"),
    "RUB": (("London",), "Russian data in the European morning"),
    "JPY": (("Tokyo",), "Japanese data 08:50 Tokyo time, Tokyo fix 09:55"),
    "CNH": (("Tokyo",), "China data and the yuan fixing around 09:15 Beijing time"),
    "CNY": (("Tokyo",), "China data and the yuan fixing around 09:15 Beijing time"),
    "HKD": (("Tokyo",), "Hong Kong data in the Asian afternoon"),
    "SGD": (("Tokyo",), "Singapore data in the Asian afternoon"),
    "THB": (("Tokyo",), "Thai data in the Asian morning"),
    "KRW": (("Tokyo",), "Korean data in the Asian morning"),
    "INR": (("Tokyo",), "Indian data in the Asian afternoon"),
    "AUD": (("Sydney", "Tokyo"), "Australian data 11:30 Sydney time"),
    "NZD": (("Sydney", "Tokyo"), "New Zealand data 10:45 Wellington time"),
}

_CRYPTO = ("BTC", "ETH", "XRP", "SOL", "ADA", "DOGE", "LTC", "BNB", "DOT", "LINK", "AVAX", "MATIC",
           "POL", "TRX", "XLM", "BCH", "SHIB", "UNI", "ATOM", "TON", "NEAR", "XMR", "ETC", "FIL",
           "APT", "ARB", "SUI", "PEPE", "AAVE", "ALGO", "XTZ", "EOS", "HBAR", "ICP", "INJ", "RNDR")
_METALS = (("XAU", "gold"), ("GOLD", "gold"), ("XAG", "silver"), ("SILVER", "silver"),
           ("XPT", "platinum"), ("PLATINUM", "platinum"), ("XPD", "palladium"), ("PALLADIUM", "palladium"),
           ("XCU", "copper"), ("COPPER", "copper"))
_ENERGY = (("USOIL", "wti"), ("WTI", "wti"), ("XTI", "wti"), ("CRUDE", "wti"),
           ("UKOIL", "brent"), ("BRENT", "brent"), ("XBR", "brent"),
           ("XNG", "gas"), ("NGAS", "gas"), ("NATGAS", "gas"), ("OIL", "wti"))
# Index name patterns -> (exchange key, plain name, what moves it on schedule).
_US_DATA = "US data 08:30 and 10:00 New York time"
_EU_DATA = "German and euro area data 08:00 to 11:00 Frankfurt time"
_INDEX = (
    (r"^(US30|USA30|DJ30|DJI|DOW|WS30)", "NYSE", "Dow Jones 30", _US_DATA),
    (r"^(US500|USA500|SPX|SP500)", "NYSE", "S&P 500", _US_DATA),
    (r"^(USTEC|NAS|NDX|US100|USA100|TECH100)", "NYSE", "Nasdaq 100", _US_DATA),
    (r"^(US2000|US2K|RUSSELL|USSC2000)", "NYSE", "Russell 2000", _US_DATA),
    (r"^(VIX|VOLX)", "NYSE", "VIX", _US_DATA),
    (r"^(USDX|DXY|USDINDEX)", "NYSE", "US dollar index", _US_DATA),
    (r"^(DE40|GER40|DE30|GER30|DAX|GERMANY40)", "XETRA", "DAX 40", _EU_DATA),
    (r"^(EU50|EUSTX50|STOXX50|ESTX50|EUSTOXX|SX5E)", "XETRA", "Euro Stoxx 50", _EU_DATA),
    (r"^(UK100|GB100|FTSE|UKX)", "LSE", "FTSE 100", "UK data 07:00 London time"),
    (r"^(FR40|FRA40|CAC)", "PARIS", "CAC 40", _EU_DATA),
    (r"^(ES35|SPA35|ESP35|IBEX)", "MADRID", "IBEX 35", _EU_DATA),
    (r"^(IT40|ITA40|FTMIB)", "MILAN", "FTSE MIB", _EU_DATA),
    (r"^(NL25|NED25|AEX)", "AMSTERDAM", "AEX 25", _EU_DATA),
    (r"^(CH20|SWI20|SUI20|SMI)", "ZURICH", "SMI 20", "Swiss data 08:30 Zurich time"),
    (r"^(JP225|JPN225|NIKKEI|NI225|J225)", "TOKYO", "Nikkei 225", "Japanese data 08:50 Tokyo time"),
    (r"^(HK50|HSI|HK33|HKG33)", "HONGKONG", "Hang Seng", "China data around 09:15 Beijing time"),
    (r"^(AUS200|AU200|ASX200)", "SYDNEY", "ASX 200", "Australian data 11:30 Sydney time"),
    (r"^(CN50|CHINA50|CHN50|CHINAA50|A50)", "SHANGHAI", "China A50", "China data around 09:15 Beijing time"),
    (r"^(IN50|IND50|NIFTY)", "INDIA", "Nifty 50", "Indian data in the Asian afternoon"),
    (r"^(SG30|SGP30|STI)", "SINGAPORE", "Singapore 30", "Singapore data in the Asian afternoon"),
)


def core(symbol) -> str:
    return re.sub(r"[^A-Z0-9]", "", str(symbol or "").upper())


def _index_of(c):
    for pat, ex, name, data in _INDEX:
        if re.match(pat, c):
            return ex, name, data
    return None


def _starts(c, table):
    for prefix, what in table:
        if c.startswith(prefix):
            return what
    return None


def classify(symbol, category=None):
    """fx, metals, energy, indices, crypto, stocks or None, from the name (and the broker's
    category where it has one)."""
    c, cat = core(symbol), str(category or "").lower()
    if "crypto" in cat:
        return "crypto"
    if _starts(c, _METALS):
        return "metals"
    if _index_of(c):
        return "indices"
    if len(c) >= 6 and c[:3] in CCY and c[3:6] in CCY:
        return "fx"
    if any(c.startswith(p) for p in _CRYPTO):
        return "crypto"
    if _starts(c, _ENERGY):
        return "energy"
    for word, cls in (("stock", "stocks"), ("share", "stocks"), ("equit", "stocks"), ("index", "indices"),
                      ("indices", "indices"), ("energ", "energy"), ("oil", "energy"), ("metal", "metals"),
                      ("forex", "fx"), ("currenc", "fx")):
        if word in cat:
            return cls
    return None


def _ordered(sessions):
    return [s for s in MAIN if s in set(sessions)]


def known(symbol, cls=None, category=None) -> dict:
    """What any trader knows about when this instrument moves: its home sessions, its busiest and
    quietest stretches, its scheduled times. Rules, not measurement: `profile` is the proof."""
    c = core(symbol)
    cls = cls or classify(symbol, category)
    out = {"symbol": symbol, "class": cls}
    if cls == "fx" and len(c) >= 6 and c[:3] in CCY and c[3:6] in CCY:
        legs = (c[:3], c[3:6])
        homes = _ordered([s for leg in legs for s in CCY[leg][0]])
        asia = [s for s in homes if s in ("Sydney", "Tokyo")]
        if "London" in homes and "New York" in homes:
            busiest = "the London-New York overlap, the most liquid hours of the FX day"
        elif "London" in homes and asia:
            busiest = "the Tokyo-London overlap and the London morning"
        elif "New York" in homes and asia:
            busiest = (f"{' and '.join(asia)} for the {legs[0] if CCY[legs[0]][0][0] in asia else legs[1]} side, "
                       "New York for the other; the London-New York overlap is the most liquid stretch for every "
                       "USD pair")
        elif homes == ["London"]:
            busiest = "the London morning, 08:00 to 12:00 London time"
        elif homes == ["New York"]:
            busiest = "the New York morning, around the 08:30 data"
        else:
            busiest = f"the {' and '.join(asia)} session" + ("s" if len(asia) > 1 else "")
        quiet = [s for s in MAIN if s not in homes]
        notes = ["The thinnest hours are late New York and the gap before Sydney: spreads widen at the 17:00 "
                 "New York rollover."]
        if set(legs) & {"EUR", "GBP", "CHF"}:
            notes.append("The London open (08:00 London) is often the day's first big move for European currencies.")
        notes.append("The London 4pm fix brings heavy flows, most of all at month end.")
        out.update(trades="Sunday 17:00 to Friday 17:00 New York time",
                   home_sessions=homes, usually_busiest=busiest,
                   usually_quiet=(", ".join(quiet) + " (neither currency's home session)") if quiet else "none in particular",
                   scheduled=list(dict.fromkeys(CCY[leg][1] for leg in legs)) + ["London 4pm fix 16:00 London time"],
                   notes=notes)
        return out
    if cls == "metals":
        what = _starts(c, _METALS) or "the metal"
        sched = {"gold": ["LBMA gold price 10:30 and 15:00 London time", _US_DATA],
                 "silver": ["LBMA silver price 12:00 London time", _US_DATA]}.get(what, [_US_DATA])
        out.update(trades="Sunday 18:00 to Friday 17:00 New York time, with a daily break at 17:00 New York",
                   home_sessions=["London", "New York"],
                   usually_busiest="the London-New York overlap: the COMEX open at 08:20 New York and US data at 08:30",
                   usually_quiet="Sydney and the late New York afternoon",
                   scheduled=sched + ["COMEX main hours 08:20 to 13:30 New York time"],
                   notes=[f"{what.capitalize()} reacts to US rates and the dollar, so US data moves it most."
                          if what in ("gold", "silver") else f"{what.capitalize()} is a thinner market: wider "
                          "spreads outside London and New York."])
        return out
    if cls == "energy":
        what = _starts(c, _ENERGY) or "wti"
        if what == "gas":
            out.update(home_sessions=["New York"],
                       usually_busiest="NYMEX main hours, 09:00 to 14:30 New York time",
                       scheduled=["EIA natural gas storage, Thursday 10:30 New York time"],
                       notes=["Weather forecasts move it as much as data does."])
        elif what == "brent":
            out.update(home_sessions=["London", "New York"],
                       usually_busiest="the London-New York overlap",
                       scheduled=["API crude inventories Tuesday 16:30 New York", "EIA crude inventories Wednesday 10:30 New York"],
                       notes=["Brent is priced in London; OPEC news moves it at any hour."])
        else:
            out.update(home_sessions=["New York"],
                       usually_busiest="NYMEX main hours, 09:00 to 14:30 New York time, and the EIA release",
                       scheduled=["API crude inventories Tuesday 16:30 New York", "EIA crude inventories Wednesday 10:30 New York"],
                       notes=["OPEC news moves oil at any hour."])
        out.update(trades="Sunday 18:00 to Friday 17:00 New York time, with a daily break at 17:00 New York",
                   usually_quiet="Sydney and Tokyo")
        return out
    if cls == "indices":
        hit = _index_of(c)
        if hit:
            key, name, data = hit
            ex = EXCHANGES[key]
            st = exchange_state(key)
            lunch = ex[4]
            out.update(index=name, exchange=ex[0], cash_session=st["hours"],
                       home_sessions=_ordered(_EX_SESSION.get(key, ())),
                       usually_busiest="the cash open and its first hour, then the last hour before the close",
                       usually_quiet="outside its cash session" + (", and the lunch break" if lunch else ""),
                       scheduled=[data, f"cash open {ex[2][0]:02d}:{ex[2][1]:02d} local time"],
                       notes=["The cash open often gaps from the overnight price: the biggest move of the day "
                              "usually comes in its first hour.",
                              "The index CFD trades almost round the clock, but its real volume is the cash session."])
        else:
            out.update(home_sessions=[], usually_busiest="its home exchange's cash session",
                       notes=["No known exchange for this name: the measured profile is the evidence."])
        return out
    if cls == "crypto":
        out.update(trades="every hour of every day, weekends included",
                   home_sessions=list(MAIN) + [WEEKEND],
                   usually_busiest="the London-New York overlap and the US afternoon, when US spot ETF flows trade",
                   usually_quiet="late Asia and the weekend, when thin books can make sudden moves",
                   scheduled=["US data 08:30 and 10:00 New York time moves it with risk assets",
                              "CME crypto futures stop Friday 17:00 New York and reopen Sunday 18:00"],
                   notes=["On weekends it is often the only market open: that is not the same as it moving."])
        return out
    if cls == "stocks":
        out.update(home_sessions=["New York"],
                   usually_busiest="the first and last hour of its home exchange's cash session (US shares: 09:30 to "
                                   "16:00 New York time)",
                   usually_quiet="outside the cash session",
                   notes=["Earnings, before the open or after the close, move a share most."])
        return out
    out.update(home_sessions=[], note="No known session pattern for this name: the measured profile is the evidence.")
    return out


_EX_SESSION = {"NYSE": ("New York",), "COMEX": ("New York",), "NYMEX": ("New York",),
               "XETRA": ("London",), "LSE": ("London",), "PARIS": ("London",), "MADRID": ("London",),
               "MILAN": ("London",), "AMSTERDAM": ("London",), "ZURICH": ("London",),
               "TOKYO": ("Tokyo",), "HONGKONG": ("Tokyo",), "SHANGHAI": ("Tokyo",), "INDIA": ("Tokyo",),
               "SINGAPORE": ("Tokyo",), "SYDNEY": ("Sydney",)}


# ── what its own bars prove ──────────────────────────────────────────────────
def _rows(bars):
    out = []
    for b in bars or []:
        try:
            out.append((_utc(int(b["t"])), float(b["o"]), float(b["h"]), float(b["l"]), float(b["c"])))
        except (KeyError, TypeError, ValueError):
            continue
    out.sort(key=lambda r: r[0])
    return out


def profile(bars) -> dict | None:
    """Hourly bars (closed ones, oldest first) -> how this instrument behaves in each session,
    each hour of the day and each day of the week, measured against its OWN typical hour.

    activity 1.6 = its hours in that session are 60% busier than its average hour; 0.5 = half.
    usual_range_after_hours[k] = its usual high-low range k+1 hours into that session, which is
    what "is it moving properly so far" is compared with."""
    rows = _rows(bars)
    if len(rows) < 48:
        return None
    tr = [rows[0][2] - rows[0][3]]
    for (_t, _o, h, lo, _c), prev in zip(rows[1:], rows[:-1]):
        pc = prev[4]
        tr.append(max(h - lo, abs(h - pc), abs(lo - pc)))
    normal = _mean(tr)
    total = sum(tr)
    if normal <= 0:
        return None
    acc = {b: {"tr": [], "days": {}} for b in BUCKETS}
    by_hour = [[] for _ in range(24)]
    by_day = [[] for _ in range(7)]
    for (t, o, h, lo, c), x in zip(rows, tr):
        by_hour[t.hour].append(x)
        by_day[t.weekday()].append(x)
        for b in buckets_at(t):
            a = acc[b]
            a["tr"].append(x)
            w = window(b, t)
            key = w[0].isoformat() if w else t.date().isoformat()
            d = a["days"].get(key)
            if d is None:
                d = a["days"][key] = {"start": w[0] if w else None, "o": o, "c": c, "h": h, "l": lo,
                                      "tr": [], "bars": []}
            d["c"], d["h"], d["l"] = c, max(d["h"], h), min(d["l"], lo)
            d["tr"].append(x)
            d["bars"].append((t, h, lo))
    sessions = {}
    for b, a in acc.items():
        days = list(a["days"].values())
        if len(a["tr"]) < 3 or len(days) < 2:
            continue
        ranges = [d["h"] - d["l"] for d in days]
        moves = [d["c"] - d["o"] for d in days]
        stat = {"activity": round(_mean(a["tr"]) / normal, 2),
                "share_of_movement_pct": round(100 * sum(a["tr"]) / total, 1),
                "avg_range": sig(_mean(ranges)),
                "avg_range_in_normal_hours": round(_mean(ranges) / normal, 1),
                "directional_pct": round(100 * sum(1 for r, m in zip(ranges, moves) if r > 0 and abs(m) >= 0.6 * r)
                                         / len(days)),
                "up_pct": round(100 * sum(1 for m in moves if m > 0) / len(days)),
                "busier_than_usual_pct": round(100 * sum(1 for d in days if _mean(d["tr"]) > normal) / len(days)),
                "hours_measured": len(a["tr"]), "sessions_measured": len(days)}
        if b != OFF:
            sums, cnts = [], []
            for d in days:
                if not d["start"]:
                    continue
                hi = lo = None
                vals = {}
                for t, h, l_ in d["bars"]:
                    hi = h if hi is None else max(hi, h)
                    lo = l_ if lo is None else min(lo, l_)
                    vals[int((t - d["start"]).total_seconds() // 3600)] = hi - lo
                last = None
                for k in range(0, max(vals) + 1 if vals else 0):
                    last = vals.get(k, last)
                    if last is None:
                        continue
                    while len(sums) <= k:
                        sums.append(0.0)
                        cnts.append(0)
                    sums[k] += last
                    cnts[k] += 1
            curve = []
            for s_, n_ in zip(sums, cnts):
                if n_ < 2:
                    break
                curve.append(sig(s_ / n_))
            stat["usual_range_after_hours"] = curve
        sessions[b] = stat
    ranking = sorted((b for b in sessions if b != OFF and sessions[b]["sessions_measured"] >= 3),
                     key=lambda b: sessions[b]["activity"], reverse=True)
    hours = [{"hour_utc": h, "activity": round(_mean(v) / normal, 2), "samples": len(v)}
             for h, v in enumerate(by_hour) if len(v) >= 3]
    names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    return {"bars": len(rows), "from": rows[0][0].isoformat(), "to": rows[-1][0].isoformat(),
            "normal_hour": sig(normal), "sessions": sessions, "ranking": ranking,
            "busiest_session": ranking[0] if ranking else None,
            "quietest_session": ranking[-1] if ranking else None,
            "hours_utc": hours,
            "busiest_hours_utc": [h["hour_utc"] for h in sorted(hours, key=lambda h: -h["activity"])[:4]],
            "quietest_hours_utc": [h["hour_utc"] for h in sorted(hours, key=lambda h: h["activity"])[:3]],
            "weekdays": {names[i]: round(_mean(v) / normal, 2) for i, v in enumerate(by_day) if len(v) >= 3}}


def _interp(curve, hours_in):
    """The usual range `hours_in` hours into a session, from its hour-by-hour curve."""
    if not curve or hours_in <= 0:
        return None
    if hours_in < 1:
        return curve[0] * hours_in
    i = int(math.floor(hours_in)) - 1
    frac = hours_in - math.floor(hours_in)
    if i + 1 < len(curve):
        return curve[i] + frac * (curve[i + 1] - curve[i])
    return curve[min(i, len(curve) - 1)]


def verdict(ratio):
    if ratio is None:
        return None
    if ratio < 0.6:
        return "much quieter than usual"
    if ratio < 0.85:
        return "quieter than usual"
    if ratio <= 1.2:
        return "about usual"
    if ratio <= 1.6:
        return "busier than usual"
    return "much busier than usual"


def now_state(bars, prof, now=None) -> dict | None:
    """Is it moving the way it usually does in this session? Its range since each open session
    began, against its usual range by the same point in that session, plus its last hour against
    its usual for that hour of the day. `bars` must include the forming hour."""
    now = _utc(now)
    rows = _rows(bars)
    if not rows or not prof:
        return None
    last_t = rows[-1][0]
    if (now - last_t).total_seconds() > 2 * 3600 + 120:
        return {"market": "not trading now: no bar in the last two hours", "last_bar": last_t.isoformat(),
                "sessions_now": []}
    normal = float(prof["normal_hour"] or 0) or None
    out = []
    for b in buckets_at(now):
        w = window(b, now)
        if not w:
            continue
        sel = [r for r in rows if r[0] >= w[0]]
        if not sel:
            continue
        so_far = max(r[2] for r in sel) - min(r[3] for r in sel)
        move = sel[-1][4] - sel[0][1]
        hours_in = (now - w[0]).total_seconds() / 3600
        stat = prof["sessions"].get(b) or {}
        usual = _interp(stat.get("usual_range_after_hours") or [], hours_in)
        ratio = round(so_far / usual, 2) if usual else None
        rank = prof["ranking"].index(b) + 1 if b in prof.get("ranking", []) else None
        out.append({"session": b, "hours_in": round(hours_in, 1), "range_so_far": sig(so_far),
                    "usual_range_by_now": sig(usual), "so_far_vs_usual": ratio, "verdict": verdict(ratio),
                    "move_so_far_in_normal_hours": round(move / normal, 1) if normal else None,
                    "usual_activity_in_this_session": stat.get("activity"),
                    "its_rank_among_sessions": rank})
    done = [r for r in rows if r[0] <= now - timedelta(hours=1)]
    last_hour = None
    if len(done) >= 2 and normal:
        t, _o, h, lo, _c = done[-1]
        pc = done[-2][4]
        x = max(h - lo, abs(h - pc), abs(lo - pc))
        usual_h = next((hh["activity"] for hh in prof.get("hours_utc", []) if hh["hour_utc"] == t.hour), None)
        last_hour = {"hour_utc": t.hour, "range": sig(x),
                     "vs_usual_for_that_hour": round(x / (usual_h * normal), 2) if usual_h else None}
    head = next((r for r in out if r["session"] == headline(now)), out[0] if out else None)
    return {"sessions_now": out, "last_hour": last_hour,
            "label": (f"{head['verdict']} for {head['session']} so far ({head['so_far_vs_usual']}x its usual range "
                      f"by this point)" if head and head.get("verdict") else None)}


AHEAD_HOURS = 4
WEEKDAY_CLAMP = (0.5, 1.5)
TODAY_WEIGHT = 0.5          # how much today's pace moves the usual: 1.4x today lifts the usual 20%


def pace(bars, prof, now=None, hours=3) -> dict | None:
    """How it is running today against ITS USUAL FOR THE SAME HOURS of the day: its last few
    closed hours against what those hours usually bring. A London open as busy as London opens
    usually are is 1.0, not "moving a lot"; a quiet Tokyo morning in a pair that is usually
    busy then is below 1. `bars` include the forming hour, which is left out (half an hour)."""
    now = _utc(now)
    rows = _rows(bars)
    normal = float((prof or {}).get("normal_hour") or 0)
    usual = {h["hour_utc"]: h["activity"] for h in (prof or {}).get("hours_utc", [])}
    if len(rows) < 2 or normal <= 0 or not usual:
        return None
    got = exp = 0.0
    n = 0
    for i in range(1, len(rows)):
        t, _o, h, lo, _c = rows[i]
        if not (now - timedelta(hours=hours + 1) <= t <= now - timedelta(hours=1)):
            continue
        u = usual.get(t.hour)
        if not u:
            continue
        pc = rows[i - 1][4]
        got += max(h - lo, abs(h - pc), abs(lo - pc))
        exp += u * normal
        n += 1
    if not n or exp <= 0:
        return None
    return {"vs_usual_same_hours": round(got / exp, 2), "hours": n}


def ahead(prof, now=None, hours=AHEAD_HOURS, always_open=False, today=None) -> dict | None:
    """What it usually does in the hours AHEAD, not what it just did: its usual activity hour by
    hour from now (by UTC hour of day, and day of week, against its own normal hour; nothing
    where its market is shut), then that moved by today's pace. A market leaving its busy hours
    quietens whatever it just did; one heading into them picks up. Pure."""
    now = _utc(now)
    usual = {h["hour_utc"]: h["activity"] for h in (prof or {}).get("hours_utc", [])}
    if not usual:
        return None
    names = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
    wd = {k: v for k, v in ((prof or {}).get("weekdays") or {}).items() if v}
    wd_mean = _mean(list(wd.values())) or 1.0
    hours = max(1, min(int(round(float(hours or AHEAD_HOURS))), 24))
    start = now.replace(minute=0, second=0, microsecond=0)
    first = 1 - (now - start).total_seconds() / 3600       # what is left of the hour we are in
    slots, shut = [], 0
    for k in range(hours + 1):
        t = start + timedelta(hours=k)
        weight = first if k == 0 else (1.0 if k < hours else 1 - first)
        if weight <= 0:
            continue
        mid = t + timedelta(minutes=30)
        if not always_open and not fx_open(mid):
            a = 0.0
            shut += 1
        else:
            f = wd.get(names[mid.weekday()])
            f = min(max(f / wd_mean, WEEKDAY_CLAMP[0]), WEEKDAY_CLAMP[1]) if f else 1.0
            a = usual.get(mid.hour, 0.0) * f
        slots.append((a, weight))
    total = sum(w for _a, w in slots)
    usual_ahead = sum(a * w for a, w in slots) / total if total else 0.0
    ratio = (today or {}).get("vs_usual_same_hours") if isinstance(today, dict) else today
    lift = 1 + TODAY_WEIGHT * (min(max(float(ratio), 0.4), 2.5) - 1) if ratio else 1.0
    shape = [round(a, 1) for a, _w in slots][:6]
    now_a = shape[0] if shape else 0
    later = _mean(shape[1:4]) if len(shape) > 1 else now_a
    trend = ("picking up" if later > max(now_a * 1.25, now_a + 0.2) else
             "fading" if later < min(now_a * 0.8, now_a - 0.2) else "steady")
    return {"hours": hours, "usual_ahead": round(usual_ahead, 2), "today_vs_usual_same_hours": ratio,
            "expected_ahead": round(usual_ahead * lift, 2), "next_hours": shape, "trend": trend,
            "shut_hours": shut}


def row(symbol, cls, prof, state, bucket) -> dict:
    """One instrument in one session, for a ranking."""
    stat = ((prof or {}).get("sessions") or {}).get(bucket) or {}
    cur = next((r for r in (state or {}).get("sessions_now") or [] if r["session"] == bucket), None)
    return {"symbol": symbol, "class": cls, "usual_activity": stat.get("activity"),
            "share_of_movement_pct": stat.get("share_of_movement_pct"),
            "directional_pct": stat.get("directional_pct"),
            "so_far_vs_usual": cur.get("so_far_vs_usual") if cur else None,
            "verdict": cur.get("verdict") if cur else None,
            "move_so_far_in_normal_hours": cur.get("move_so_far_in_normal_hours") if cur else None,
            "busiest_session": (prof or {}).get("busiest_session"),
            "sessions_measured": stat.get("sessions_measured")}
