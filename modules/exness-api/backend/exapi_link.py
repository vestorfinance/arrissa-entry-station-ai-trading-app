"""
Connecting Exness accounts, two ways, and keeping the list current.

1. **Sign in with Exness** (OAuth 2.1 + PKCE against api.exness.com). This is
   how the app learns WHICH accounts a person has, and how it notices a new one:
   the sign-in grants Exness's MCP server, and its account listing is read now
   and every 15 minutes after. Exness makes this access read-only by design:
   its MCP cannot place a trade.

2. **An API key** from Exness Key Management. This is what trades. A Trading
   (full access) key covers exactly one account; a read-only key up to ten. The
   key is tried against every account it names before anything is saved, so a
   wrong key fails on the form, not on the first order.

An account the sign-in lists without a key shows on the Accounts page as
"add a key to use it". The two meet on the account number.
"""
from __future__ import annotations

import secrets
import threading
import time
from datetime import datetime, timezone

from psycopg.types.json import Json

import auth    # core
import db      # core
import brokers as core_brokers   # core

from exness_trader_api import TraderClient, Signer, errors as E, mcp, oauth
from exness_trader_api.client import base_url, parse_leverage, ACCOUNT_ID
from exness_trader_api.decimals import to_float

import exapi_store as store
from exapi_hub import HUB, USER_AGENT

BROKER_ID = "exness-api"
LOGO = "/api/modules/exness-api/asset/exness.png"
CLIENT_NAME = "EntryStation"
SYNC_EVERY_S = 15 * 60
PENDING_TTL_S = 15 * 60


# ══ API keys ═══════════════════════════════════════════════════════════════════
def _accounts_arg(account) -> list:
    if isinstance(account, (list, tuple)):
        raw = [str(a) for a in account]
    else:
        raw = str(account or "").replace(";", ",").replace(" ", ",").split(",")
    out = []
    for a in (x.strip() for x in raw):
        if not a:
            continue
        if not ACCOUNT_ID.match(a):
            raise ValueError(f"'{a}' is not an account number: digits only.")
        if a not in out:
            out.append(a)
    return out


def _is_real(details: dict, row) -> bool | None:
    """Exness's own answer (`is_demo` on the account) when it gives one. Without
    it, keep what is already known; with nothing at all, call it live: the
    cheaper of the two mistakes. None leaves the stored value as it is."""
    demo = details.get("is_demo")
    if isinstance(demo, bool):
        return not demo
    return True if (row is None or row["is_real"] is None) else None


def connect_key(user_id, api_key: str, private_key: str, account,
                access: str = "full", label: str | None = None) -> dict:
    """Try a key against each account it names, then store it. Nothing is written
    unless every account answered. The gateway host is found here, never asked of
    the user: the client tries the hosts Exness publishes and the one that answered
    is stored with the key, to be asked first next time."""
    api_key = (api_key or "").strip()
    access = "read" if str(access).lower() in ("read", "read_only", "readonly", "true") else "full"
    if not api_key:
        raise ValueError("The API key is required.")
    if not (private_key or "").strip():
        raise ValueError("The private key is required: Exness shows it once, when the key "
                         "is created.")
    try:
        Signer(api_key, private_key)
    except ValueError as e:
        raise ValueError(str(e)) from None
    accounts = _accounts_arg(account)
    if not accounts:
        raise ValueError("Which account is this key for? Give its account number.")
    if access == "full" and len(accounts) > 1:
        raise ValueError("A Trading (full access) key covers exactly one account. Add one key "
                         "per account, or choose read-only for up to ten.")
    if len(accounts) > 10:
        raise ValueError("A read-only key covers at most ten accounts.")

    found = []
    gw = None
    for acct in accounts:
        c = TraderClient(api_key, private_key, gw, acct, user_agent=USER_AGENT, meter=False)
        try:
            ap = c.discover()
            d = c.account() or {}
            snap = c.snapshot() or {}
        except E.ExnessApiError as e:
            raise ValueError(f"Account {acct}: {e}") from None
        gw = c.gateway                            # the host that answered
        found.append((acct, ap, d, snap))

    key_id = store.save_key(user_id, api_key, private_key, gw, access, label)
    out = []
    for acct, ap, d, snap in found:
        s = d.get("settings") or {}
        st = snap.get("account_state") or {}
        row = store.account_row(user_id, acct)
        store.upsert_account(
            user_id, acct, key_id=key_id, status="active",
            name=d.get("account_name"), currency=s.get("currency"),
            leverage=parse_leverage(s.get("leverage")) or None,
            account_status=s.get("account_status"), trade_mode=s.get("trade_mode"),
            execution_mode=s.get("execution_mode"), balance=to_float(st.get("balance")),
            is_real=_is_real(d, row), account_type=d.get("account_type"),
            info={"created": d.get("create_date"), "margin_call_level": s.get("margin_call_level"),
                  "stopout_level": s.get("stopout_level")})
        store.set_access_point(user_id, acct, ap)
        HUB.close_account(user_id, acct)          # a session on the old key must not survive
        out.append({"account": acct, "name": d.get("account_name"), "currency": s.get("currency"),
                    "leverage": s.get("leverage"), "account_status": s.get("account_status")})
    store.prune_keys(user_id)                     # a replaced key no account uses any more
    # Connecting and then being told "no active trading account" is the app asking
    # the user to finish a job they thought was finished.
    active = core_brokers.ensure_active_account(user_id, BROKER_ID, accounts)
    return {"ok": True, "access": access, "accounts": out, "active": active.get("active")}


def verify(user_id, account) -> dict:
    """Ask Exness about one stored account again and record the answer."""
    row = store.account_row(user_id, account)
    if row is None:
        raise core_brokers.NoAccount(f"Account {account} is not connected.")
    if row["key_id"] is None:
        return {"ok": False, "account": str(account),
                "error": "No API key for this account yet. Add one to use it here."}
    e = HUB.entry(user_id, account)
    try:
        d = HUB.account_details(e, fresh=True)
        st = HUB.state(e, fresh=True)
        names = HUB.names(e)
    except E.ExnessApiError as ex:
        store.set_error(user_id, account, str(ex), status="error")
        return {"ok": False, "account": str(account), "error": str(ex)}
    s = d.get("settings") or {}
    store.upsert_account(user_id, account, status="active", name=d.get("account_name"),
                         is_real=_is_real(d, row), account_type=d.get("account_type"),
                         currency=s.get("currency"),
                         leverage=parse_leverage(s.get("leverage")) or None,
                         account_status=s.get("account_status"), trade_mode=s.get("trade_mode"),
                         execution_mode=s.get("execution_mode"),
                         balance=to_float((st.get("account_state") or {}).get("balance")))
    return {"ok": True, "account": str(account), "instrument_count": len(names),
            "account_status": s.get("account_status"), "leverage": s.get("leverage")}


def remove(user_id, account) -> dict:
    gone = store.remove_account(user_id, account)
    HUB.close_account(user_id, account)
    return {"ok": True, "removed": [str(account)] if gone else []}


# ══ Sign in with Exness ═══════════════════════════════════════════════════════
def _redirect_uri(request) -> str:
    """This app's callback address as the browser sees it (behind a proxy too)."""
    h = request.headers
    proto = (h.get("x-forwarded-proto") or request.url.scheme or "https").split(",")[0].strip()
    host = (h.get("x-forwarded-host") or h.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}/api/exness-api/oauth/callback"


def _client_id(redirect_uri: str) -> str:
    with db.connect() as conn:
        row = conn.execute("SELECT client_id FROM exapi_oauth_clients WHERE redirect_uri = %s",
                           (redirect_uri,)).fetchone()
    if row:
        return row["client_id"]
    reg = oauth.register_client(redirect_uri, CLIENT_NAME)
    cid = reg.get("client_id")
    if not cid:
        raise RuntimeError("Exness registered the app but returned no client id.")
    with db.connect() as conn:
        conn.execute("INSERT INTO exapi_oauth_clients (redirect_uri, client_id) VALUES (%s, %s) "
                     "ON CONFLICT (redirect_uri) DO UPDATE SET client_id = EXCLUDED.client_id",
                     (redirect_uri, cid))
        conn.commit()
    return cid


def start(user_id, request, return_to: str = "/accounts") -> dict:
    redirect_uri = _redirect_uri(request)
    try:
        cid = _client_id(redirect_uri)
    except E.ExnessApiError as e:
        raise ValueError(str(e)) from None
    verifier, challenge = oauth.pkce_pair()
    state = secrets.token_urlsafe(24)
    rt = return_to if str(return_to or "").startswith("/") and not str(return_to).startswith("//") \
        else "/accounts"
    with db.connect() as conn:
        conn.execute("DELETE FROM exapi_oauth_pending WHERE created_at < now() - interval '1 hour'")
        conn.execute("INSERT INTO exapi_oauth_pending (state, user_id, verifier, redirect_uri, "
                     "return_to) VALUES (%s, %s, %s, %s, %s)",
                     (state, user_id, verifier, redirect_uri, rt))
        conn.commit()
    return {"url": oauth.authorize_url(cid, redirect_uri, state, challenge)}


def callback(code: str | None, state: str | None, error: str | None = None) -> tuple:
    """(return path, outcome text). Never raises: the browser is mid-redirect."""
    with db.connect() as conn:
        p = conn.execute("DELETE FROM exapi_oauth_pending WHERE state = %s RETURNING *",
                         (state or "",)).fetchone()
        conn.commit()
    if p is None:
        return "/accounts", ("error", "That Exness sign-in link has expired. Start again from "
                                      "the Accounts page.")
    rt = p["return_to"] or "/accounts"
    if (datetime.now(timezone.utc) - p["created_at"]).total_seconds() > PENDING_TTL_S:
        return rt, ("error", "The Exness sign-in took too long. Start again.")
    if error or not code:
        return rt, ("error", f"Exness did not complete the sign-in ({error or 'no code'}).")
    user_id = p["user_id"]
    try:
        cid = _client_id(p["redirect_uri"])
        tok = oauth.exchange_code(cid, code, p["redirect_uri"], p["verifier"])
    except Exception as e:
        return rt, ("error", str(e)[:300])
    _save_tokens(user_id, cid, p["redirect_uri"], tok)
    try:
        res = sync(user_id)
        n = len(res["accounts"])
        return rt, ("ok", f"Signed in with Exness: {n} account{'s' if n != 1 else ''} found.")
    except Exception as e:
        return rt, ("ok", f"Signed in with Exness. The account list could not be read yet: "
                          f"{str(e)[:200]}")


def _save_tokens(user_id, client_id, redirect_uri, tok: dict) -> None:
    exp = tok.get("expires_at")
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO exapi_links (user_id, client_id, redirect_uri, access_enc, refresh_enc,
                                        expires_at, scope, last_error)
               VALUES (%s, %s, %s, %s, %s, to_timestamp(%s), %s, NULL)
               ON CONFLICT (user_id) DO UPDATE SET client_id = EXCLUDED.client_id,
                 redirect_uri = EXCLUDED.redirect_uri, access_enc = EXCLUDED.access_enc,
                 refresh_enc = COALESCE(EXCLUDED.refresh_enc, exapi_links.refresh_enc),
                 expires_at = EXCLUDED.expires_at, scope = EXCLUDED.scope,
                 last_error = NULL, updated_at = now()""",
            (user_id, client_id, redirect_uri, auth.encrypt(tok["access_token"]),
             auth.encrypt(tok["refresh_token"]) if tok.get("refresh_token") else None,
             exp, tok.get("scope")))
        conn.commit()


def _link(user_id):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM exapi_links WHERE user_id = %s", (user_id,)).fetchone()


def _access_token(user_id) -> str:
    """A live access token, refreshed when it has under two minutes left."""
    row = _link(user_id)
    if row is None or not row["access_enc"]:
        raise PermissionError("Not signed in with Exness.")
    exp = row["expires_at"]
    if exp is None or (exp - datetime.now(timezone.utc)).total_seconds() > 120:
        return auth.decrypt(row["access_enc"])
    if not row["refresh_enc"]:
        _link_error(user_id, "The Exness sign-in has expired. Sign in again.", drop=True)
        raise PermissionError("The Exness sign-in has expired. Sign in again.")
    try:
        tok = oauth.refresh(row["client_id"], auth.decrypt(row["refresh_enc"]))
    except E.AuthError as e:
        _link_error(user_id, f"The Exness sign-in has ended ({e}). Sign in again.", drop=True)
        raise PermissionError("The Exness sign-in has ended. Sign in again.") from None
    _save_tokens(user_id, row["client_id"], row["redirect_uri"], tok)
    return tok["access_token"]


def _link_error(user_id, msg, drop=False):
    with db.connect() as conn:
        if drop:
            conn.execute("UPDATE exapi_links SET last_error = %s, access_enc = NULL, "
                         "refresh_enc = NULL, updated_at = now() WHERE user_id = %s",
                         (msg[:400], user_id))
        else:
            conn.execute("UPDATE exapi_links SET last_error = %s, updated_at = now() "
                         "WHERE user_id = %s", (msg[:400], user_id))
        conn.commit()


def sync(user_id) -> dict:
    """Read the account list through the sign-in and file every account in it.
    New accounts appear as "needs a key"; known ones get fresher details."""
    token = _access_token(user_id)
    row = _link(user_id)
    try:
        cli = mcp.McpClient(token, client_name=CLIENT_NAME)
        cli.initialize()
        tools = cli.tools()
        name = mcp.accounts_tool(tools) or (row["accounts_tool"] if row else None)
        if not name:
            raise RuntimeError("Exness's sign-in offers no tool that lists accounts (it offered: "
                               + ", ".join(sorted(t.get("name", "") for t in tools))[:300] + ").")
        res = cli.call(name, {})
        data = mcp.json_of(res)
        found = mcp.find_accounts(data if data is not None else mcp.text_of(res))
    except E.AuthError as e:
        _link_error(user_id, f"{e} Sign in again.", drop=True)
        raise PermissionError(f"{e} Sign in again.") from None
    except Exception as e:
        _link_error(user_id, str(e))
        raise
    before = {a["account"] for a in store.accounts(user_id)}
    for a in found:
        lev = parse_leverage(a.get("leverage")) if a.get("leverage") is not None else None
        store.upsert_account(
            user_id, a["account_id"], from_link=True, seen=True,
            name=a.get("name"), currency=a.get("currency"), leverage=lev or None,
            platform=(str(a["platform"]).lower() if a.get("platform") else None),
            server=a.get("server"), account_type=(str(a["type"]) if a.get("type") else None),
            is_real=a.get("is_real"), balance=to_float(a.get("balance")),
            info={"listed": a.get("raw") or {}})
    with db.connect() as conn:
        conn.execute("UPDATE exapi_links SET tools = %s, accounts_tool = %s, last_sync = now(), "
                     "last_error = %s, updated_at = now() WHERE user_id = %s",
                     (Json(sorted(t.get("name", "") for t in tools)), name,
                      None if found else f"{name} returned no accounts.", user_id))
        conn.commit()
    new = [a["account_id"] for a in found if a["account_id"] not in before]
    return {"ok": True, "tool": name, "accounts": [a["account_id"] for a in found], "new": new}


def unlink(user_id) -> dict:
    """End the Exness sign-in. Accounts that only it knew go; keyed accounts stay."""
    row = _link(user_id)
    if row is not None and row["refresh_enc"]:
        try:
            oauth.revoke(row["client_id"], auth.decrypt(row["refresh_enc"]))
        except Exception:
            pass
    with db.connect() as conn:
        conn.execute("DELETE FROM exapi_links WHERE user_id = %s", (user_id,))
        conn.execute("DELETE FROM exapi_accounts WHERE user_id = %s AND key_id IS NULL",
                     (user_id,))
        conn.execute("UPDATE exapi_accounts SET from_link = false WHERE user_id = %s", (user_id,))
        conn.commit()
    return {"ok": True}


def link_status(user_id) -> dict:
    row = _link(user_id)
    if row is None:
        return {"signed_in": False}
    return {"signed_in": bool(row["access_enc"]),
            "last_sync": row["last_sync"].isoformat() if row["last_sync"] else None,
            "last_error": row["last_error"], "tool": row["accounts_tool"]}


# ── the background sync: new accounts appear on their own ──────────────────────
_stop = threading.Event()


def _sync_all():
    with db.connect() as conn:
        users = [r["user_id"] for r in conn.execute(
            "SELECT user_id FROM exapi_links WHERE access_enc IS NOT NULL").fetchall()]
    for uid in users:
        if _stop.is_set():
            return
        try:
            res = sync(uid)
            if res["new"]:
                print(f"[exness-api] {len(res['new'])} new account(s) for a user", flush=True)
        except Exception as e:
            print(f"[exness-api] account sync failed: {str(e)[:200]}", flush=True)
        time.sleep(1.0)


def start_worker():
    _stop.clear()

    def loop():
        _stop.wait(20)                       # let the app finish starting first
        while not _stop.is_set():
            try:
                _sync_all()
            except Exception as e:
                print(f"[exness-api] sync loop: {e}", flush=True)
            _stop.wait(SYNC_EVERY_S)
    threading.Thread(target=loop, daemon=True, name="exapi-sync").start()


def stop_worker():
    _stop.set()
    HUB.shutdown()


# ══ the canonical accounts view ════════════════════════════════════════════════
def accounts_view(user_id) -> dict:
    accs = store.accounts(user_id)
    working = [a for a in accs if a["has_key"] and a["status"] != "needs_key"]
    return {
        "connected": bool(working),
        "logo": LOGO,
        "link": link_status(user_id),
        "keys": store.keys(user_id),
        "connections": [dict(a, live=HUB.live(user_id, a["account"]), logo=LOGO) for a in accs],
        "accounts": [{
            "logo": LOGO,
            "account_number": a["account"],
            "account_type": a["name"] or a["account_type"] or "Exness",
            "server": a["server"],
            "currency": a["currency"],
            "balance": a["balance"],
            "is_real": True if a["is_real"] is None else a["is_real"],
            "is_archived": False,
            "platform": a["platform"] or "mt5",
            "broker": "exness",
            "read_only": a["read_only"],
        } for a in working],
    }
