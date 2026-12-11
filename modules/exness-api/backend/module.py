"""
Exness Official API, as a module: Exness accounts over Exness's own Trader API.

Two layers, kept apart on purpose:

* `exness_trader_api/` is the gateway: signing, the REST client, the two
  WebSocket streams, HMR, the Exness sign-in and its MCP reader. It imports
  nothing from this app. Copy that one directory into any other project.
* the `exapi_*` files are the glue to this app: storage, the live hub, the
  canonical trader adapter, the sign-in and key flows, and the routes below.

What core is allowed to know is the `Provider`, exactly as for MT5: give me a
Trader, tell me which accounts this user has, tell me whether an exception was
a refusal. Everything else is behind `/api/exness-api/*`.
"""
import sys
from pathlib import Path
from urllib.parse import urlencode

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from pydantic import BaseModel

_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE))

import db    # noqa: E402  (core)
from deps import current_user  # noqa: E402  (core owns authentication)

import exapi_link   # noqa: E402
import exapi_store  # noqa: E402
import exapi_trader  # noqa: E402
from exapi_hub import HUB  # noqa: E402

router = APIRouter(tags=["exness-api"])
BROKER_ID = "exness-api"


# ══ the broker provider ════════════════════════════════════════════════════════
class Provider:
    id = BROKER_ID
    name = "Exness Official API"
    logo = "exness.png"

    @staticmethod
    def Trader(account, user_id=None):
        return exapi_trader.ExnessApiTrader(str(account), user_id)

    @staticmethod
    def has_connection(user_id) -> bool:
        return bool(exapi_store.working_accounts(user_id))

    @staticmethod
    def owns_account(user_id, account) -> bool:
        """Definitive: ours only if stored here WITH a key. An account the sign-in
        listed but that has no key cannot be used, so it is not claimed."""
        with db.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM exapi_accounts WHERE user_id = %s AND account = %s "
                "AND key_id IS NOT NULL AND status <> 'needs_key'",
                (user_id, str(account))).fetchone() is not None

    @staticmethod
    def login_accounts(user_id=None):
        return exapi_store.working_accounts(user_id) if user_id is not None else []

    @staticmethod
    def accounts_view(user_id) -> dict:
        return exapi_link.accounts_view(user_id)

    @staticmethod
    def is_refusal(exc) -> bool:
        return isinstance(exc, exapi_trader.TradeRefused) and exc.code in (5008,)


# ══ the Connections page entry ═════════════════════════════════════════════════
CONNECTION = {
    "kind": "exness-api",
    "name": "Exness Official API",
    "group": "broker",
    "tone": "amber",
    "logo": "/api/modules/exness-api/asset/exness.png",
    "mark": "EX",
    "managed_by": {"connect": "/api/exness-api/connect",
                   "status": "/api/exness-api/connection",
                   "disconnect": "/api/exness-api/disconnect"},
    "blurb": "Exness's own Trader API: trade, stream prices and read history with an API "
             "key. Sign in with Exness on the Accounts page to list every account.",
    "docs": "https://www.exness-api.com/authentication/api-key-and-host-setup",
    "docs_label": "Get an API key",
    "fields": [
        {"key": "account", "label": "Account number", "required": True,
         "placeholder": "e.g. 12345678",
         "hint": "A Trading (full access) key covers exactly one account."},
        {"key": "api_key", "label": "API key", "required": True,
         "placeholder": "From Key Management in the Exness Personal Area"},
        {"key": "private_key", "label": "Private key", "secret": True, "required": True,
         "hint": "Shown once by Exness when the key is created. Stored encrypted and "
                 "never shown again."},
        {"key": "gateway", "label": "Gateway host", "required": True,
         "placeholder": "The https host in Key Management's DNS widget"},
        {"key": "access", "label": "Key access", "type": "toggle", "default": "full",
         "options": [{"value": "full", "label": "Trading (full access)"},
                     {"value": "read", "label": "Read-only"}]},
    ],
}


# ══ bodies ═════════════════════════════════════════════════════════════════════
class ConnectBody(BaseModel):
    api_key: str
    private_key: str
    gateway: str
    account: str
    access: str | bool = "full"
    label: str | None = None


class AccountBody(BaseModel):
    account: str | None = None


class StartBody(BaseModel):
    return_to: str | None = "/accounts"


# ══ routes ═════════════════════════════════════════════════════════════════════
@router.get("/api/exness-api/connection")
def connection(user: dict = Depends(current_user)):
    view = exapi_link.accounts_view(user["id"])
    n = len(view["accounts"])
    view["exness_email"] = f"{n} account{'s' if n != 1 else ''}" if n else None
    return view


@router.post("/api/exness-api/connect")
def connect(body: ConnectBody, user: dict = Depends(current_user)):
    access = body.access
    if isinstance(access, bool):
        access = "read" if access else "full"
    try:
        return exapi_link.connect_key(user["id"], body.api_key, body.private_key, body.gateway,
                                      body.account, access, body.label)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/api/exness-api/verify")
def verify(body: AccountBody, user: dict = Depends(current_user)):
    if not body.account:
        raise HTTPException(400, "Which account?")
    return exapi_link.verify(user["id"], body.account)


@router.post("/api/exness-api/disconnect")
def disconnect(body: AccountBody, user: dict = Depends(current_user)):
    """One account, or (no account named, the Connections card) everything: the
    sign-in, every key and every account."""
    uid = user["id"]
    if body.account:
        return exapi_link.remove(uid, body.account)
    removed = []
    for a in exapi_store.accounts(uid):
        exapi_link.remove(uid, a["account"])
        removed.append(a["account"])
    for k in exapi_store.keys(uid):
        exapi_store.delete_key(uid, k["id"])
    exapi_link.unlink(uid)
    HUB.close_user(uid)
    return {"ok": True, "removed": removed}


@router.delete("/api/exness-api/keys/{key_id}")
def delete_key(key_id: str, user: dict = Depends(current_user)):
    accts = exapi_store.delete_key(user["id"], key_id)
    for a in accts:
        HUB.close_account(user["id"], a)
    return {"ok": True, "accounts": accts}


@router.post("/api/exness-api/oauth/start")
def oauth_start(body: StartBody, request: Request, user: dict = Depends(current_user)):
    try:
        return exapi_link.start(user["id"], request, body.return_to or "/accounts")
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(502, f"Could not start the Exness sign-in: {str(e)[:200]}")


@router.get("/api/exness-api/oauth/callback")
def oauth_callback(code: str | None = None, state: str | None = None, error: str | None = None):
    """Where Exness sends the browser back. No app session here (it is a redirect
    from Exness): the pending `state` row is what says whose sign-in this is."""
    path, (kind, text) = exapi_link.callback(code, state, error)
    sep = "&" if "?" in path else "?"
    return RedirectResponse(f"{path}{sep}{urlencode({'exness_api': kind, 'msg': text})}",
                            status_code=302)


@router.post("/api/exness-api/sync")
def sync_now(user: dict = Depends(current_user)):
    try:
        return exapi_link.sync(user["id"])
    except PermissionError as e:
        raise HTTPException(409, str(e))
    except Exception as e:
        raise HTTPException(502, str(e)[:300])


@router.post("/api/exness-api/unlink")
def unlink(user: dict = Depends(current_user)):
    return exapi_link.unlink(user["id"])


@router.get("/api/exness-api/hmr")
def hmr_status(symbol: str | None = None, account: str | None = None,
               user: dict = Depends(current_user)):
    t = _trader_for(user["id"], account)
    return t.hmr_status(symbol)


@router.get("/api/admin/exness-api/sessions")
def admin_sessions(user: dict = Depends(current_user)):
    import admin_api
    if not admin_api._is_admin(user["email"]):
        raise HTTPException(403, "Owners only.")
    return {"sessions": HUB.sessions_view()}


def _trader_for(user_id, account=None):
    """The user's active account when it is on this API, else their first one here."""
    if account is None:
        with db.connect() as conn:
            row = conn.execute("SELECT active_account, active_broker FROM exness_settings "
                               "WHERE user_id = %s", (user_id,)).fetchone()
        if row and row["active_broker"] == BROKER_ID and row["active_account"]:
            account = row["active_account"]
        else:
            mine = exapi_store.working_accounts(user_id)
            if not mine:
                import brokers
                raise brokers.NoAccount("No Exness Official API account is connected.")
            account = mine[0]
    return exapi_trader.ExnessApiTrader(str(account), user_id)


# ══ HMR for the agent, and for the HMR module when it is installed ═════════════
HMR_SCHEMA = {
    "type": "object",
    "properties": {
        "symbol": {"type": "string",
                   "description": "Instrument, e.g. gold, XAUUSD, EURUSD. Omit for every window "
                                  "running now or starting soon."},
    },
    "required": [],
}


def _hmr_tool(args, user_id=None, **_kw):
    sym = args.get("symbol")
    try:
        t = _trader_for(user_id)
        if sym:
            try:
                import agent
                sym = agent._resolve_symbol(t, sym)
            except Exception:
                pass
        return t.hmr_status(sym)
    except Exception as e:
        return {"error": str(e)}


class HmrFeed:
    """The HMR periods this module's live account streams have received, in the
    HMR module's own `save()` shape, so that module can use them when it runs."""

    @staticmethod
    def fetch():
        import zlib
        from exness_trader_api import hmr as H
        periods = HUB.hmr_periods()
        if not periods:
            return None
        out = []
        for p in periods:
            w = H.window(p)
            if not w:
                continue
            pid = str(p.get("period_id"))
            out.append({"id": int(pid) if pid.isdigit() else zlib.crc32(pid.encode()) & 0x7FFFFFFF,
                        "start": int(w[0]), "end": int(w[1]), "is_flexible": False,
                        "leverage": H.leverage_of(p), "symbols": list(p.get("instruments") or [])})
        return {"hmr_periods": out, "hmr_status": "exness-trader-api", "in_experiment": False} \
            if out else None


SYSTEM_NOTE = ("On an Exness Official API account, margin and lot sizing already apply any HMR "
               "leverage cap in force. Call exness_hmr for an instrument before opening or sizing "
               "a trade on it, and tell the user when leverage is capped or a window starts soon.")


# ══ registration ═══════════════════════════════════════════════════════════════
def register(registry, module_id):
    registry.routes(router, module=module_id)
    registry.connection_type(CONNECTION, module=module_id)
    registry.provider("broker:exness-api", Provider, module=module_id)
    registry.provider("hmr:feed", HmrFeed, module=module_id)
    registry.tool("exness_hmr",
                  "Exness HIGH MARGIN REQUIREMENTS for the user's Exness Official API account, "
                  "live from Exness: is leverage capped on this instrument right now "
                  "(`in_hmr`, `leverage_cap`), when it lifts (`lifts_at`), and when the next "
                  "window starts (`next_at`). Omit `symbol` for all running and upcoming windows.",
                  HMR_SCHEMA, _hmr_tool, module=module_id)
    registry.system_note(SYSTEM_NOTE, module=module_id)
    registry.worker("exness-api-sync", exapi_link.start_worker, stop=exapi_link.stop_worker,
                    module=module_id)
