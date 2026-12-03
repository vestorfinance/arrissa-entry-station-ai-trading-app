"""The owner's proxy list and what goes through each (proxies.py does the routing)."""
from fastapi import APIRouter, Body, Depends, HTTPException

import auth
import db
import edition
import proxies
from deps import current_user

router = APIRouter(prefix="/api/proxies", tags=["proxies"])


def _owner(user: dict = Depends(current_user)) -> dict:
    """The instance owner: the operator on the cloud, the only user on a community box. The data
    feeds are shared, so routing them can never be one tenant's choice."""
    if not edition.capabilities(user["email"]).get("owner"):
        raise HTTPException(403, "Only the owner of this installation can manage its proxies.")
    return user


def _audit(user, action, meta):
    try:
        import admin_api
        admin_api.audit(user["email"], action, "proxy", None, meta)
    except Exception:
        pass


def _view() -> dict:
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM proxies ORDER BY created_at").fetchall()
        routes = {r["route"]: r["proxy_id"] for r in conn.execute("SELECT route, proxy_id FROM proxy_routes").fetchall()}
    out = []
    for r in rows:
        try:
            url = auth.decrypt(r["url_enc"])
        except Exception:
            url = ""
        used = [k for k, v in routes.items() if v == r["id"]]
        out.append({"id": str(r["id"]), "name": r["name"], "address": proxies.shown(url), "enabled": r["enabled"],
                    "used_by": used, "last_check_at": r["last_check_at"], "last_check_ok": r["last_check_ok"],
                    "last_check_note": r["last_check_note"]})
    return {"proxies": out,
            "routes": [{"key": k, "label": l, "covers": d,
                        "proxy_id": str(routes[k]) if routes.get(k) else None} for k, l, d, _h in proxies.ROUTES],
            "schemes": list(proxies.SCHEMES)}


@router.get("")
def list_proxies(user: dict = Depends(_owner)):
    return _view()


@router.post("")
def add_proxy(body: dict = Body(...), user: dict = Depends(_owner)):
    name = str(body.get("name") or "").strip()[:60]
    if not name:
        raise HTTPException(422, "Give it a name, like Home line or Datacenter 1.")
    try:
        p = proxies.parse(body.get("url"))
    except ValueError as e:
        raise HTTPException(422, str(e))
    with db.connect() as conn:
        conn.execute("INSERT INTO proxies (name, url_enc) VALUES (%s, %s)", (name, auth.encrypt(p["url"])))
        conn.commit()
    _audit(user, "proxy.add", {"name": name, "address": proxies.shown(p["url"])})
    proxies.invalidate()
    return _view()


@router.put("/routes")
def set_route(body: dict = Body(...), user: dict = Depends(_owner)):
    route = str(body.get("route") or "")
    if route not in proxies.ROUTE_KEYS:
        raise HTTPException(422, "There is no such kind of traffic.")
    pid = body.get("proxy_id") or None
    with db.connect() as conn:
        if pid and not conn.execute("SELECT 1 FROM proxies WHERE id = %s", (pid,)).fetchone():
            raise HTTPException(404, "That proxy is gone.")
        conn.execute("INSERT INTO proxy_routes (route, proxy_id, updated_at) VALUES (%s, %s, now()) "
                     "ON CONFLICT (route) DO UPDATE SET proxy_id = EXCLUDED.proxy_id, updated_at = now()", (route, pid))
        conn.commit()
    _audit(user, "proxy.route", {"route": route, "proxy_id": pid})
    proxies.invalidate()
    return _view()


@router.put("/{proxy_id}")
def edit_proxy(proxy_id: str, body: dict = Body(...), user: dict = Depends(_owner)):
    sets, vals = [], []
    if "name" in body:
        name = str(body.get("name") or "").strip()[:60]
        if not name:
            raise HTTPException(422, "Give it a name.")
        sets.append("name = %s"); vals.append(name)
    if str(body.get("url") or "").strip():          # blank keeps the address it has, password included
        try:
            p = proxies.parse(body.get("url"))
        except ValueError as e:
            raise HTTPException(422, str(e))
        sets += ["url_enc = %s", "last_check_at = NULL", "last_check_ok = NULL", "last_check_note = NULL"]
        vals.append(auth.encrypt(p["url"]))
    if "enabled" in body:
        sets.append("enabled = %s"); vals.append(bool(body["enabled"]))
    if not sets:
        return _view()
    with db.connect() as conn:
        n = conn.execute(f"UPDATE proxies SET {', '.join(sets)}, updated_at = now() WHERE id = %s",
                         (*vals, proxy_id)).rowcount
        conn.commit()
    if not n:
        raise HTTPException(404, "That proxy is gone.")
    _audit(user, "proxy.edit", {"id": proxy_id, "fields": [s.split(" ")[0] for s in sets]})
    proxies.invalidate()
    return _view()


@router.delete("/{proxy_id}")
def remove_proxy(proxy_id: str, user: dict = Depends(_owner)):
    with db.connect() as conn:
        n = conn.execute("DELETE FROM proxies WHERE id = %s", (proxy_id,)).rowcount
        conn.commit()
    if not n:
        raise HTTPException(404, "That proxy is gone.")
    _audit(user, "proxy.remove", {"id": proxy_id})
    proxies.invalidate()                      # what it carried goes direct again
    return _view()


@router.post("/{proxy_id}/check")
def check_proxy(proxy_id: str, user: dict = Depends(_owner)):
    with db.connect() as conn:
        r = conn.execute("SELECT url_enc FROM proxies WHERE id = %s", (proxy_id,)).fetchone()
    if not r:
        raise HTTPException(404, "That proxy is gone.")
    res = proxies.check(auth.decrypt(r["url_enc"]))
    note = (f"Traffic leaves from {res['exit_ip']} ({res['ms']} ms)" if res["ok"] else f"Not working: {res['error']}")
    with db.connect() as conn:
        conn.execute("UPDATE proxies SET last_check_at = now(), last_check_ok = %s, last_check_note = %s WHERE id = %s",
                     (res["ok"], note, proxy_id))
        conn.commit()
    return {**_view(), "check": {**res, "note": note}}
