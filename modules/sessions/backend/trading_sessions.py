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
from datetime import datetime, timezone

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
        "does). Measured on hourly bars over the past `days`; times are UTC.")


def clock(at=None):
    t = None
    if at:
        try:
            t = datetime.fromisoformat(str(at).replace("Z", "+00:00"))
        except ValueError:
            raise ValueError("`at` must be an ISO time, e.g. 2026-12-18T14:00Z")
    return E.clock(t)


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


def instrument(user_id, symbol, account=None, days=DEFAULT_DAYS):
    """Everything about one instrument and sessions: known behaviour, measured behaviour and how
    it is moving in the session on now."""
    if not str(symbol or "").strip():
        raise ValueError("`symbol` is required, e.g. USDJPY")
    days = _days(days)
    with _as(user_id):
        e = _profile(user_id, symbol, account, days)
        state = E.now_state(_recent_bars(user_id, symbol, account), e["prof"])
    cls = _class(e["symbol"])
    clk = E.clock()
    return {"symbol": e["symbol"], "account": e["account"], "class": cls, "days": days,
            "session_now": clk["session"], "clock": clk["label"],
            "known": E.known(e["symbol"], cls),
            "proven": {k: v for k, v in e["prof"].items()},
            "sessions_table": _table(e["prof"]),
            "now": state, "read": READ}


def _resolve_session(session):
    clk = E.clock()
    want = E.parse_session(session)
    if want in (None,):
        raise ValueError(f"unknown session {session!r}: use now, Sydney, Tokyo, London, New York, "
                         "an overlap (e.g. 'London New York'), Weekend or Off hours")
    return clk, (clk["session"] if want in ("now", "all") else want)


def instruments(user_id, symbols=None, session="now", account=None, days=DEFAULT_DAYS, budget=BUDGET_S,
                limit=None):
    """Which instruments move in a session: each one's usual activity there (measured) and, when
    that session is on now, how it is moving so far against its usual by this point."""
    days = _days(days)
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
                st = E.now_state(_recent_bars(user_id, used, account), e["prof"]) if live else None
            except Exception:
                st = None
            rows.append(E.row(e["symbol"], _class(e["symbol"]), e["prof"], st, bucket))
    if waiting:
        _fill_later(user_id, waiting, account, days)
    rows.sort(key=lambda r: (r["usual_activity"] is not None, r["usual_activity"] or 0), reverse=True)
    moving = sorted((r for r in rows if r.get("so_far_vs_usual") is not None),
                    key=lambda r: r["so_far_vs_usual"], reverse=True)
    return {"session": bucket, "on_now": live, "clock": clk["label"], "days": days,
            "expected_movers": [r["symbol"] for r in rows[:8] if (r["usual_activity"] or 0) > 1],
            "moving_now": [r["symbol"] for r in moving[:8] if r["so_far_vs_usual"] > 1],
            "quiet_now": [r["symbol"] for r in moving[::-1][:5] if r["so_far_vs_usual"] < 0.85],
            "rows": rows[:int(limit)] if limit else rows, "count": len(rows),
            "still_measuring": waiting, "not_read": missing, "read": READ}


def schedule(hours=24):
    return {"items": E.schedule(None, hours), "read": "Typical times in UTC, each kept in its own local time. "
            "Exchange holidays are not included; the Economic Calendar has the actual events."}


def desk_brief(user_id, account, symbols, days=DEFAULT_DAYS):
    """For a desk that chooses what to trade (Continuum): the session on now, which of its
    instruments usually move in it, and which are moving as they usually do so far. Compact."""
    names = tuple(sorted({str(s) for s in symbols or [] if s}))
    key = (str(user_id or ""), str(account or ""), names)
    hit = _brief.get(key)
    if hit and time.time() - hit["at"] < BRIEF_TTL_S:
        return hit["out"]
    got = instruments(user_id, list(names) or None, "now", account, days, budget=25)
    clk = E.clock()
    out = {"session": got["session"], "now": clk["label"],
           "open": [{"name": o["name"], "phase": o["phase"], "closes_in_minutes": o["closes_in_minutes"]}
                    for o in clk["open"]],
           "next": [{"name": n["name"], "in_minutes": n["in_minutes"]} for n in clk["next"][:2]],
           "coming_up": [f"{c['what']} in {c['in_minutes']} min" for c in clk["coming_up"]
                         if c["kind"] in ("release", "fix", "rollover")][:5],
           "usually_move_in_this_session": got["expected_movers"],
           "moving_more_than_usual_now": got["moving_now"],
           "quieter_than_usual_now": got["quiet_now"],
           "columns": ["symbol", "class", "usual_activity_this_session", "so_far_vs_usual", "move_so_far", "busiest_session"],
           "rows": [[r["symbol"], r["class"], r["usual_activity"], r["so_far_vs_usual"],
                     r["move_so_far_in_normal_hours"], r["busiest_session"]] for r in got["rows"]],
           "still_measuring": len(got["still_measuring"]),
           "read": "From the Trading Sessions module. usual_activity_this_session: how busy the instrument's hours "
                   "in this session usually are against its own average hour (above 1 = this is one of its active "
                   "sessions). so_far_vs_usual: its range since the session began against its usual range by the "
                   "same point (1.0 = moving as it usually does). move_so_far: net move in its own typical hours. "
                   "A market quiet in a session where it is usually quiet is normal; one quiet where it is usually "
                   "busy is not moving properly."}
    _brief[key] = {"at": time.time(), "out": out}
    return out


def digest(user_id, symbols, account=None):
    """The smallest useful read for a goal's sitting: the session and, for its instruments,
    usual activity here and how they are doing so far."""
    names = [s for s in (symbols.split(",") if isinstance(symbols, str) else symbols or []) if s]
    clk = E.clock()
    out = {"now": clk["label"]}
    if names:
        got = instruments(user_id, names[:8], "now", account, budget=12)
        out["columns"] = ["symbol", "usual_activity_this_session", "so_far_vs_usual", "busiest_session"]
        out["rows"] = [[r["symbol"], r["usual_activity"], r["so_far_vs_usual"], r["busiest_session"]]
                       for r in got["rows"]]
    return out


def status():
    return {"profiles_cached": len(_prof), "recent_cached": len(_recent),
            "clock_offsets_hours": dict(_offset), "measuring_now": len(_filling)}
