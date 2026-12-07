"""
Exness MT5 Gateway, as a module: Exness accounts over the MT5 web-terminal protocol.

One WebSocket, an AES handshake, a login. No browser, no Xvfb, no warm profile, no
reCAPTCHA, and ~2 MB per session instead of ~500 MB per headed-Edge login.

The protocol speaks to any MT5 broker, but THIS module reaches Exness only. Every
other broker, and importing one from its web terminal's .har, is the paid MT5
Gateway module (`mt5-gateway`), which plugs in through the registry
(`metatrader:any-broker`) and reaches the catalogue through `metatrader:catalog`.
Nothing that adds or imports a broker lives here, so this module cannot be
turned into the paid one by calling a route it happens to carry.

What core is allowed to know is, as always, the `Provider`: give me a Trader,
tell me which accounts this user has, tell me whether an exception was a refusal.
Everything else is behind `/api/metatrader/*`.

There is deliberately **no signup hook pair** here. Exness's `signup_precheck` /
`signup_attach` carry the partnership affiliation gate, which is a business rule
about Exness referrals rather than anything to do with MT5, see
METATRADERPLAN.MD §9.
"""
import sys
from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE))

import db    # noqa: E402  (core)
from deps import current_user  # noqa: E402  (core owns authentication)

import mt_connect  # noqa: E402
import mt_store    # noqa: E402
import mt_trader   # noqa: E402
from mt_hub import HUB  # noqa: E402

router = APIRouter(tags=["metatrader"])



# ══ the broker provider ════════════════════════════════════════════════════════
class Provider:
    """What core is allowed to know about the MetaTrader Gateway."""

    id = "metatrader"
    name = "Exness MT5 Gateway"
    # A new name, not icon.png: that URL held the MT5 logo, and Cloudflare keeps an
    # image for a day, so the Exness one would not have shown until it expired.
    logo = "exness-mt5.png"     # served from this module's own assets directory

    @staticmethod
    def Trader(account, user_id=None):
        return mt_trader.MetaTraderTrader(str(account), user_id)

    # No session to bind: the hub owns sessions for the life of the process and
    # keys them by (user, account), so there is nothing context-local to set up
    # or tear down per request.

    @staticmethod
    def has_connection(user_id) -> bool:
        with db.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM mt_accounts WHERE user_id = %s", (user_id,)
            ).fetchone() is not None

    @staticmethod
    def owns_account(user_id, account) -> bool:
        """Authoritative: an account is ours only if it is in our table.

        This is also how core resolves which broker an account belongs to, so it
        answers for the account NUMBER exactly as stored. Being definitive is
        what lets this broker win over Exness's catch-all when the same Exness
        account number has been moved across.
        """
        with db.connect() as conn:
            return conn.execute(
                "SELECT 1 FROM mt_accounts WHERE user_id = %s AND account = %s "
                "AND status = 'active'", (user_id, str(account))
            ).fetchone() is not None

    @staticmethod
    def login_accounts(user_id=None):
        if user_id is None:
            return []
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT account FROM mt_accounts WHERE user_id = %s AND status = 'active' "
                "ORDER BY added_at", (user_id,)).fetchall()
        return [str(r["account"]) for r in rows]

    @staticmethod
    def accounts_view(user_id) -> dict:
        return mt_connect.accounts_view(user_id)

    @staticmethod
    def is_refusal(exc) -> bool:
        """A refusal is "not this account", not "everything is broken".

        `LoginFailed` already subclasses core's `AccountRefused`, which core
        recognises on its own; this adds the trade-level permission rejection,
        where the gateway is healthy and the password simply cannot trade.
        """
        from mt5web import TradeRejected
        if isinstance(exc, TradeRejected):
            from mt_hub import is_permission_retcode
            return is_permission_retcode(
                getattr(getattr(exc, "result", None), "retcode", None))
        return False


# ══ the Connections page entry ═════════════════════════════════════════════════
# Registered by the module rather than hardcoded in core's `connections.TYPES`,
# which is where the Exness and TradeLocker cards still live. Core has no
# business knowing what an MT5 trade server is, and `registry.connection_type`
# stamps `requires_module` from the registration itself, so the card appears
# only while this module is installed.
#
# `managed_by` is the important part: the form posts straight to this module's
# own connect endpoint instead of being stored as an ordinary connection row.
# A broker credential must not land in the connections table, and here, where
# the password genuinely has to be kept, it must be kept by the code that knows
# to encrypt it rather than by a generic `secret: true`.
CONNECTION = {
    "kind": "metatrader",
    "name": "Exness MT5 Gateway",
    "group": "broker",
    "tone": "amber",
    # The full asset path, not a bare filename: core rewrites `Provider.logo`
    # into one of these, but a connection spec is passed through as declared.
    "logo": "/api/modules/metatrader/asset/exness-mt5.png",
    "mark": "EX",
    # Scoped to Exness: the MT5 Gateway card shares this table and shows the rest.
    "managed_by": {"connect": "/api/metatrader/connect",
                   "status": "/api/metatrader/connection?only=exness",
                   "disconnect": "/api/metatrader/disconnect?only=exness"},
    "blurb": "Exness trading API gateway for market data and trading.",
    # Somebody without an Exness account opens one here (the owner's partner
    # link): a button on the card while not connected, and a line at the top of
    # the connect form, which is where someone with nothing to type finds out.
    "signup_url": mt_store.EXNESS_SIGNUP,
    "signup_label": "Open Exness account",
    "signup_prompt": "Do not have an Exness account?",
    "fields": [
        {"key": "server", "label": "Exness server", "required": True, "type": "select",
         "placeholder": "Choose the server shown in your terminal",
         "hint": "Exactly as it appears in MT5's login dialog: the right password on "
                 "the wrong server looks exactly like a wrong password.",
         "source": {"endpoint": "/api/metatrader/servers?broker=exness", "rows": "servers",
                    "value": "name", "label": "name"}},
        {"key": "account", "label": "Account number", "required": True,
         "placeholder": "e.g. 12345678"},
        {"key": "password", "label": "Password", "secret": True, "required": True},
        {"key": "read_only", "label": "Password type", "type": "toggle", "default": False,
         "options": [{"value": False, "label": "Master (can trade)"},
                     {"value": True, "label": "Investor (read-only)"}],
         "hint": "An investor password shows prices and positions but cannot place "
                 "orders. Stored encrypted either way, MetaTrader issues no session "
                 "token, so it is needed again on every reconnect."},
    ],
}


# ══ bodies ═════════════════════════════════════════════════════════════════════
class ConnectBody(BaseModel):
    broker: str = "exness"          # the Exness card sends no broker; the MT5 Gateway's does
    account: str
    password: str
    server: str | None = None
    read_only: bool = False


class AccountBody(BaseModel):
    account: str | None = None      # None ⇒ every MT account of this user


# ══ user routes ════════════════════════════════════════════════════════════════
@router.get("/api/metatrader/brokers")
def list_brokers(user: dict = Depends(current_user)):
    """The brokers this instance can reach, and the servers each one offers.

    Any signed-in user may read this: it is the picker on the connect form, and
    it carries no secret, a `ws_host` is a public endpoint.
    """
    return {"brokers": mt_store.listing(user["id"])}


@router.get("/api/metatrader/servers")
def list_servers(broker: str = "exness", user: dict = Depends(current_user)):
    """One broker's trade servers, for a server picker that has no broker picker."""
    if not mt_store.usable(broker, user["id"]):
        raise HTTPException(404, "No such broker here.")
    b = mt_store.find(broker)
    if b is None:
        raise HTTPException(404, "No such broker here.")
    return {"broker": b.code, "default_server": b.default_server,
            "servers": [{"name": n} for n in b.server_names]}


@router.get("/api/metatrader/connection")
def connection(only: str | None = None, user: dict = Depends(current_user)):
    return mt_connect.accounts_view(user["id"], only)


@router.post("/api/metatrader/connect")
def connect(body: ConnectBody, user: dict = Depends(current_user)):
    """Connect one MT5 account.

    The login happens before anything is written, so a wrong password or wrong
    server fails here, on the form, rather than on the user's first order.
    """
    try:
        return mt_connect.connect(
            user["id"], body.broker, body.account, body.password,
            server=body.server, read_only=body.read_only)
    except ValueError as e:
        raise HTTPException(400, str(e))
    except Exception as e:
        raise HTTPException(400, f"Couldn’t connect that account: {e}")


@router.post("/api/metatrader/verify")
def verify(body: AccountBody, user: dict = Depends(current_user)):
    """Re-log in a stored account and refresh what we know about it."""
    if not body.account:
        raise HTTPException(400, "Which account?")
    try:
        return mt_connect.verify(user["id"], body.account)
    except ValueError as e:
        raise HTTPException(400, str(e))


@router.post("/api/metatrader/disconnect")
def disconnect(body: AccountBody, only: str | None = None, user: dict = Depends(current_user)):
    """Remove an account (or all of them, in `only`'s scope). The stored password
    goes with it."""
    return mt_connect.disconnect(user["id"], body.account, only)


# ══ admin routes: the broker catalogue ════════════════════════════════════════
def _require_admin(user):
    import admin_api
    if not admin_api._is_admin(user["email"]):
        raise HTTPException(403, "Owners only.")


@router.get("/api/admin/metatrader/brokers/{code}/probe")
def admin_probe(code: str, user: dict = Depends(current_user)):
    """Handshake a gateway: is it reachable, and is our static key still valid."""
    _require_admin(user)
    try:
        return mt_connect.probe(code)
    except ValueError as e:
        raise HTTPException(404, str(e))


@router.get("/api/admin/metatrader/sessions")
def admin_sessions(user: dict = Depends(current_user)):
    """Live gateway sessions: the operator's answer to "is it connected?"."""
    _require_admin(user)
    return {"sessions": HUB.sessions_view(),
            "max_sessions": __import__("mt_hub").MAX_SESSIONS,
            "waiting": HUB.holds_view()}      # failed connects, next try, last attempts


# ══ registration ═══════════════════════════════════════════════════════════════
def register(registry, module_id):
    registry.routes(router, module=module_id)
    registry.connection_type(CONNECTION, module=module_id)
    # One-shot: install the bundled brokers on an empty catalogue. Registered as
    # a worker rather than run at import because it touches the database, and a
    # module's import must not depend on the schema having been applied yet.
    registry.worker("metatrader-broker-seed", mt_store.seed,
                    stop=lambda: None, module=module_id)
    registry.provider("broker:metatrader", Provider, module=module_id)
    registry.provider("metatrader:catalog", Catalog, module=module_id)


class Catalog:
    """The catalogue, for the MT5 Gateway module. Through the registry rather than an
    import, so that module can only do what is offered here, and so it finds this
    one gone (None) rather than crashing when it is uninstalled."""
    save = staticmethod(mt_store.save)
    find = staticmethod(mt_store.find)
    get = staticmethod(mt_store.get)
    delete = staticmethod(mt_store.delete)
    owners = staticmethod(mt_store.owners)
    admin_listing = staticmethod(mt_store.admin_listing)
    validate_secret = staticmethod(mt_store.validate_secret)
    accounts_view = staticmethod(mt_connect.accounts_view)
    disconnect = staticmethod(mt_connect.disconnect)
    EXNESS = mt_store.EXNESS

    @staticmethod
    def draft_broker(d: dict):
        """A broker from an import, not saved, so its gateway can be tried first."""
        import json
        from mt5web.config import Broker
        return Broker(
            code=d.get("code") or "draft", name=d.get("name") or "",
            ws_scheme=d.get("ws_scheme") or "wss", ws_host=d["ws_host"],
            ws_path=d.get("ws_path") or "/terminal", login_url=d.get("login_url") or d["ws_host"],
            crypto_secret=d["crypto_secret"], crypto_obfuscation=d.get("crypto_obfuscation") or "shift1",
            protocol_version=int(d.get("protocol_version") or 0), default_server=d.get("default_server"),
            servers=json.dumps(d.get("servers") or []), build=d.get("build"), origin=d.get("origin"),
            impersonate=d.get("impersonate") or "")

    @staticmethod
    def handshake(broker, timeout=8.0):
        """The cmd-0 handshake against one gateway, no login. On the hub's own loop,
        because the protocol client is async and the hub owns the event loop."""
        from mt5web.health import probe_broker
        return HUB.run_raw(lambda: probe_broker(broker, timeout=timeout), timeout=timeout + 6)

    @staticmethod
    def handshake_many(brokers, timeout=6.0, limit=12):
        """Many handshakes at once, at most `limit` in flight: scanning 60 servers
        one after another would take minutes."""
        import asyncio
        from mt5web.health import probe_broker

        async def run():
            gate = asyncio.Semaphore(limit)

            async def one(b):
                async with gate:
                    return await probe_broker(b, timeout=timeout)
            return await asyncio.gather(*(one(b) for b in brokers))
        return HUB.run_raw(run, timeout=timeout * (len(brokers) // limit + 2) + 10)
