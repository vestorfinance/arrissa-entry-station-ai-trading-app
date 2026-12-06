"""
Fed Watch: CME rate-cut probabilities, as a module.

Free, and bundled with Community: the Docker image carries it and it loads
enabled. Identical in shape to the economic-calendar module.
"""
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE))

import fed  # noqa: E402

router = APIRouter(prefix="/api/v1", tags=["fedwatch"])


def _api_user(api_key: str):
    import trading_api
    return trading_api.api_user(api_key)


@router.get("/fedwatch")
def fedwatch(api_key: str = Query(...), at: str = Query(None), date: str = Query(None),
             time: str = Query(None), window_minutes: int = Query(0),
             max_age_seconds: int = Query(None)):
    """Current rate-cut odds, or the snapshot nearest a past moment."""
    _api_user(api_key)
    when = fed.parse_when(at, date, time)
    try:
        if when:
            return fed.at(when, window_minutes=window_minutes)
        return fed.latest(max_age_seconds=fed.MAX_AGE_S if max_age_seconds is None
                          else max_age_seconds)
    except fed.Stale as e:
        raise HTTPException(503, str(e))


@router.get("/fedwatch/history")
def fedwatch_history(api_key: str = Query(...), minutes: int = Query(0),
                     hours: int = Query(0), days: int = Query(0), limit: int = Query(fed.DEFAULT_HISTORY_LIMIT),
                     range: str = Query(None)):
    """How the odds have moved."""
    _api_user(api_key)
    return fed.history(minutes=minutes, hours=hours, days=days, limit=limit, range=range)


@router.get("/fedwatch/status")
def fedwatch_status(api_key: str = Query(...)):
    """Is the fetcher still working?"""
    _api_user(api_key)
    return fed.status()


TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "at": {"type": "string", "description": "A past moment, e.g. '2026-08-01T14:00Z'. Omit for the latest."},
        "history_hours": {"type": "integer", "description": "Instead, return how the odds moved over N hours."},
    },
    "required": [],
}


def _tool(args, **_kw):
    if args.get("history_hours"):
        return fed.history(hours=int(args["history_hours"]))
    when = fed.parse_when(args.get("at"))
    try:
        return fed.at(when) if when else fed.latest()
    except fed.Stale as e:
        return {"error": str(e)}


def _node(text, context, ctx, nv):
    import analysis_agent as eng
    p = eng._params(ctx, nv, "CME FedWatch rate probabilities",
                    "Fields: at (a past moment, optional); history_hours (int, optional).",
                    text, context, {})
    return _tool(p)


CATALOG = ("fed-watch: CME Fed rate-cut odds; values.text (e.g. 'current rate-cut "
           "probabilities').\n")


def register(registry, module_id):
    registry.routes(router, module=module_id)
    registry.tool("fedwatch",
                  "CME FedWatch rate-cut probabilities, the market's own odds on the next Fed "
                  "decision, and how they have moved. The macro backdrop for gold, indices and "
                  "every USD pair.",
                  TOOL_SCHEMA, _tool, module=module_id)
    registry.node("fed-watch", "fedWatch", _node,
                  palette={"label": "Fed Watch Tool", "sub": "Interact with the Fed Watch Tool",
                           "icon": "Landmark", "tone": "fed", "model": True,
                           "args": [{"name": "text", "type": "text", "required": True}],
                           "api_keys": "at (a past moment) · history_hours",
                           "api_example": "history_hours=48",
                           "api_doc": [{"key": "at", "values": ["2026-08-01T14:00:00Z"], "note": "a past moment"}, {"key": "history_hours", "values": ["24", "48", "168"]}]},
                  opinion=True, catalog=CATALOG, values=("text",), module=module_id)
    registry.worker("fedwatch-fetcher", fed.start_fetcher,
                    stop=fed.stop_fetcher, module=module_id)
    registry.provider("fedwatch", fed, module=module_id)
