"""
Trading Sessions, as a module. Free, and bundled with Community.

Which session it is, exactly (daylight saving included), what is scheduled, and for every
instrument both what is known about its sessions and what its own bars prove: how busy each
session usually is against its own normal hour, and whether it is moving as it usually does in
the session on now. Core never imports this: Continuum and the Autopilot ask the `sessions`
provider and tool through the registry, and work without it.
"""
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE))

import trading_sessions as ts  # noqa: E402

router = APIRouter(prefix="/api/v1", tags=["sessions"])


def _api_user(api_key: str):
    import trading_api
    return trading_api.api_user(api_key)


def _run(fn, *a, **k):
    try:
        return fn(*a, **k)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(502, f"Could not read the bars: {str(e)[:200]}")


@router.get("/sessions")
def sessions_now(api_key: str = Query(...), at: str = Query(None)):
    """Which session it is: open sessions, overlaps, next opens, exchanges, rollover, what is due."""
    _api_user(api_key)
    return _run(ts.clock, at)


@router.get("/sessions/schedule")
def sessions_schedule(api_key: str = Query(...), hours: int = Query(24)):
    """Every session, exchange, fix and usual release time in the next N hours (up to 168)."""
    _api_user(api_key)
    return _run(ts.schedule, hours)


@router.get("/sessions/known")
def sessions_known(api_key: str = Query(...), symbol: str = Query(...)):
    """What is known about when an instrument moves: no bars needed."""
    _api_user(api_key)
    return _run(ts.known, symbol)


@router.get("/sessions/instrument")
def sessions_instrument(api_key: str = Query(...), symbol: str = Query(...), days: int = Query(ts.DEFAULT_DAYS),
                        account: str = Query(None), hours: int = Query(None)):
    """One instrument: known behaviour, measured behaviour per session, how it moves now, and
    what its next `hours` usually bring."""
    row = _api_user(api_key)
    return _run(ts.instrument, row["user_id"], symbol, account, days, hours)


@router.get("/sessions/instruments")
def sessions_instruments(api_key: str = Query(...), session: str = Query("now"), symbols: str = Query(None),
                         days: int = Query(ts.DEFAULT_DAYS), account: str = Query(None),
                         limit: int = Query(None), hours: int = Query(None)):
    """Which instruments move in a session, which are moving as usual in it right now, and which
    have the most movement in their next `hours`."""
    row = _api_user(api_key)
    return _run(ts.instruments, row["user_id"], symbols, session, account, days, limit=limit, hours=hours)


@router.get("/sessions/status")
def sessions_status(api_key: str = Query(...)):
    _api_user(api_key)
    return ts.status()


TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "view": {"type": "string", "enum": ["now", "instrument", "instruments", "schedule", "known"],
                 "description": "now: which session it is and what is due. instrument: one symbol's known and "
                                "measured session behaviour and how it moves now. instruments: which move in a "
                                "session. schedule: the next hours. known: rules only, no bars."},
        "symbol": {"type": "string", "description": "For instrument or known, e.g. USDJPY, gold, US30."},
        "symbols": {"type": "string", "description": "For instruments: a comma list. Omit for the usual majors, "
                                                     "metals, oil, indices and coins."},
        "session": {"type": "string", "description": "For instruments: now (default), Sydney, Tokyo, London, "
                                                     "New York, an overlap such as 'London New York', Weekend."},
        "days": {"type": "integer", "description": "How many past days to measure, 5 to 60 (default 20)."},
        "hours": {"type": "integer", "description": "For schedule: how far ahead, up to 168. For instrument and "
                                                    "instruments: how many hours ahead to read (default 4, up to 24)."},
        "account": {"type": "string", "description": "Which account to read bars through (default: active)."},
    },
    "required": [],
}


def _compact_clock(c):
    return {"session": c["session"], "label": c["label"], "fx_open": c["fx_open"],
            "open": [{k: o[k] for k in ("name", "local_time", "phase", "opened_minutes_ago", "closes_in_minutes")}
                     for o in c["open"]],
            "overlaps": c["overlaps"], "next": c["next"], "rollover": c["rollover"],
            "exchanges_open": [f"{e['exchange']} ({e['state']})" for e in c["exchanges"]["open"]],
            "coming_up": [f"{x['what']} in {x['in_minutes']} min" for x in c["coming_up"]],
            "week": c["week"] or None}


def _tool(args, user_id=None, **_kw):
    args = args or {}
    view = str(args.get("view") or ("instrument" if args.get("symbol") else "now")).lower()
    try:
        if view == "schedule":
            return ts.schedule(args.get("hours") or 24)
        if view == "known":
            return ts.known(args.get("symbol") or "")
        if view == "instrument":
            out = ts.instrument(user_id, args.get("symbol"), args.get("account"), args.get("days"), args.get("hours"))
            prof = out.pop("proven")
            out.pop("sessions_table", None)
            out["proven"] = {"sessions": {b: {k: v for k, v in s.items() if k != "usual_range_after_hours"}
                                          for b, s in prof["sessions"].items()},
                             "ranking": prof["ranking"], "busiest_hours_utc": prof["busiest_hours_utc"],
                             "quietest_hours_utc": prof["quietest_hours_utc"], "weekdays": prof["weekdays"],
                             "normal_hour": prof["normal_hour"], "bars": prof["bars"]}
            return out
        if view == "instruments":
            out = ts.instruments(user_id, args.get("symbols"), args.get("session") or "now",
                                 args.get("account"), args.get("days"), budget=25, hours=args.get("hours"))
            out["rows"] = out["rows"][:25]
            return out
        if view == "digest":
            return ts.digest(user_id, args.get("symbols") or args.get("symbol") or "", args.get("account"))
        return _compact_clock(ts.clock(args.get("at")))
    except ValueError as e:
        return {"error": str(e)}
    except Exception as e:
        return {"error": f"Could not read the bars: {str(e)[:200]}"}


def _node(text, context, ctx, nv):
    import analysis_agent as eng
    p = eng._params(ctx, nv, "Trading Sessions",
                    "Fields: view (now | instrument | instruments | schedule | known); symbol (for instrument or "
                    "known); symbols (comma list, for instruments); session (now, Sydney, Tokyo, London, New York, "
                    "an overlap, Weekend); days (5 to 60); hours (for schedule, or the hours ahead for instrument(s)).",
                    text, context, {"view": "now"})
    return _tool(p, user_id=(ctx or {}).get("user_id"))


CATALOG = ("sessions: trading sessions; which session it is, what is scheduled, and how an instrument "
           "behaves in each session (known and measured); values.text (e.g. 'is USDJPY moving as usual this "
           "session', 'which instruments move in London').\n")

NOTE = ("Trading Sessions is installed: the `sessions` tool says exactly which session it is (daylight saving "
        "included), what is due, and for any instrument how it usually behaves in each session, known and "
        "measured from its own bars against its own normal hour, and whether it is moving as usual in the "
        "session on now. Use it before calling a market quiet or busy, and to say which instruments move in a "
        "session.")


def register(registry, module_id):
    registry.routes(router, module=module_id)
    registry.tool("sessions",
                  "Trading sessions: which session it is right now, what opens, closes or is released next, and for "
                  "any instrument its known session behaviour plus what its own bars prove (how busy each session "
                  "usually is against its own normal hour) and whether it is moving as usual in this session so far. "
                  "Also ranks which instruments move in a session.",
                  TOOL_SCHEMA, _tool, module=module_id)
    registry.node("sessions", "sessions", _node,
                  palette={"label": "Trading Sessions", "sub": "Session clock, and how instruments behave in each session",
                           "icon": "Clock", "tone": "time", "model": True,
                           "args": [{"name": "text", "type": "text", "required": True}],
                           "api_keys": "view · symbol · symbols · session · days · hours",
                           "api_example": "view=instrument&symbol=USDJPY",
                           "api_doc": [{"key": "view", "values": ["now", "instrument", "instruments", "schedule", "known"]},
                                       {"key": "symbol", "values": ["USDJPY", "XAUUSD", "US30"]},
                                       {"key": "session", "values": ["now", "London", "New York", "London New York"]},
                                       {"key": "days", "values": ["10", "20", "40"]}]},
                  catalog=CATALOG, values=("text",), module=module_id)
    registry.provider("sessions", ts, module=module_id)
    registry.system_note(NOTE, module=module_id)
