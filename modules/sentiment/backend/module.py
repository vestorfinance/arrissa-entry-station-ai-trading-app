"""Myfxbook retail sentiment: where the crowd actually is, as a module."""
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE))

import sentiment as sent  # noqa: E402

router = APIRouter(prefix="/api/v1", tags=["sentiment"])


def _api_user(api_key: str):
    import trading_api
    return trading_api.api_user(api_key)


@router.get("/sentiment")
def sentiment_read(api_key: str = Query(...), symbol: str = Query(None),
                   category: str = Query(None), bias: str = Query(None),
                   min_positions: int = Query(0), max_age_seconds: int = Query(None)):
    """Retail long/short positioning, read straight from the database, this never
    triggers a fetch. A background fetcher refreshes the rows every 9.5 minutes,
    which is the most the source's daily quota allows.

    The freshness limit is the one that APPLIES: three refresh windows while the
    FX market is open, and the length of a weekend while it is shut.

    Symbols are forgiving: `gold`, `xauusd` and `XAU/USD` all resolve."""
    _api_user(api_key)
    limit = sent.max_age_for() if max_age_seconds is None else max_age_seconds
    try:
        return sent.query(symbol=symbol, category=category, bias=bias,
                          min_positions=min_positions, max_age_seconds=limit)
    except sent.Stale as e:
        raise HTTPException(503, str(e))


@router.get("/sentiment/symbols")
def sentiment_symbols(api_key: str = Query(...)):
    """The instruments we keep sentiment for, with their category."""
    _api_user(api_key)
    return {"symbols": sent.tracked(), "categories": list(sent.CATEGORIES)}


@router.get("/sentiment/status")
def sentiment_status(api_key: str = Query(...)):
    """Fetcher health: last overwrite, symbols held, last failure."""
    _api_user(api_key)
    return sent.status()


TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "symbol": {"type": "string", "description": "Instrument, e.g. gold, EURUSD. Omit for everything."},
        "category": {"type": "string", "description": "major|cross|metal|energy|crypto|index."},
        "bias": {"type": "string", "description": "Only symbols the crowd is long|short|mixed on."},
        "min_positions": {"type": "integer", "description": "Drop thinly-traded symbols."},
    },
    "required": [],
}


def _tool(args, **_kw):
    try:
        return sent.query(symbol=args.get("symbol"), category=args.get("category"),
                          bias=args.get("bias"),
                          min_positions=args.get("min_positions", 0))
    except sent.Stale as e:
        return {"error": str(e)}


def _node(text, context, ctx, nv):
    import analysis_agent as eng
    p = eng._params(ctx, nv, "retail long/short sentiment",
                    "Fields: symbol (optional, or 'any' for every instrument); category (major|cross|metal|energy|crypto|index, "
                    "optional); bias (long|short|mixed, optional); min_positions (int).",
                    text, context, {})
    try:
        res = sent.query(symbol=p.get("symbol"), category=p.get("category"),
                         bias=p.get("bias"), min_positions=int(p.get("min_positions") or 0))
    except sent.Stale as e:
        return {"error": str(e)}      # source is stale/broken → a real problem
    # Source is FRESH but this instrument simply has no retail sentiment (some
    # instruments never do). Mark it unavailable: NOT an error, so the analysis
    # omits sentiment entirely instead of penalising the instrument for lacking it.
    if isinstance(res, dict) and str(res.get("error", "")).startswith("no sentiment for"):
        return {"unavailable": True,
                "note": "No retail sentiment is tracked for this instrument (the source is "
                        "fresh: this instrument simply has none). Omit sentiment from the "
                        "analysis and do NOT penalise the instrument for it; treat it as if this "
                        "node were not in the flow."}
    return res


CATALOG = ("sentiment-volume: retail long/short positioning; values.text (e.g. 'gold crowd bias').\n")


def register(registry, module_id):
    registry.routes(router, module=module_id)
    registry.tool("sentiment",
                  "Retail long/short positioning (Myfxbook community outlook), the share of "
                  "retail traders long vs short an instrument. Often read as a contrarian signal. "
                  "Ask for one symbol ('gold', 'EURUSD'), a category "
                  "(major|cross|metal|energy|crypto|index), or everything.",
                  TOOL_SCHEMA, _tool, module=module_id)
    # The kind is `sentiment-volume` because that is what every saved flow calls
    # it; `sentiment` stays as the alias the AI builder tends to write.
    registry.node("sentiment-volume", "sentimentVolume", _node,
                  palette={"label": "Sentiment & Volume", "sub": "Read retail long/short positioning",
                           "icon": "Users", "tone": "sentiment", "model": True,
                           "args": [{"name": "text", "type": "text", "required": True}],
                           "api_keys": "symbol · category (major|cross|metal|energy|crypto|index) · bias (long|short|mixed) · min_positions",
                           "api_example": "symbol=any&min_positions=500     (symbol: any = all instruments)",
                           "api_doc": [{"key": "symbol", "values": ["any", "XAUUSD", "EURUSD"], "note": "any = every instrument"}, {"key": "category", "values": ["major", "cross", "metal", "energy", "crypto", "index"]}, {"key": "bias", "values": ["long", "short", "mixed"]}, {"key": "min_positions", "values": ["100", "500", "1000"]}]},
                  opinion=True, catalog=CATALOG, values=("text",), module=module_id)
    registry.node("sentiment", "sentimentVolume", _node, module=module_id)
    registry.worker("sentiment-fetcher", sent.start_fetcher,
                    stop=sent.stop_fetcher, module=module_id)
    registry.provider("sentiment", sent, module=module_id)
