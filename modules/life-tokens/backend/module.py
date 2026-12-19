"""
Life Tokens, as a module. Free, and bundled with Community.

Core never imports this. Autopilot, the Continuum and the order path ask the `life` provider through
the registry, and do exactly what they did before when it is absent or switched off for an account.
The owner's page is /life-tokens in the app; these are its routes.
"""
import sys
from pathlib import Path

from fastapi import APIRouter, Body, Depends, HTTPException, Query

_HERE = Path(__file__).parent
sys.path.insert(0, str(_HERE))

import life  # noqa: E402

import db  # noqa: E402  (core)
from deps import current_user  # noqa: E402  (core)

router = APIRouter(prefix="/api/life", tags=["life-tokens"])


def _accounts(user_id) -> list:
    import autopilot_api as api
    try:
        return [{"account": str(a.get("account")), "broker": a.get("broker"), "logo": a.get("logo"),
                 "currency": a.get("currency"),
                 "real": a["real"] if isinstance(a.get("real"), bool) else "demo" not in str(a.get("type") or "").lower()}
                for a in api._user_accounts(user_id)]
    except Exception:
        return []


def _balance(user_id, account):
    import agent
    try:
        r = agent.execute_tool("account_stats", {"account": int(account)} if str(account).isdigit()
                               else {"account": account}, user_id)
        if isinstance(r, dict):
            v = r.get("balance") if r.get("balance") is not None else r.get("equity")
            return float(v) if v is not None else None
    except Exception:
        return None
    return None


def _view_one(user_id, a: dict, live=True) -> dict:
    row = life.account_row(user_id, a["account"]) or {}
    settings = life.clean({}, row.get("settings") or life.default_settings())
    basis = float(row["basis_balance"]) if row.get("basis_balance") is not None else None
    bal = _balance(user_id, a["account"]) if live else None
    out = {**a, "enabled": bool(row.get("enabled")), "basis_balance": basis, "balance": bal,
           "settings": settings, "status": {}, "per_dollar": {}}
    for agent in life.AGENTS:
        out["per_dollar"][agent] = life.per_dollar(settings[agent], basis or bal)
        if row.get("enabled"):
            out["status"][agent] = life.status(user_id, a["account"], agent, master=False)
    return out


@router.get("")
def life_view(user: dict = Depends(current_user)):
    accts = _accounts(user["id"])
    return {"enabled": life.master_on(user["id"]),
            "accounts": [_view_one(user["id"], a) for a in accts],
            "parts": life.PARTS,
            "actions": {ag: {k: {"part": v[0], "default": v[1], "what": v[2]} for k, v in acts.items()}
                        for ag, acts in life.ACTIONS.items()},
            "defaults": life.default_settings(),
            "never_refused": sorted(life.NEVER_REFUSED)}


@router.put("")
def life_master(body: dict = Body(default={}), user: dict = Depends(current_user)):
    """The one switch for every account."""
    if "enabled" not in (body or {}):
        raise HTTPException(422, "Say whether Life Tokens is on or off.")
    life.set_master(user["id"], bool(body["enabled"]))
    return {"enabled": life.master_on(user["id"])}


@router.put("/{account}")
def life_save(account: str, body: dict = Body(default={}), user: dict = Depends(current_user)):
    known = {a["account"]: a for a in _accounts(user["id"])}
    if account not in known:
        raise HTTPException(404, "That account is not one of yours.")
    row = life.account_row(user["id"], account) or {}
    try:
        settings = life.clean(body.get("settings") or {}, row.get("settings") or life.default_settings())
    except ValueError as e:
        raise HTTPException(422, str(e))
    basis = row.get("basis_balance")
    if "basis_balance" in body:
        try:
            basis = float(body["basis_balance"]) if body["basis_balance"] not in (None, "") else None
        except (TypeError, ValueError):
            raise HTTPException(422, "The balance must be a number.")
        if basis is not None and basis <= 0:
            raise HTTPException(422, "The balance must be more than 0.")
    enabled = bool(body["enabled"]) if "enabled" in body else bool(row.get("enabled"))
    if enabled and not basis:
        basis = _balance(user["id"], account)
        if not basis:
            raise HTTPException(422, "Set the balance its money rules are measured against: the account's "
                                     "balance could not be read just now.")
    import json
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO life_accounts (user_id, account, enabled, enabled_at, basis_balance, settings, updated_at) "
            "VALUES (%s, %s, %s, CASE WHEN %s THEN now() END, %s, %s::jsonb, now()) "
            "ON CONFLICT (user_id, account) DO UPDATE SET enabled = EXCLUDED.enabled, "
            "enabled_at = CASE WHEN EXCLUDED.enabled AND NOT life_accounts.enabled THEN now() "
            "                  WHEN EXCLUDED.enabled THEN life_accounts.enabled_at END, "
            "basis_balance = EXCLUDED.basis_balance, settings = EXCLUDED.settings, updated_at = now()",
            (user["id"], account, enabled, enabled, basis, json.dumps(settings)))
        conn.commit()
    # A life total made larger or smaller rescales each part to the new size, keeping its health.
    old = life.clean({}, row.get("settings") or life.default_settings())
    for agent in life.AGENTS:
        if old[agent]["life"] != settings[agent]["life"]:
            _rescale(user["id"], account, agent, old[agent]["life"], settings[agent]["life"])
    return _view_one(user["id"], known[account])


def _rescale(user_id, account, agent, was, now):
    import json
    with db.connect() as conn:
        r = conn.execute("SELECT parts FROM life_state WHERE user_id = %s AND account = %s AND agent = %s",
                         (user_id, account, agent)).fetchone()
        if not r or not was:
            return
        parts = {p: float(v) * float(now) / float(was) for p, v in (r["parts"] or {}).items()}
        conn.execute("UPDATE life_state SET parts = %s::jsonb, updated_at = now() WHERE user_id = %s AND "
                     "account = %s AND agent = %s", (json.dumps(parts), user_id, account, agent))
        conn.commit()


@router.post("/{account}/revive")
def life_revive(account: str, body: dict = Body(default={}), user: dict = Depends(current_user)):
    agent = str((body or {}).get("agent") or "")
    if agent not in life.AGENTS:
        raise HTTPException(422, "Revive Autopilot or the Continuum.")
    if account not in {a["account"] for a in _accounts(user["id"])}:
        raise HTTPException(404, "That account is not one of yours.")
    life.revive(user["id"], account, agent)
    return {"ok": True, "status": life.status(user["id"], account, agent, master=False)}


@router.get("/{account}/events")
def life_events(account: str, limit: int = Query(60, le=300), user: dict = Depends(current_user)):
    with db.connect() as conn:
        rows = conn.execute("SELECT agent, kind, action, amount, part, life_after, note, at FROM life_events "
                            "WHERE user_id = %s AND account = %s ORDER BY at DESC LIMIT %s",
                            (user["id"], account, limit)).fetchall()
    return {"events": [{**dict(r), "amount": float(r["amount"]),
                        "life_after": float(r["life_after"]) if r["life_after"] is not None else None,
                        "at": r["at"].isoformat()} for r in rows]}


def register(registry, module_id):
    registry.routes(router, module=module_id)
    registry.provider("life", life, module=module_id)
    registry.worker("life-tokens", life.start, stop=life.stop, module=module_id)
