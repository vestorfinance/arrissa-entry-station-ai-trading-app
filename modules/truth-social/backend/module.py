"""Truth Social: market-moving political posts, as a module."""
import sys
from pathlib import Path

from fastapi import APIRouter, Query

_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE))

import truth  # noqa: E402

router = APIRouter(prefix="/api/v1", tags=["truth"])


def _api_user(api_key: str):
    import trading_api
    return trading_api.api_user(api_key)


@router.get("/truth/posts")
def truth_posts(api_key: str = Query(...), user: str = Query("trump"),
                minutes: int = Query(0), hours: int = Query(0), days: int = Query(0),
                range: str = Query(None), limit: int = Query(100), impact: str = Query(None)):
    """Recent posts by a user in a time window. Watched users come from the DB;
    any other is fetched on demand. `impact=high` returns only market-moving
    posts, each carrying its `impact` and `impact_reason`."""
    _api_user(api_key)
    return truth.query(user, minutes=minutes, hours=hours, days=days, range=range,
                       limit=limit, impact=impact)


@router.get("/truth/classify")
def truth_classify(api_key: str = Query(...), max_posts: int = Query(400)):
    """Label every post still unlabelled, however old.

    The ongoing gate only looks at the last 24 hours, which is right for new
    posts and useless for a backlog: anything that went unlabelled while a
    provider was refusing calls is, by the time anyone notices, already older
    than that window. This one has no window."""
    _api_user(api_key)
    return truth.classify_backlog(max_posts=max_posts)


@router.get("/truth/classify-status")
def truth_classify_status(api_key: str = Query(...)):
    """What the classifier is running on, and how much is still unlabelled."""
    _api_user(api_key)
    return truth.classify_status()


@router.get("/truth/users")
def truth_users(api_key: str = Query(...)):
    _api_user(api_key)
    return {"users": truth.list_users()}


@router.get("/truth/watch")
def truth_watch(api_key: str = Query(...), user: str = Query(...)):
    """Start continuously listening to a user's posts."""
    _api_user(api_key)
    return truth.watch(user)


@router.get("/truth/unwatch")
def truth_unwatch(api_key: str = Query(...), user: str = Query(...)):
    _api_user(api_key)
    return truth.unwatch(user)


TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "user": {"type": "string", "description": "Handle or name; defaults to Trump."},
        "hours": {"type": "integer", "description": "The last N hours."},
        "days": {"type": "integer", "description": "The last N days."},
        "range": {"type": "string", "description": "today | yesterday | this_week | month."},
        "limit": {"type": "integer"},
        "impact": {"type": "string", "description": "'high' for market-moving posts only, 'low' for the rest, 'unclassified' for posts no model could label yet."},
    },
    "required": [],
}


def _tool(args, **_kw):
    return truth.query(args.get("user") or "trump", minutes=args.get("minutes", 0),
                       hours=args.get("hours", 0), days=args.get("days", 0),
                       range=args.get("range"), limit=args.get("limit", 100),
                       impact=args.get("impact"))


def _latest(rows, key):
    """The newest item, and everything else published at the same instant.

    Two posts a second apart are one thought finished; taking only the newer one
    hands the flow half a statement. So this returns a GROUP: whatever shares
    the newest timestamp, however many that is."""
    stamped = [r for r in rows if r.get(key)]
    if not stamped:
        return []
    newest = max(str(r[key]) for r in stamped)
    return [r for r in stamped if str(r[key]) == newest]


def _node(text, context, ctx, nv):
    import analysis_agent as eng
    p = eng._params(ctx, nv, "Truth Social posts",
                    "Fields: user (default trump); hours (int); days (int); range "
                    "(today|yesterday|this_week); limit (int); impact ('high' for "
                    "market-moving only). ALSO: latest (true for ONLY the most recent "
                    "market-moving post, and anything posted at the same moment).",
                    text, context, {"user": "trump", "hours": 24, "impact": "high"})

    if str(p.get("latest") or "").lower() in ("1", "true", "yes"):
        # A wide net, then the newest catch. The default 24h window is about
        # "what has been said today"; "the latest" is a different question and
        # must not answer "nothing" just because he was quiet yesterday.
        q = dict(p)
        q.pop("latest", None)
        q.setdefault("impact", "high")     # latest MARKET-MOVING post, as asked
        q["hours"] = 0
        q["days"] = int(p.get("days") or 14)
        q["limit"] = 200
        res = _tool(q)
        if not isinstance(res, dict) or res.get("error"):
            return res
        posts = _latest(res.get("posts") or [], "datetime")
        return {**res, "posts": posts, "count": len(posts), "latest": True,
                "at": posts[0]["datetime"] if posts else None}
    return _tool(p)


CATALOG = ("truth-social: market-moving political posts; values.text (e.g. 'tariff / Fed / "
           "oil posts').\n")


def register(registry, module_id):
    registry.routes(router, module=module_id)
    registry.tool("truth_posts",
                  "Truth Social posts by a user (Trump by default), impact-scored. Set impact=high "
                  "for market-moving posts only, tariffs, the Fed, oil, geopolitics, each with "
                  "the reason it was labelled that way.",
                  TOOL_SCHEMA, _tool, module=module_id)
    registry.node("truth-social", "truthSocial", _node,
                  palette={"label": "Truth Social", "sub": "Interact with the Truth Social API",
                           "icon": "Megaphone", "tone": "truth", "model": True,
                           "args": [{"name": "text", "type": "text", "required": True}],
                           "api_keys": "latest · user (default trump) · hours · days · range (today|yesterday|this_week) · limit · impact (high|low|unclassified)",
                           "api_example": "user=trump&impact=high&hours=24",
                           "api_doc": [{"key": "latest", "values": ["true"],
                                        "note": "only the most recent market-moving post, plus any posted at the same moment"},
                                       {"key": "user", "values": ["trump"]}, {"key": "impact", "values": ["high", "low", "unclassified"], "note": "market-moving only"}, {"key": "hours", "values": ["6", "24"]}, {"key": "days", "values": ["1", "7"]}, {"key": "range", "values": ["today", "yesterday", "this_week"]}, {"key": "limit", "values": ["10", "50"]}]},
                  opinion=True, catalog=CATALOG, values=("text",), module=module_id)
    registry.worker("truth-listener", truth.start_listener,
                    stop=truth.stop_fetcher, module=module_id)
    registry.provider("truth", truth, module=module_id)
