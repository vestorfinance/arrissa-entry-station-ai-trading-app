"""
Trading Sessions: reads hourly bars through the app, keeps each instrument's measured session
profile, and answers the clock, one instrument, a ranking, or a desk's brief.

All the work is here, so a caller (Continuum, a goal, the chat, an agent node, the API) only
asks. Nothing is judged: every number is against the instrument's own normal, and the reader
decides what it means.
"""
import json
import threading
import time
from datetime import datetime, timedelta, timezone

import sessions_engine as E

DEFAULT_DAYS = 20
PROFILE_TTL_S = 6 * 3600     # a session profile is weeks of bars: twice a day is plenty
RECENT_TTL_S = 300           # "so far this session" is read again after five minutes
RECENT_BARS = 40             # covers the longest window (a 9-hour session) and the hour before
BUDGET_S = 20                # a request waits this long at most; the rest is measured behind it
BRIEF_TTL_S = 300

# What a ranking screens when it is not given instruments: the names most traders mean, each
# resolved to whatever this broker calls it. One that the account does not carry is skipped.
UNIVERSE = ["EURUSD", "GBPUSD", "USDJPY", "USDCHF", "AUDUSD", "NZDUSD", "USDCAD", "EURJPY", "GBPJPY",
            "EURGBP", "AUDJPY", "EURAUD", "EURCHF", "GBPAUD", "CADJPY", "XAUUSD", "XAGUSD", "USOIL",
            "UKOIL", "XNGUSD", "US30", "US500", "USTEC", "DE40", "UK100", "JP225", "HK50", "AUS200",
            "BTCUSD", "ETHUSD", "XRPUSD", "SOLUSD"]

# Brokers name the same market differently: one carries DE40, another only DE30 or GER40. Tried in
# order when the name asked for is not on the account.
ALTERNATES = {"DE40": ["GER40", "DE30", "GER30", "DAX40"], "US500": ["SPX500", "SP500", "USA500"],
              "USTEC": ["NAS100", "US100", "USA100"], "US30": ["DJ30", "USA30", "WS30"],
              "UK100": ["FTSE100", "GB100"], "JP225": ["JPN225", "NIKKEI225"], "AUS200": ["AU200", "ASX200"],
              "HK50": ["HSI", "HK33"], "USOIL": ["WTI", "XTIUSD", "USOUSD"], "UKOIL": ["BRENT", "XBRUSD", "UKOUSD"],
              "XNGUSD": ["NGAS", "NATGAS"], "EU50": ["STOXX50", "EUSTX50"], "FR40": ["FRA40", "CAC40"]}

_prof = {}        # (user, account, symbol, days) -> {"at", "prof", "symbol", "account"}
_recent = {}      # (user, account, symbol) -> {"at", "bars", "symbol", "account"}
_offset = {}      # account -> hours its bar times run ahead of UTC
_brief = {}       # (user, account, symbols) -> {"at", "out"}
_filling = set()
_lock = threading.Lock()


def _as(user_id):
    import contextlib
    if not user_id:
        return contextlib.nullcontext()
    import user_session
    return user_session.as_user(user_id)


def _class(symbol, category=None):
    try:
        import autopilot_hunt as hunt
        got = hunt.class_of(symbol)
        if got:
            return got
    except Exception:
        pass
    return E.classify(symbol, category)


# ── bars ─────────────────────────────────────────────────────────────────────
def detect_offset(bars, now_s=None):
    """How many hours a broker's bar times run ahead of UTC, from its forming hour: an MT5
    server on UTC+2 stamps the hour that began at 10:00 UTC as 12:00. None when the last bar is
    not the forming one (market shut), so nothing can be told from it."""
    if not bars:
        return None
    now_s = now_s or time.time()
    hour_now = int(now_s // 3600) * 3600
    d = round((int(bars[-1]["t"]) / 1000 - hour_now) / 3600)
    return d if 0 <= d <= 14 else None


def _read(symbol, count, account=None):
    """(name on the broker, account that served it, bars in true UTC), oldest first."""
    import market
    r = market.candles(symbol, "H1", count, "bid", None, account)
    acct = str(r.get("account") or account or "")
    bars = [{"t": int(c["epoch_ms"]), "o": c["open"], "h": c["high"], "l": c["low"], "c": c["close"]}
            for c in r.get("candles") or [] if c.get("epoch_ms") is not None]
    off = detect_offset(bars)
    if off is not None:
        _offset[acct] = off
    off = _offset.get(acct, 0)
    if off:
        bars = [dict(b, t=b["t"] - off * 3600_000) for b in bars]
    return r.get("symbol") or symbol, acct, bars


def _closed(bars):
    if bars and int(bars[-1]["t"]) / 1000 > time.time() - 3600:
        return bars[:-1]
    return bars


def _db_get(account, symbol, days):
    try:
        import db
        with db.connect() as conn:
            r = conn.execute("SELECT profile, offset_h, extract(epoch FROM computed_at) AS at FROM session_profiles "
                             "WHERE account = %s AND symbol = %s AND days = %s",
                             (str(account), str(symbol).upper(), int(days))).fetchone()
        return dict(r) if r else None
    except Exception:
        return None


def _db_put(account, symbol, days, prof, offset_h):
    if not account or not prof:
        return
    try:
        import db
        with db.connect() as conn:
            conn.execute("INSERT INTO session_profiles (account, symbol, days, profile, offset_h, computed_at) "
                         "VALUES (%s, %s, %s, %s::jsonb, %s, now()) ON CONFLICT (account, symbol, days) DO UPDATE "
                         "SET profile = EXCLUDED.profile, offset_h = EXCLUDED.offset_h, computed_at = now()",
                         (str(account), str(symbol).upper(), int(days), json.dumps(prof), offset_h))
            conn.commit()
    except Exception:
        pass


def _days(days):
    try:
        return max(5, min(int(days or DEFAULT_DAYS), 60))
    except (TypeError, ValueError):
        return DEFAULT_DAYS


def _profile(user_id, symbol, account, days):
    key = (str(user_id or ""), str(account or ""), str(symbol).upper(), days)
    hit = _prof.get(key)
    if hit and time.time() - hit["at"] < PROFILE_TTL_S:
        return hit
    if account and not hit:
        row = _db_get(account, symbol, days)
        if row and time.time() - float(row["at"]) < PROFILE_TTL_S and row["profile"]:
            if row.get("offset_h") is not None and str(account) not in _offset:
                _offset[str(account)] = int(row["offset_h"])
            hit = _prof[key] = {"at": float(row["at"]), "prof": row["profile"], "symbol": symbol,
                                "account": str(account)}
            return hit
    served, acct, bars = _read(symbol, days * 24 + 30, account)
    prof = E.profile(_closed(bars))
    if prof is None:
        raise ValueError(f"not enough hourly history for {served} ({len(bars)} bars)")
    hit = _prof[key] = {"at": time.time(), "prof": prof, "symbol": served, "account": acct}
    _recent[key[:3]] = {"at": time.time(), "bars": bars[-RECENT_BARS:], "symbol": served, "account": acct}
    _db_put(account or acct, symbol, days, prof, _offset.get(acct))
    return hit


def _recent_bars(user_id, symbol, account):
    key = (str(user_id or ""), str(account or ""), str(symbol).upper())
    hit = _recent.get(key)
    if hit and time.time() - hit["at"] < RECENT_TTL_S:
        return hit["bars"]
    _served, acct, bars = _read(symbol, RECENT_BARS, account)
    _recent[key] = {"at": time.time(), "bars": bars, "symbol": _served, "account": acct}
    return bars


def _fill_later(user_id, symbols, account, days):
    """Measure what a request had no time for, behind it, so the next ask has it."""
    key = (str(user_id or ""), str(account or ""), days)
    with _lock:
        if key in _filling:
            return
        _filling.add(key)

    def run():
        try:
            with _as(user_id):
                for s in symbols:
                    try:
                        _profile(user_id, s, account, days)
                    except Exception:
                        continue
        finally:
            with _lock:
                _filling.discard(key)

    threading.Thread(target=run, name="sessions-fill", daemon=True).start()


# ── answers ──────────────────────────────────────────────────────────────────
READ = ("Every number is against this instrument's OWN normal hour, so instruments and classes "
        "compare fairly. activity: how busy its hours in that session are against its average hour "
        "(1.0 usual, 1.6 = 60% busier, 0.5 = half). so_far_vs_usual: its range since the session "
        "began against its usual range by the same point in that session (1.0 = moving as it usually "
        "does). ahead: what its next `hours` usually bring from now, by hour of day and weekday "
        "(usual_ahead, against its average hour; 0 while its market is shut), today_vs_usual_same_hours "
        "(its last closed hours against what those same hours usually bring), and expected_ahead (the "
        "usual moved halfway by today's pace). next_hours is the hour-by-hour shape; trend says whether "
        "it is heading into busier or quieter hours. These describe each instrument against itself: one "
        "that moves alike every hour (crypto) sits near 1 by construction, one with quiet nights (currency "
        "pairs, indices) reads high in its busy hours, so they do not rank classes against each other on "
        "their own. Measured on hourly bars over the past `days`; times are UTC.")


def clock(at=None):
    t = None
    if at:
        try:
            t = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("`at` must be an ISO time, e.g. 2026-12-18T14:00Z")
    return _clock(t)


def known(symbol, category=None):
    if not str(symbol or "").strip():
        raise ValueError("`symbol` is required, e.g. XAUUSD")
    out = E.known(symbol, _class(symbol, category), category)
    out["rows"] = known_rows(out)
    return out


_KNOWN_LABELS = (("trades", "Trades"), ("index", "Index"), ("exchange", "Home exchange"),
                 ("cash_session", "Cash session"), ("home_sessions", "Home sessions"),
                 ("usually_busiest", "Usually busiest"), ("usually_quiet", "Usually quiet"),
                 ("scheduled", "Scheduled"), ("notes", "Notes"), ("note", "Note"))


def known_rows(k):
    """The known behaviour as label/detail rows, for a page."""
    rows = []
    for key, label in _KNOWN_LABELS:
        v = k.get(key)
        if v in (None, "", []):
            continue
        rows.append({"what": label, "detail": "; ".join(v) if isinstance(v, list) else str(v)})
    return rows


def _table(prof):
    """The proven profile as rows, one per session, for a page or a quick read."""
    rows = []
    for b in (prof or {}).get("ranking", []) + [x for x in ((prof or {}).get("sessions") or {})
                                                if x not in (prof or {}).get("ranking", [])]:
        s = prof["sessions"][b]
        rows.append({"session": b, **{k: s.get(k) for k in (
            "activity", "share_of_movement_pct", "avg_range", "avg_range_in_normal_hours", "directional_pct",
            "up_pct", "busier_than_usual_pct", "sessions_measured")}})
    return rows


def _in_words(mins) -> str:
    h, m = divmod(max(0, int(mins)), 60)
    d, h = divmod(h, 24)
    if d:
        return f"{d}d {h}h {m:02d} min"
    return f"{h}h {m:02d} min" if h else f"{m} min"


def market(symbol, cls, now=None) -> dict:
    """Whether its market trades now and, when shut, when it opens to the minute. The same rule
    the app trades by (market_hours: crypto always; the rest follow the FX week and its daily
    rollover pause), so this page and the goals never disagree."""
    import market_hours as mh
    now = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    cat = "crypto" if cls == "crypto" else None
    if mh.is_open(symbol, cat, now):
        return {"market": "open", "opens_in_minutes": None, "opens_in": None, "opens_at": None}
    t, found = now.replace(second=0, microsecond=0), None
    for _ in range(8 * 24 * 4):                       # 15-minute steps, then back to the minute
        t += timedelta(minutes=15)
        if mh.is_open(symbol, cat, t):
            found = t
            break
    if found is None:
        return {"market": "closed", "opens_in_minutes": None, "opens_in": None, "opens_at": None}
    for _ in range(15):
        p = found - timedelta(minutes=1)
        if p <= now or not mh.is_open(symbol, cat, p):
            break
        found = p
    mins = max(1, int(-(-(found - now).total_seconds() // 60)))
    return {"market": "closed", "opens_in_minutes": mins, "opens_in": _in_words(mins),
            "opens_at": found.isoformat(timespec="minutes")}


def _clock(t=None) -> dict:
    """The session clock, with the weekend's reopening taken from the same rule as each row's
    "Opens in" (the broker's rollover pause included), so the page shows one time, not two."""
    clk = E.clock(t)
    if clk.get("session") == E.WEEKEND:
        m = market("EURUSD", "fx", t)
        if m.get("opens_in"):
            clk["label"] = (f"Weekend: FX is shut, crypto trades. Trading reopens in {m['opens_in']} "
                            f"({m['opens_at'][11:16]} UTC Sunday), with Sydney.")
            clk["reopens_at"] = m["opens_at"]
    return clk


def _hours(v):
    try:
        return max(1, min(int(float(v)), 24)) if v not in (None, "") else E.AHEAD_HOURS
    except (TypeError, ValueError):
        return E.AHEAD_HOURS


def _ahead(prof, bars, cls, hours):
    """The hours ahead for one instrument: its usual from now, moved by today's pace."""
    try:
        today = E.pace(bars, prof) if bars else None
        return E.ahead(prof, None, hours, always_open=cls == "crypto", today=today)
    except Exception:
        return None


def instrument(user_id, symbol, account=None, days=DEFAULT_DAYS, hours=None):
    """Everything about one instrument and sessions: known behaviour, measured behaviour, how
    it is moving in the session on now, and what the hours ahead usually bring."""
    if not str(symbol or "").strip():
        raise ValueError("`symbol` is required, e.g. USDJPY")
    days = _days(days)
    with _as(user_id):
        e = _profile(user_id, symbol, account, days)
        bars = _recent_bars(user_id, symbol, account)
        state = E.now_state(bars, e["prof"])
    cls = _class(e["symbol"])
    clk = _clock()
    return {"symbol": e["symbol"], "account": e["account"], "class": cls, "days": days,
            "session_now": clk["session"], "clock": clk["label"],
            "known": E.known(e["symbol"], cls),
            "proven": {k: v for k, v in e["prof"].items()},
            "sessions_table": _table(e["prof"]),
            "now": state, "ahead": _ahead(e["prof"], bars, cls, _hours(hours)),
            "market_now": market(e["symbol"], cls), "read": READ}


def _resolve_session(session):
    clk = _clock()
    want = E.parse_session(session)
    if want in (None,):
        raise ValueError(f"unknown session {session!r}: use now, Sydney, Tokyo, London, New York, "
                         "an overlap (e.g. 'London New York'), Weekend or Off hours")
    return clk, (clk["session"] if want in ("now", "all") else want)


def instruments(user_id, symbols=None, session="now", account=None, days=DEFAULT_DAYS, budget=BUDGET_S,
                limit=None, hours=None):
    """Which instruments move in a session: each one's usual activity there (measured) and, when
    that session is on now, how it is moving so far against its usual by this point, and what
    its next `hours` usually bring from now."""
    days = _days(days)
    hours = _hours(hours)
    clk, bucket = _resolve_session(session)
    live = bucket in clk["in"]
    names = [s.strip() for s in (symbols.split(",") if isinstance(symbols, str) else symbols or []) if s and s.strip()]
    names = list(dict.fromkeys(names or UNIVERSE))
    deadline = time.time() + float(budget or BUDGET_S)
    rows, waiting, missing = [], [], []
    with _as(user_id):
        for s in names:
            if time.time() > deadline:
                waiting.append(s)
                continue
            e, used, why = None, s, None
            for name in [s] + ALTERNATES.get(E.core(s), []):
                try:
                    e, used = _profile(user_id, name, account, days), name
                    break
                except Exception as ex:
                    why = why or str(ex)[:100]
            if e is None:
                missing.append({"symbol": s, "why": why})
                continue
            try:
                bars = _recent_bars(user_id, used, account) if live else None
                st = E.now_state(bars, e["prof"]) if live else None
            except Exception:
                bars = st = None
            cls = _class(e["symbol"])
            r = E.row(e["symbol"], cls, e["prof"], st, bucket)
            r.update(market(e["symbol"], cls))
            if r["market"] == "closed" and not r.get("verdict"):
                r["verdict"] = "market closed"
            if live:
                r["ahead"] = _ahead(e["prof"], bars, cls, hours)
                r["expected_ahead"] = (r["ahead"] or {}).get("expected_ahead")
                r["ahead_trend"] = (r["ahead"] or {}).get("trend")
            rows.append(r)
    if waiting:
        _fill_later(user_id, waiting, account, days)
    rows.sort(key=lambda r: (r["usual_activity"] is not None, r["usual_activity"] or 0), reverse=True)
    moving = sorted((r for r in rows if r.get("so_far_vs_usual") is not None),
                    key=lambda r: r["so_far_vs_usual"], reverse=True)
    by_ahead = sorted((r for r in rows if r.get("ahead")), key=lambda r: r["ahead"]["expected_ahead"], reverse=True)
    return {"session": bucket, "on_now": live, "clock": clk["label"], "days": days, "hours_ahead": hours if live else None,
            "most_ahead": [r["symbol"] for r in by_ahead[:8]],
            "expected_movers": [r["symbol"] for r in rows[:8] if (r["usual_activity"] or 0) > 1],
            "moving_now": [r["symbol"] for r in moving[:8] if r["so_far_vs_usual"] > 1],
            "quiet_now": [r["symbol"] for r in moving[::-1][:5] if r["so_far_vs_usual"] < 0.85],
            "rows": rows[:int(limit)] if limit else rows, "count": len(rows),
            "still_measuring": waiting, "not_read": missing, "read": READ}


def schedule(hours=24):
    return {"items": E.schedule(None, hours), "read": "Typical times in UTC, each kept in its own local time. "
            "Exchange holidays are not included; the Economic Calendar has the actual events."}


def desk_brief(user_id, account, symbols, days=DEFAULT_DAYS, hours=None):
    """For a desk that chooses what to trade (Continuum): the session on now, and for each of its
    instruments what the next `hours` (the goal's time) usually bring from now, moved by how it
    is running today against its usual for the same hours. Choosing by what an instrument just
    did picked USDJPY on a busy hour it was leaving. Compact, ranked by the hours ahead."""
    names = tuple(sorted({str(s) for s in symbols or [] if s}))
    hours = _hours(hours)
    key = (str(user_id or ""), str(account or ""), names, hours)
    hit = _brief.get(key)
    if hit and time.time() - hit["at"] < BRIEF_TTL_S:
        return hit["out"]
    got = instruments(user_id, list(names) or None, "now", account, days, budget=25, hours=hours)
    clk = _clock()
    # By class, then within a class by its hours ahead: no cross-class ranking, which would read as
    # an order to follow (currency pairs top every daytime list by how the number is built).
    rows = sorted(got["rows"], key=lambda r: (str(r["class"] or "~"),
                                              -((r.get("ahead") or {}).get("expected_ahead") or -1)))
    best = {}
    for r in rows:                     # the first of each class has the most ahead of it in that class
        a = r.get("ahead")
        if a and r["class"] and r["class"] not in best:
            best[r["class"]] = {"symbol": r["symbol"], "expected_ahead": a["expected_ahead"],
                                "usual_ahead": a["usual_ahead"], "today": a["today_vs_usual_same_hours"],
                                "trend": a["trend"], "next_hours": a["next_hours"]}
    out = {"session": got["session"], "now": clk["label"],
           "open": [{"name": o["name"], "phase": o["phase"], "closes_in_minutes": o["closes_in_minutes"]}
                    for o in clk["open"]],
           "next": [{"name": n["name"], "in_minutes": n["in_minutes"]} for n in clk["next"][:2]],
           "coming_up": [f"{c['what']} in {c['in_minutes']} min" for c in clk["coming_up"]
                         if c["kind"] in ("release", "fix", "rollover")][:5],
           "hours_ahead": hours,
           "best_ahead_by_class": best,
           "moving_more_than_usual_now": got["moving_now"],
           "quieter_than_usual_now": got["quiet_now"],
           "columns": ["symbol", "class", "market", "opens_in_minutes", "expected_ahead", "usual_ahead",
                       "today_vs_usual_same_hours", "trend", "next_hours", "so_far_vs_usual", "move_so_far"],
           "rows": [[r["symbol"], r["class"], r.get("market"), r.get("opens_in_minutes"),
                     (r.get("ahead") or {}).get("expected_ahead"),
                     (r.get("ahead") or {}).get("usual_ahead"), (r.get("ahead") or {}).get("today_vs_usual_same_hours"),
                     (r.get("ahead") or {}).get("trend"), (r.get("ahead") or {}).get("next_hours"),
                     r["so_far_vs_usual"], r["move_so_far_in_normal_hours"]] for r in rows],
           "still_measuring": len(got["still_measuring"]),
           "read": f"From the Trading Sessions module, over the next {hours} hours, by class. Every number is "
                   "against the instrument's OWN average hour. usual_ahead: what its next hours usually bring from "
                   "now, by hour of day and weekday (0 while its market is shut). today_vs_usual_same_hours: its last "
                   "closed hours against what those same hours usually bring (1.0 = an ordinary day for it). "
                   "expected_ahead: the usual moved halfway by today's pace. next_hours: hour by hour from now; "
                   "trend: heading into busier or quieter hours. so_far_vs_usual and move_so_far: the session so "
                   "far. market: open or closed now; opens_in_minutes: when a closed one opens. These say whether each instrument is in its own active time, not which market is the "
                   "better trade: one that moves alike every hour (crypto) sits near 1 by construction, one with "
                   "quiet nights (currency pairs, indices) reads high in its busy hours and low in its quiet ones."}
    _brief[key] = {"at": time.time(), "out": out}
    return out


def digest(user_id, symbols, account=None):
    """The smallest useful read for a goal's sitting: the session and, for its instruments,
    usual activity here and how they are doing so far."""
    names = [s for s in (symbols.split(",") if isinstance(symbols, str) else symbols or []) if s]
    clk = _clock()
    out = {"now": clk["label"]}
    if names:
        got = instruments(user_id, names[:8], "now", account, budget=12)
        out["columns"] = ["symbol", "market", "opens_in_minutes", "usual_activity_this_session", "so_far_vs_usual",
                          "expected_next_4h", "trend", "busiest_session"]
        out["rows"] = [[r["symbol"], r.get("market"), r.get("opens_in_minutes"), r["usual_activity"], r["so_far_vs_usual"],
                        (r.get("ahead") or {}).get("expected_ahead"), (r.get("ahead") or {}).get("trend"),
                        r["busiest_session"]] for r in got["rows"]]
    return out


def status():
    return {"profiles_cached": len(_prof), "recent_cached": len(_recent),
            "clock_offsets_hours": dict(_offset), "measuring_now": len(_filling)}
