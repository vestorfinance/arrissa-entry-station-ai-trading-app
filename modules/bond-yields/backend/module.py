"""Government bond yields: the rate differential behind an FX pair, as a module."""
import sys
from pathlib import Path

from fastapi import APIRouter, HTTPException, Query

_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE))

import bonds  # noqa: E402

router = APIRouter(prefix="/api/v1", tags=["bonds"])


def _api_user(api_key: str):
    import trading_api
    return trading_api.api_user(api_key)


@router.get("/bonds")
def bond_yields(api_key: str = Query(...), symbol: str = Query(None),
                currency: str = Query(None), tenor: str = Query(None),
                kind: str = Query(None), lookback: int = Query(30),
                max_age_seconds: int = Query(None)):
    """Yields, or only those that move a given instrument."""
    _api_user(api_key)
    try:
        res = bonds.query(symbol=symbol, currency=currency, tenor=tenor, kind=kind,
                          lookback=lookback, max_age_seconds=max_age_seconds)
    except bonds.Stale as e:
        raise HTTPException(503, str(e))
    if res.get("error"):
        raise HTTPException(400, res["error"])
    return res


# `/bonds/symbols` was the original path and is still documented in the wild, so
# it keeps working. Renaming a public endpoint during an internal refactor is not
# a change anyone asked for.
@router.get("/bonds/tracked")
@router.get("/bonds/symbols")
def bonds_tracked(api_key: str = Query(...)):
    """Which yields are held, and what each one moves."""
    _api_user(api_key)
    return {"yields": bonds.tracked()}


@router.get("/bonds/status")
def bonds_status(api_key: str = Query(...)):
    """Fetcher health, and whether the market is open for it to change."""
    _api_user(api_key)
    return bonds.status()


TOOL_SCHEMA = {
    "type": "object",
    "properties": {
        "symbol": {"type": "string", "description": "Instrument to get the yields that drive it, e.g. GBPUSD, gold, nasdaq."},
        "currency": {"type": "string", "description": "Filter by the yield's own currency, e.g. USD,GBP."},
        "tenor": {"type": "string", "description": "Maturity, e.g. 10Y or 2Y,10Y."},
        "kind": {"type": "string", "description": "govbond or future."},
        "lookback": {"type": "integer", "description": "Recent bars per yield (1–30)."},
    },
    "required": [],
}


def _tool(args, **_kw):
    try:
        return bonds.query(symbol=args.get("symbol"), currency=args.get("currency"),
                           tenor=args.get("tenor"), kind=args.get("kind"),
                           lookback=int(args.get("lookback") or 30))
    except bonds.Stale as e:
        return {"error": str(e)}


def _node(text, context, ctx, nv):
    import analysis_agent as eng
    p = eng._params(ctx, nv, "government bond yields",
                    "Fields: symbol (instrument whose driving yields to read, or 'any'); currency "
                    "(e.g. USD,GBP); tenor (e.g. 10Y); kind (govbond|future); lookback (1-30).",
                    text, context, {})
    res = _tool(p)
    if isinstance(res, dict) and str(res.get("error", "")).startswith("no sovereign yields"):
        return {"unavailable": True,
                "note": "No government yield drives this instrument (the source is fresh, this "
                        "instrument simply isn't yield-driven). Omit bond yields from the analysis."}
    return res


CATALOG = ("bond-yields: government yields that move a symbol; values.text (e.g. 'US & UK "
           "yields for GBPUSD').\n")


def register(registry, module_id):
    registry.routes(router, module=module_id)
    registry.tool("bond_yields",
                  "Government bond yields: US treasuries, gilts, bunds, JGBs and more. Give a "
                  "symbol and you get only the yields that MOVE it: an FX pair returns both legs' "
                  "sovereign yields (the rate differential), a metal returns US real-yield proxies, "
                  "an index its home yields. Crypto and oil take the US curve.",
                  TOOL_SCHEMA, _tool, module=module_id)
    registry.node("bond-yields", "bondYields", _node,
                  palette={"label": "Bond Yields", "sub": "Read government yields that move a symbol",
                           "icon": "Percent", "tone": "bonds", "model": True,
                           "args": [{"name": "text", "type": "text", "required": True}],
                           "api_keys": "symbol · currency (USD,GBP) · tenor (10Y) · kind (govbond|future) · lookback (1-30)",
                           "api_example": "currency=any&tenor=10Y&lookback=5     (currency: any = all)",
                           "api_doc": [{"key": "symbol", "values": ["any", "EURUSD", "USDJPY"], "note": "reads the yields that drive it; any = every currency"}, {"key": "currency", "values": ["any", "USD", "GBP", "USD,GBP"]}, {"key": "tenor", "values": ["2Y", "10Y", "30Y"]}, {"key": "kind", "values": ["govbond", "future"]}, {"key": "lookback", "values": ["1", "5", "30"], "note": "days, 1-30"}]},
                  opinion=True, catalog=CATALOG, values=("text",), module=module_id)
    registry.worker("bond-yields-fetcher", bonds.start_fetcher,
                    stop=bonds.stop_fetcher, module=module_id)
    registry.provider("bonds", bonds, module=module_id)
