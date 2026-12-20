"""Paid modules run where a licence covers them.

The store's download already refuses a paid module without a licence. This is the same
rule at the two other doors: a ZIP installed by hand, and every start of the app. The
store is asked once per start (and every few hours after), with this installation's
licence key and its id, and answers per module: covered or not, free or not.

What is free is the STORE'S word, not the module's own manifest: News says "paid" in its
module.json and is free in the store, and it stays free.

When the store cannot be reached, what it last said stands for a while (GRACE_S), so a
paying customer never loses a module to an outage. A definite "not covered" from the
store is final until the licence changes.

The store itself (the cloud edition) sells these modules and never asks.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime, timedelta, timezone

GRACE_S = 14 * 86400            # unreachable store: what it last said holds this long
ASK_TIMEOUT_S = 8
RECHECK_S = 6 * 3600
# Sold, or only ever part of something sold. The store's own price list adds to this.
KNOWN_PAID = ("mt5-gateway", "central-banks", "indicators", "exness", "hmr", "economic-state")
# Published free inside Community itself, whatever their manifest still says (News was
# sold once and its manifest kept "paid"). A box that never reaches the store keeps them.
SHIPS_FREE = ("news",)

_verdicts: dict = {}            # this process: module id -> (verdict, when)
FRESH_S = 60                    # a verdict this young is used as it is; a refusal older is asked again
_lock = threading.Lock()
_started = False


def _now():
    return datetime.now(timezone.utc)


def is_store() -> bool:
    try:
        import catalog
        return catalog.is_store()
    except Exception:
        return False


def _known_paid() -> set:
    out = set(KNOWN_PAID)
    try:
        import catalog
        for m in (catalog._cache.get("data") or []):
            if m.get("price_usd") != 0:
                out.add(m.get("id"))
    except Exception:
        pass
    try:
        import db
        _ensure()
        with db.connect() as conn:
            out |= {r["module_id"] for r in conn.execute(
                "SELECT module_id FROM module_licence_checks WHERE NOT free").fetchall()}
    except Exception:
        pass
    return out


def gated(manifest: dict) -> bool:
    """Does this module need a licence here?"""
    if is_store() or manifest.get("id") in SHIPS_FREE:
        return False
    return manifest.get("edition") == "paid" or manifest.get("id") in _known_paid()


# ── asking the store ─────────────────────────────────────────────────────────
def ask(ids) -> dict | None:
    """{id: {"covered": bool, "free": bool}} from the store, or None when it cannot be asked."""
    ids = sorted({str(i) for i in ids if i})
    if not ids:
        return {}
    try:
        import catalog
        import instance
        from curl_cffi import requests as creq
        r = creq.get(f"{catalog.STORE_URL}/api/store/verify",
                     params={"key": catalog.licence_key(), "instance": instance.ident(), "modules": ",".join(ids)},
                     impersonate="chrome", timeout=ASK_TIMEOUT_S)
        if r.status_code != 200:
            return None
        got = (r.json() or {}).get("modules") or {}
        return {i: {"covered": bool((got.get(i) or {}).get("covered")),
                    "free": bool((got.get(i) or {}).get("free"))} for i in ids}
    except Exception:
        return None


# ── what was last known ──────────────────────────────────────────────────────
TABLE_SQL = """
    CREATE TABLE IF NOT EXISTS module_licence_checks (
        module_id         TEXT PRIMARY KEY,
        covered           BOOLEAN,
        free              BOOLEAN NOT NULL DEFAULT false,
        confirmed_at      TIMESTAMPTZ,
        unconfirmed_since TIMESTAMPTZ,
        checked_at        TIMESTAMPTZ NOT NULL DEFAULT now()
    )"""
_table_ready = False


def _ensure():
    global _table_ready
    if _table_ready:
        return
    import db
    with db.connect() as conn:
        conn.execute(TABLE_SQL)
        conn.commit()
    _table_ready = True


def _records(ids) -> dict:
    import db
    _ensure()
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM module_licence_checks WHERE module_id = ANY(%s)", (list(ids),)).fetchall()
    return {r["module_id"]: dict(r) for r in rows}


def _save(mid, **cols):
    import db
    _ensure()
    keys = list(cols)
    with db.connect() as conn:
        conn.execute(
            f"INSERT INTO module_licence_checks (module_id, {', '.join(keys)}, checked_at) "
            f"VALUES (%s, {', '.join(['%s'] * len(keys))}, now()) ON CONFLICT (module_id) DO UPDATE SET "
            + ", ".join(f"{k} = EXCLUDED.{k}" for k in keys) + ", checked_at = now()",
            (mid, *[cols[k] for k in keys]))
        conn.commit()


def judge(answer: dict | None, record: dict | None, now: datetime) -> tuple[dict, dict]:
    """(verdict, what to store) for one module, from the store's answer (None: unreachable)
    and what was stored before. Pure, so every case can be tested."""
    if answer is not None:
        if answer["free"]:
            return ({"allowed": True, "free": True, "reason": ""},
                    {"covered": True, "free": True, "confirmed_at": now, "unconfirmed_since": None})
        if answer["covered"]:
            return ({"allowed": True, "free": False, "reason": ""},
                    {"covered": True, "free": False, "confirmed_at": now, "unconfirmed_since": None})
        return ({"allowed": False, "free": False,
                 "reason": "not covered by this installation's licence. Buy it in the Module Store, or enter "
                           "the licence key it was bought with on the Modules page."},
                {"covered": False, "free": False, "unconfirmed_since": None})
    rec = record or {}
    if rec.get("free"):
        return {"allowed": True, "free": True, "reason": ""}, {}
    if rec.get("covered") is False:
        return ({"allowed": False, "free": False,
                 "reason": "not covered by this installation's licence (the store could not be reached to "
                           "check again)."}, {})
    # The grace runs from the last "covered", or from the first time it could not be asked when
    # it never said so. It never restarts while the store stays out of reach.
    if rec.get("covered") and rec.get("confirmed_at"):
        since, store = rec["confirmed_at"], {}
    else:
        since = rec.get("unconfirmed_since") or now
        store = {} if rec.get("unconfirmed_since") else {"unconfirmed_since": since}
    if now - since < timedelta(seconds=GRACE_S):
        return {"allowed": True, "free": False, "reason": ""}, store
    return ({"allowed": False, "free": False,
             "reason": f"its licence could not be confirmed for {GRACE_S // 86400} days: the module store "
                       "has not been reachable. Check this installation's internet connection."}, store)


def decide(ids) -> dict:
    """Verdicts for these modules: one question to the store, then what was last known."""
    ids = sorted({str(i) for i in ids if i})
    if not ids:
        return {}
    answer = ask(ids)
    try:
        recs = _records(ids)
    except Exception:
        recs = {}
    now = _now()
    out = {}
    for mid in ids:
        verdict, store = judge(answer.get(mid) if answer is not None else None, recs.get(mid), now)
        if store:
            try:
                _save(mid, **store)
            except Exception:
                pass
        out[mid] = verdict
    with _lock:
        _verdicts.update({k: (v, time.time()) for k, v in out.items()})
    return out


def prefetch(manifests) -> None:
    """At start: one question to the store for every gated module about to load."""
    ids = [m["id"] for m in manifests if m and gated(m)]
    if ids:
        decide(ids)
        start()


def verdict(manifest: dict) -> dict:
    """May this module run here? Never raises: a fault in this check lets the module run and
    says so in the log, because a broken check must not take a paying customer's tools away."""
    try:
        if not gated(manifest):
            return {"allowed": True, "free": True, "reason": ""}
        mid = manifest["id"]
        with _lock:
            v, at = _verdicts.get(mid) or (None, 0)
        # An allowed verdict stands for this process; a refusal is asked again when it is not
        # fresh, so a licence bought or entered since is seen when the module is next enabled.
        if v and (v["allowed"] or time.time() - at < FRESH_S):
            return v
        return decide([mid])[mid]
    except Exception as e:
        print(f"[modules] licence check for {manifest.get('id')} could not run: {e!r}", flush=True)
        return {"allowed": True, "free": False, "reason": ""}


def install_check(manifest: dict) -> str | None:
    """Before a paid module is installed by hand: why not, or None. Strict, since nothing is
    lost by trying again: an unreachable store is a refusal here, never a grace period."""
    if not gated(manifest):
        return None
    mid = manifest["id"]
    answer = ask([mid])
    if answer is None:
        return (f"{mid} is a paid module and the module store could not be reached to confirm this "
                "installation's licence. Try again when it is online.")
    a = answer[mid]
    verdict_, store = judge(a, None, _now())
    try:
        _save(mid, **store)
    except Exception:
        pass
    with _lock:
        _verdicts[mid] = (verdict_, time.time())
    return None if verdict_["allowed"] else f"{mid} is {verdict_['reason']}"


def sold_here(manifest: dict) -> bool:
    """Gated, and not free by the store's word: a module someone pays for here."""
    if not gated(manifest):
        return False
    with _lock:
        v, _at = _verdicts.get(manifest.get("id")) or (None, 0)
    return not (v or {}).get("free")


# ── every few hours ──────────────────────────────────────────────────────────
def _installed_gated() -> dict:
    """{id: load status} for every paid module this process tried to load."""
    import modules as module_system
    out = {}
    for mid, res in module_system.loaded().items():
        man = (res or {}).get("manifest") or {}
        if man and gated(man):
            out[mid] = res.get("status")
    return out


def recheck(only_refused=False) -> None:
    """Ask again. A module refused for its licence that is now covered starts at once.
    One that lost its cover keeps running until the next start: stopping it mid-run
    could leave a trade it opened with nobody watching it."""
    import modules as module_system
    have = _installed_gated()
    ids = [m for m, st in have.items() if st == "unlicensed" or not only_refused]
    if not ids:
        return
    for mid, v in decide(ids).items():
        if v["allowed"] and have.get(mid) == "unlicensed":
            res = module_system.apply_live(mid, True)
            print(f"[modules] {mid}: licence confirmed, "
                  + ("started" if res.get("applied") else f"still not loaded: {res.get('note')}"), flush=True)
        elif not v["allowed"] and have.get(mid) == "loaded":
            print(f"[modules] {mid}: {v['reason']} It will not load at the next start.", flush=True)


def licence_changed() -> None:
    """The licence key was just set or replaced: what the store said before may be wrong now."""
    if is_store():
        return
    with _lock:
        _verdicts.clear()
    try:
        recheck(only_refused=True)
    except Exception as e:
        print(f"[modules] licence recheck failed: {e!r}", flush=True)


def _loop():
    while True:
        time.sleep(RECHECK_S)
        try:
            recheck()
        except Exception as e:
            print(f"[modules] licence recheck failed: {e!r}", flush=True)


def start():
    global _started
    if _started or is_store():
        return
    _started = True
    threading.Thread(target=_loop, name="module-licence", daemon=True).start()
