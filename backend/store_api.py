"""
The store's public face, what entrystation.com serves to every instance.

`/api/store/catalog` and `/api/store/download/{id}` are UNAUTHENTICATED by app
login, because the caller is a different machine: a self-hosted instance that has
no account here and never will. What it has is a licence key, and that is what
gates a paid download.

The admin half (`/api/admin/licences`) is owner-only and is how a key gets
issued after someone pays.
"""
from __future__ import annotations

import json as _json
import re as _re

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel

import store
from admin_api import require_admin, require_console, audit

router = APIRouter(tags=["store"])


def _clean_hash(raw: str):
    """A claim hash is 64 hex characters, or NULL.

    Validated rather than trusted, so a caller cannot store a pattern here and
    later match rows with it. NULL rather than an empty string for "none",
    because an empty string reads as a value: a purchase with no claim looked
    identical to one with a claim when glanced at in the database.
    """
    h = (raw or "").strip().lower()
    return h if _re.fullmatch(r"[0-9a-f]{64}", h) else None


@router.post("/api/store/claim/collect")
def store_claim_collect(secret: str = Query(..., description="the box's claim secret")):
    """Hand a paid purchase's licence back to the box that started it.

    This is the automatic path: the buyer pays and their instance picks the key
    up by itself, with nothing to copy and nothing to type.

    Possession of the secret IS the proof. It never travelled: only its hash
    went out with the checkout, so holding it means being the box that began
    this purchase. That is a different proof from the challenge flow, which
    asks the store to fetch something FROM the box, and which therefore cannot
    work at all for an instance on localhost or behind NAT.

    Answers the same way whether the secret is unknown, the purchase is
    unpaid, or it has no key yet. A caller guessing secrets learns nothing from
    the difference.
    """
    import hashlib
    raw = (secret or "").strip()
    if len(raw) < 32:
        raise HTTPException(400, "A claim secret is required.")
    digest = hashlib.sha256(raw.encode()).hexdigest()

    _purchases_table()
    import db
    with db.connect() as conn:
        row = conn.execute(
            "SELECT reference, product, status, licence_key, instance_id, expires_at "
            "FROM store_purchases p "
            "LEFT JOIN LATERAL (SELECT expires_at FROM store_licences l "
            "                    WHERE l.key = p.licence_key) lic ON true "
            "WHERE p.claim_hash = %s "
            "ORDER BY p.created_at DESC LIMIT 1", (digest,)).fetchone()

    if not row or row["status"] != "paid" or not row["licence_key"]:
        # Not an error: the usual case is simply "not paid yet", and the box
        # polls. Saying which of the three it is would be a guessing oracle.
        return {"ready": False}

    return {
        "ready": True,
        "licence_key": row["licence_key"],
        "product": row["product"],
        "reference": row["reference"],
        "instance_id": row["instance_id"],
        "expires_at": str(row["expires_at"])[:10] if row["expires_at"] else None,
    }


@router.get("/api/store/catalog")
def store_catalog(key: str = Query("", description="Licence key, if the caller has one"),
                  instance: str = Query("", description="the asking instance, for its own prices")):
    """Everything on sale, and, when a key is given, which of it that key owns.

    Deliverability is reported separately from availability: a module listed at a
    price we cannot actually ship is a broken promise, and saying so here is
    cheaper than finding out at download time.

    With `instance`, each bundle on sale also carries `quote`: what THIS
    installation would pay for it today, with what it already paid for the
    bundle's modules taken off the first year."""
    builds = store.available_versions()
    bundles = store.bundles()
    if instance:
        for b in bundles:
            if b.get("price_usd"):
                try:
                    b["quote"] = _public(quote(b["id"], instance))
                except Exception as e:
                    print(f"[store] quote for {b['id']} failed: {e}", flush=True)
    lic = store.licence(key) if key else None
    out = []
    for m in store.catalog():
        mid = m["id"]
        out.append({
            **m,
            "version": builds.get(mid),
            "deliverable": mid in builds,
            "owned": store.owns(key, mid),
        })
    # What core the STORE is running. An instance compares its own against it,
    # which is the only way a self-hosted box can learn that the app itself has
    # moved on: modules announce their versions through the catalogue, and core
    # had no equivalent, so it could sit a year behind in silence.
    import modules as module_system
    return {"store": "EntryStation", **store.terms(),
            # The release NAME plus the build stamp. The name is for people;
            # the stamp is what an instance compares, because a name is a thing
            # somebody has to remember to change and a stamp is not.
            "core": {**_core_build(), "version": module_system.CORE_VERSION},
            "bundles": bundles,
            # Expiry rides along. An instance cannot work this out, its own
            # store_licences table is empty by definition, so without it the
            # box can only say "blocked" and never "your year is up on the 4th".
            "licence": {"valid": bool(lic), "email": lic["email"] if lic else None,
                        "modules": (lic["modules"] if lic else []),
                        "expires_at": (str(lic["expires_at"]) if lic and lic.get("expires_at")
                                       else None),
                        "expired": bool(lic and lic.get("expired"))} if key else None,
            "modules": out}


@router.get("/api/store/download/{module_id}")
def store_download(module_id: str, key: str = Query(""),
                   instance: str = Query("", description="the asking instance's domain or id")):
    """The module archive. Free modules are open; a paid one needs a licence that
    covers it, and the refusal says which so the operator knows what to buy.

    A paid key is also checked against the INSTANCE asking. Binding is what stops
    one purchase serving a hundred boxes, and it only means anything if the
    download consults it. An instance that is not the bound one is refused here,
    not later.

    `instance` is optional so an older client keeps working: an unbound key still
    downloads, and binding then happens the first time a client does send one."""
    if not store.owns(key, module_id):
        raise HTTPException(
            402, f"No licence for {module_id}. Buy it at "
                 f"https://entrystation.com/modules/{module_id}, then enter the "
                 f"licence key in Modules → Licence.")
    # Free modules never carry a key, so there is nothing to bind or check.
    if key and instance:
        if not store.bound_to(key, instance):
            raise HTTPException(403, "This licence key is already in use on another "
                                     "installation. Email arrissa.ai@gmail.com to move it.")
        store.bind(key, instance)          # first use claims it; later uses are idempotent
    z = store.zip_for(module_id)
    if z is None:
        raise HTTPException(404, f"{module_id} is listed but has no published build yet.")
    return FileResponse(z, media_type="application/zip", filename=z.name)


@router.get("/api/store/verify")
def store_verify(key: str = Query(""), instance: str = Query(""),
                 modules: str = Query("", description="comma-separated module ids")):
    """May this installation run these modules? Asked by every installation when it
    starts and when a paid module is installed by hand, so a module copied from
    somewhere else does not run without a licence.

    The same two rules as the download: the licence covers the module, and it is in use
    on THIS installation. An unclaimed key is claimed by its first user, as a download
    does. A key in use elsewhere is never moved from here: moving is the download's
    and the claim's job, and an installation merely starting must not take a licence
    away from the box that bought it."""
    ids = [m.strip() for m in modules.split(",") if m.strip()][:50]
    lic = store.licence(key) if key else None
    here = bool(lic) and bool(instance)
    if here:
        here = store.bound_to(key, instance)
        if here and not store.normalise_instance(store._binding_of(key)[0]):
            here = bool(store.bind(key, instance).get("ok"))
    out = {}
    for mid in ids:
        free = store._is_free(mid)
        out[mid] = {"free": free, "covered": free or (here and store.owns(key, mid))}
    return {"modules": out}


# ── what an instance owns ──────────────────────────────────────────────────────
#
# The lookup that replaces pasting a key. An instance asks "what have I bought?"
# and gets an answer, so a purchase reaches the box that made it without anyone
# copying anything out of an email.
#
# The key itself is the difficulty. A hostname is not a secret, anyone can ask
# about anyone's: and handing a key to whoever names the host would be worse
# than the paste it replaces: MAX_REBINDS lets a key MOVE, so a stolen one does
# not merely copy an entitlement, it takes it away from the buyer.
#
# So the key goes only to a caller that has PROVED it is that host, the way an
# ACME HTTP-01 challenge does, in two steps:
#
#   start: the store mints a CHALLENGE and a CLAIM TOKEN for the host, and
#            returns both. The challenge is meant to be published; the token
#            never leaves the caller.
#   finish: the caller says it has published, and the store fetches
#            https://<host>/api/modules/instance-check to see the challenge
#            there. Only something controlling the host can put it there.
#
# Both halves are needed and that is the whole point. A single step cannot work,
# because whatever the host publishes is by definition public: an attacker could
# read a victim's page and present what they found. The token is what a passer-by
# can never obtain: it was handed to whoever STARTED the claim, and the
# challenge is what a claim-starter can never publish without owning the host.
_CLAIMS: dict = {}                       # token -> {instance, challenge, at}
CLAIM_TTL_S = 300


def _sweep_claims():
    dead = [t for t, c in _CLAIMS.items() if _time.time() - c["at"] > CLAIM_TTL_S]
    for t in dead:
        _CLAIMS.pop(t, None)


@router.post("/api/store/claim/start")
def store_claim_start(instance: str = Query(..., description="the host claiming its purchases")):
    """Begin proving that the caller is `instance`. Publish `challenge`, then finish."""
    inst = _store.normalise_instance(instance)
    if not inst:
        raise HTTPException(400, "Send your instance domain or id.")
    # A generated id proves itself by being known. There is nothing to call back
    # to on a laptop behind NAT, and demanding a routable host there sent every
    # localhost install to type a key by hand, which is the same secret, moved
    # by human hands, for no gain. The id carries 256 bits and is never
    # published, so presenting it is the proof.
    if inst.startswith("es-"):
        _sweep_claims()
        token = _secrets.token_urlsafe(24)
        _CLAIMS[token] = {"instance": inst, "challenge": "", "at": _time.time(),
                          "by_id": True}
        return {"claim_token": token, "challenge": "", "instance": inst,
                "by_id": True, "expires_in": CLAIM_TTL_S}
    if "." not in inst or inst.startswith("localhost"):
        raise HTTPException(400, f"{inst} is not a routable host and is not an instance id, so "
                                 f"there is nowhere to check the claim from here. Update this "
                                 f"instance so it generates an id, or enter the licence key by hand.")
    _sweep_claims()
    token = _secrets.token_urlsafe(24)
    _CLAIMS[token] = {"instance": inst, "challenge": _secrets.token_urlsafe(18),
                      "at": _time.time()}
    return {"claim_token": token, "challenge": _CLAIMS[token]["challenge"],
            "instance": inst, "expires_in": CLAIM_TTL_S}


@router.post("/api/store/claim/finish")
def store_claim_finish(claim_token: str = Query(...)):
    """Check the challenge is live on the host, then hand over what it owns."""
    _sweep_claims()
    claim = _CLAIMS.get(claim_token)
    if not claim:
        raise HTTPException(404, "That claim has expired or was never started. Begin again.")
    host = claim["instance"]
    # Claimed by id: the proof was presenting it, and there is no host to ask.
    if claim.get("by_id"):
        _CLAIMS.pop(claim_token, None)
        lic = _store.licence_for_instance(host)
        if not lic:
            return {"instance": host, "found": False, "modules": [], "licence_key": None,
                    "reason": "Nothing has been bought for this instance yet."}
        return {"instance": host, "found": True, "verified": True, "licence_key": lic["key"],
                "modules": lic["modules"] or [], "email": lic["email"],
                "expires_at": lic["expires_at"], "expired": lic["expired"]}
    try:
        import requests as _rq
        r = _rq.get(f"https://{host}/api/modules/instance-check", timeout=10)
        r.raise_for_status()
        seen = ((r.json() or {}).get("challenge") or "").strip()
    except Exception as e:
        raise HTTPException(400, f"{host} could not be reached to confirm the claim "
                                 f"({type(e).__name__}). It has to be reachable over HTTPS from "
                                 f"the store for this to work; otherwise enter the key by hand.")
    # Constant-time: this comparison decides whether a licence key is handed over.
    if not seen or not _secrets.compare_digest(seen, claim["challenge"]):
        raise HTTPException(403, f"{host} is not serving the challenge that was issued, so this "
                                 f"claim is not proved.")
    _CLAIMS.pop(claim_token, None)                    # one proof, one use

    lic = _store.licence_for_instance(host)
    if not lic:
        return {"instance": host, "found": False, "modules": [], "licence_key": None,
                "reason": "Nothing has been bought for this instance yet."}
    return {"instance": host, "found": True, "verified": True, "licence_key": lic["key"],
            "modules": lic["modules"] or [], "email": lic["email"],
            "expires_at": lic["expires_at"], "expired": lic["expired"]}


@router.get("/api/store/entitlements")
def store_entitlements(instance: str = Query(..., description="the asking instance's domain or id")):
    """What `instance` has bought: never the key, so this is safe to ask openly.

    It is what lets a page say "you own Sentiment, but this box cannot prove it is
    you" instead of showing an unbought module to someone who has paid."""
    inst = _store.normalise_instance(instance)
    if not inst:
        raise HTTPException(400, "Send your instance domain or id.")
    lic = _store.licence_for_instance(inst)
    if not lic:
        return {"instance": inst, "found": False, "modules": [],
                "reason": "Nothing has been bought for this instance yet."}
    return {"instance": inst, "found": True, "modules": lic["modules"] or [],
            "expires_at": lic["expires_at"], "expired": lic["expired"]}


# ── history, handed to a new instance ─────────────────────────────────────────
#
# A module installed today starts with an empty table, and the things these
# modules collect cannot be collected retrospectively: Fed Watch is a running
# series, news is what was published while something was watching. So a fresh
# instance would have the capability and nothing to point it at, and would look
# broken for weeks through no fault of its own.
#
# The store has been gathering all of it anyway. This hands over what it has.
#
# Entitlement is the SAME rule as the download: free modules are open, a paid one
# needs a licence covering it. Data is worth more than the code that fetches it,
# so the two cannot have different answers.
#
# The shape comes from the module's own manifest, `backfill` names the tables
# and the column that says when a row happened, so a module decides what of its
# history is shareable, and core never learns what a fedwatch_snapshot is.
BACKFILL_MAX_ROWS = 20000
_TABLE_OK = _re.compile(r"^[a-z_][a-z0-9_]*$")


@router.get("/api/store/backfill/{module_id}")
def store_backfill(module_id: str, key: str = Query(""), since_days: int = Query(0)):
    """The history this store holds for one module."""
    if not store.owns(key, module_id):
        raise HTTPException(402, f"No licence for {module_id}.")

    import modules as module_system
    path = module_system.MODULES_DIR / module_id
    try:
        spec = (module_system.read_manifest(path).get("backfill") or {})
    except Exception:
        spec = {}
    tables = spec.get("tables") or []
    if not tables:
        return {"module": module_id, "tables": {}, "note": "this module publishes no history"}

    window = since_days or int(spec.get("days") or 0)
    return _collect(tables, window, module_id)


def _collect(tables, window, module_id):
    import db
    out, total = {}, 0
    with db.connect() as conn:
        for t in tables:
            name, since = t.get("table"), t.get("since")
            # The manifest is signed, but a table name reaches SQL as an
            # identifier and cannot be parameterised, so it is checked rather
            # than trusted.
            if not name or not _TABLE_OK.match(name):
                continue
            if since and not _TABLE_OK.match(since):
                continue
            room = max(BACKFILL_MAX_ROWS - total, 0)
            if room == 0:
                break
            if since and window:
                # make_interval, not interval '%s days': the driver binds
                # parameters server-side, so a placeholder inside a quoted
                # literal is never filled in, and Postgres read '$1 days' as ONE
                # day. Every module's "180 days of history" was the last day.
                sql = (f"SELECT * FROM {name} WHERE {since} > now() - make_interval(days => %s) "
                       f"ORDER BY {since} DESC LIMIT %s")
                args = (window, room)
            else:
                sql = f"SELECT * FROM {name} LIMIT %s"
                args = (room,)
            try:
                rows = conn.execute(sql, args).fetchall()
            except Exception as e:
                print(f"[store] backfill {module_id}.{name}: {e}", flush=True)
                continue
            # Everything leaves as a STRING. A timestamp, a numeric and a JSONB
            # column each come back as a different Python type, and the receiving
            # instance would have to know which was which to insert them again.
            # Postgres coerces text to the target column type on the way in, so
            # sending text means neither end needs a type map.
            packed = []
            for r in rows:
                packed.append({k: _as_text(v) for k, v in dict(r).items()})
            out[name] = packed
            total += len(packed)
    return {"module": module_id, "rows": total, "tables": out}


def _as_text(v):
    if v is None:
        return None
    if isinstance(v, (dict, list)):
        return _json.dumps(v)
    if isinstance(v, bool):
        return "true" if v else "false"
    if hasattr(v, "isoformat"):
        return v.isoformat()
    return str(v)


# ── issuing licences (owner only) ──────────────────────────────────────────────
class IssueBody(BaseModel):
    email: str = ""
    modules: list = []          # module ids, or ["*"] for everything
    note: str = ""
    key: str = ""               # blank ⇒ generate one


@router.get("/api/admin/licences")
def list_licences(user=Depends(require_admin)):
    return {"licences": store.licences(),
            "catalog": [{"id": m["id"], "name": m["name"], "price_usd": m["price_usd"]}
                        for m in store.catalog()]}


@router.post("/api/admin/licences")
def issue_licence(body: IssueBody, user=Depends(require_admin)):
    key = (body.key or "").strip() or store.new_key()
    lic = store.issue(key, body.email, body.modules, body.note)
    audit(user["email"], "licence.issue", "licence", key,
          {"email": body.email, "modules": body.modules})
    return {"licence": lic}


@router.delete("/api/admin/licences/{key}")
def revoke_licence(key: str, user=Depends(require_admin)):
    ok = store.revoke(key)
    audit(user["email"], "licence.revoke", "licence", key)
    return {"revoked": ok}


# ── self-service purchase ──────────────────────────────────────────────────────
#
# A Community operator clicks Buy on their own machine and ends up here, on
# entrystation.com, with their instance identity in the query string. They pay,
# and the licence that comes back is already bound to the instance that asked
# for it: so the key they paste is the key their box may use, and nobody has to
# issue anything by hand.
#
# USD prices, ZAR charges: the catalogue is priced in dollars because that is
# what the world reads, and Paystack settles in Rands.
import os
import secrets as _secrets
import time as _time

import paystack
import store as _store

USD_ZAR = float(os.getenv("ENTRYSTATION_USD_ZAR", "18.5"))
SITE = os.getenv("ENTRYSTATION_SITE", "https://entrystation.com")


def _core_build() -> dict:
    try:
        import build_info
        return build_info.describe()
    except Exception:
        return {}


def _purchases_table():
    import db
    with db.connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS store_purchases (
                reference   TEXT PRIMARY KEY,
                product     TEXT NOT NULL,
                email       TEXT NOT NULL,
                instance_id TEXT NOT NULL,
                amount_zar  NUMERIC NOT NULL,
                mode        TEXT NOT NULL,
                status      TEXT NOT NULL DEFAULT 'pending',
                licence_key TEXT,
                created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                paid_at     TIMESTAMPTZ
            )""")
        # Where the buyer came FROM. An instance id says WHICH box owns the
        # licence and nothing at all about how to get back to it, the two are
        # different questions, and answering only the first is why a localhost
        # buyer was left staring at raw JSON.
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS return_url TEXT")
        # How a buying box proves a paid purchase is its own, so it can collect
        # its licence without anybody typing a key.
        #
        # The box mints a secret, keeps it, and sends only sha256(secret) here.
        # Afterwards it presents the secret and gets its key back. The hash is
        # what travels through the browser, so a leaked checkout URL, a browser
        # history or this server's own logs cannot be used to collect: only the
        # box that started the purchase holds the thing that opens it.
        #
        # This exists because the claim flow cannot work for every buyer. That
        # one proves a box by fetching a challenge FROM it, which needs the box
        # to be reachable from the internet, and a self-hosted instance on
        # localhost or behind NAT never is. Those buyers paid and then saw "Not
        # purchased".
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS claim_hash TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS store_purchases_claim_idx "
                     "ON store_purchases (claim_hash)")
        # What a RENEWAL will arrive against. Paystack sends a fresh reference
        # every cycle, so the original purchase cannot be found by it; the
        # customer and the plan are what stay the same, and together they say
        # which licence to extend.
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS customer_code TEXT")
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS subscription_code TEXT")
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS plan_code TEXT")
        conn.execute("CREATE INDEX IF NOT EXISTS idx_purchase_renewal "
                     "ON store_purchases (customer_code, plan_code)")
        # An upgrade's arithmetic, kept on the purchase so what was charged can
        # always be explained afterwards. amount_usd is what the first period
        # cost in dollars (amount_zar is its Rand figure), renew_usd what each
        # renewal costs, credit_usd what came off for modules already paid
        # for, and credited WHICH purchases those were: they are retired when
        # this one is paid, so the same payment can never be credited twice.
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS amount_usd NUMERIC")
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS renew_usd NUMERIC")
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS credit_usd NUMERIC")
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS credited JSONB")
        # When this purchase was last paid for: the first payment, then every
        # renewal. paid_at stays the first, so a module bought two years ago and
        # renewed last month is still inside its paid year by this column.
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS last_paid_at TIMESTAMPTZ")
        # The pay service's id for this purchase's subscription, from
        # subscription.started. Not required (it can be looked up by reference),
        # but it saves the round trip when a bundle replaces this purchase.
        conn.execute("ALTER TABLE store_purchases ADD COLUMN IF NOT EXISTS atp_subscription_id TEXT")
        conn.commit()


def _term_end():
    """When a purchase made now runs out. None = perpetual.

    Read from the catalogue's own `billing` rather than hard-coded, so the file
    that advertises the term is the file that sets it, the two cannot drift into
    quoting "/yr" while issuing a licence that never ends.

    Nothing STOPS at expiry: the module keeps running, and only the right to new
    versions lapses. That is `store.can_update`'s rule, not a second one here."""
    from datetime import datetime, timedelta, timezone
    billing = (_store.terms().get("billing") or "yearly").lower()
    days = {"yearly": 365, "annual": 365, "monthly": 31}.get(billing)
    return datetime.now(timezone.utc) + timedelta(days=days) if days else None


def _priced(product: str):
    """What `product` costs in USD, and what it grants. A bundle grants itself,
    store.owns() already expands a bundle into the modules it covers."""
    for m in _store.catalog():
        if m.get("id") == product:
            return (m.get("price_usd"), [product])
    for b in _store.bundles():
        if b.get("id") == product:
            return (b.get("price_usd"), [product])
    return (None, [])


# ── what a purchase costs THIS installation ────────────────────────────────────
#
# Somebody already paying for a module who then buys a bundle containing it
# would pay for that module twice in one year. The owner's rule (17 Dec 2026):
# what this installation paid for the bundle's modules, in their current paid
# year, comes off the bundle's FIRST year, in full. Every renewal is the
# bundle's renewal price, and the modules bought separately stop renewing once
# the bundle is paid (_supersede_singles), so nothing is billed twice later on.

# Never a free first year by arithmetic: a bundle whose modules are already all
# paid for is refused as "already yours" instead, and anything short of that
# pays at least this.
MIN_FIRST_USD = 1
# Payoneer will not take a charge under this, so below it only the card is offered.
PAYONEER_MIN_USD = 20


def _term_days() -> int:
    billing = (_store.terms().get("billing") or "yearly").lower()
    return {"yearly": 365, "annual": 365, "monthly": 31}.get(billing, 365)


def _paid_usd(row) -> float:
    """What a purchase cost in dollars. Recorded since 17 Dec 2026; before that
    only the Rand figure was kept, and it was always the dollar price at USD_ZAR."""
    if row.get("amount_usd") is not None:
        return round(float(row["amount_usd"]), 2)
    return round(float(row.get("amount_zar") or 0) / USD_ZAR, 2)


def _credit_rows(instance: str, members) -> list:
    """This installation's paid purchases among `members` still inside their
    paid year. One per product, the latest: buying the same thing twice by
    mistake must not take it off twice."""
    if not instance or not members:
        return []
    _purchases_table()
    import db
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT DISTINCT ON (product) reference, product, amount_zar, amount_usd, "
            "       COALESCE(last_paid_at, paid_at) AS paid "
            "FROM store_purchases "
            "WHERE instance_id = %s AND status = 'paid' AND mode <> 'test' "
            "  AND product = ANY(%s) "
            "  AND COALESCE(last_paid_at, paid_at) > now() - make_interval(days => %s) "
            "ORDER BY product, COALESCE(last_paid_at, paid_at) DESC",
            (instance, sorted(members), _term_days())).fetchall()
    return [dict(r) for r in rows]


def _bought_before(instance: str, product: str) -> bool:
    _purchases_table()
    import db
    with db.connect() as conn:
        return bool(conn.execute(
            "SELECT 1 FROM store_purchases WHERE instance_id = %s AND product = %s "
            "AND status IN ('paid', 'superseded') LIMIT 1", (instance, product)).fetchone())


def _covered_already(instance: str, members) -> bool:
    """Does this installation's licence, still running, already cover every
    member? Then there is nothing to sell it."""
    lic = _store.licence_for_instance(instance)
    if not lic or lic.get("expired") or not members:
        return False
    return all(_store.owns(lic["key"], m) for m in members)


def quote(product: str, instance: str = "") -> dict:
    """What `product` costs this installation NOW, and what it renews at.

    Keys starting with "_" are internal (which purchases were credited, by
    reference) and are stripped before anything leaves the server: a purchase
    reference opens its receipt, so it is never shown to anybody."""
    usd, grants = _priced(product)
    renews = _store.renews_usd(product)
    bundle = next((b for b in _store.bundles() if b.get("id") == product), None)
    out = {"product": product, "name": _display_name(product), "on_sale": bool(grants) and bool(usd),
           "list_usd": usd, "price_usd": usd, "renews_usd": renews if renews is not None else usd,
           "credit_usd": 0, "credited": [], "covered": False, "_refs": []}
    inst = _store.normalise_instance(instance)
    if not out["on_sale"] or not bundle or not inst:
        return out
    members = set(bundle.get("includes") or [])

    # The first-year discount is for a first year. Coming back to a bundle this
    # installation has had before is a renewal by another road, priced as one.
    if renews and renews != usd and _bought_before(inst, product):
        out["list_usd"] = out["price_usd"] = renews

    rows = _credit_rows(inst, members)
    names = {m["id"]: m.get("name") or m["id"] for m in _store.catalog()}
    credited = [{"product": r["product"], "name": names.get(r["product"], r["product"]),
                 "paid_usd": _paid_usd(r)} for r in rows]
    credit = round(sum(c["paid_usd"] for c in credited), 2)

    if _covered_already(inst, members) or (members and members <= {r["product"] for r in rows}):
        out.update(covered=True, price_usd=0, credit_usd=credit, credited=credited)
        return out
    if credit:
        first = round(out["list_usd"] - credit, 2)
        if first < MIN_FIRST_USD:
            first = MIN_FIRST_USD
            credit = round(out["list_usd"] - first, 2)
        out.update(price_usd=first, credit_usd=credit, credited=credited,
                   _refs=[r["reference"] for r in rows])
    return out


def _public(q: dict) -> dict:
    return {k: v for k, v in q.items() if not k.startswith("_")}


@router.get("/api/store/quote")
def store_quote(product: str = Query(...), instance: str = Query("")):
    """The price this installation would pay for `product` today, with what
    comes off and why, and what it renews at. What the Buy page shows, and the
    same arithmetic the checkout charges by."""
    q = quote(product, instance)
    if not q["on_sale"] and q["list_usd"] is None:
        raise HTTPException(404, f"No module or bundle called {product!r} is on sale.")
    return _public(q)


# The name on the payment page ("You are paying for ...") where the owner wants
# it to say more than the catalogue name. Checkout only: the Module Store, the
# cards and the licences keep the catalogue name.
CHECKOUT_NAMES = {"mt5-gateway": "MT5 Gateway Data and API Module"}


def _display_name(product: str) -> str:
    """The product's name as a person would recognise it.

    Used for Arrissa Pay's own records and its checkout page, so a payment can
    be reconciled against an order and a buyer can see what they are paying for.
    It is never forwarded to the payment provider. Falls back to the id, because
    an unrecognised id is still better on a receipt than nothing.
    """
    if product in CHECKOUT_NAMES:
        return CHECKOUT_NAMES[product]
    for m in _store.catalog():
        if m.get("id") == product:
            return m.get("name") or product
    for b in _store.bundles():
        if b.get("id") == product:
            return b.get("name") or product
    return product


# ── Arrissa Pay appliers ──────────────────────────────────────────────────────
#
# The store is the SECOND renewal consumer: a module subscription renews the
# licence term, where a hosted tier renews a period and credits. Both have to
# keep working, and both are written as target state rather than a delta, so a
# callback delivered twice changes nothing the second time.

def apply_paid_purchase(reference: str, note: str = "arrissa-pay"):
    """Issue the licence for a store purchase Arrissa Pay has confirmed paid.

    Idempotent: a purchase already paid hands back the key it already has
    instead of minting a second licence for one payment.
    """
    _purchases_table()
    import db
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM store_purchases WHERE reference = %s",
                           (reference,)).fetchone()
    if not row:
        return None
    if row["status"] == "paid" and row["licence_key"]:
        return {"reference": reference, "licence_key": row["licence_key"],
                "product": row["product"], "already": True}

    _, grants = _priced(row["product"])
    expires = _term_end()
    key, lic = _store.grant(row["instance_id"], row["email"], grants,
                            note=f"{note} {reference}", expires_at=expires)
    with db.connect() as conn:
        conn.execute("UPDATE store_purchases SET status='paid', licence_key=%s, paid_at=now(), "
                     "last_paid_at=now() WHERE reference = %s", (key, reference))
        conn.commit()

    # A bundle replaces the modules this installation bought separately: they
    # stop renewing (and the ones credited against this purchase are retired,
    # so they cannot be credited again). After the grant, never before.
    _combine_after(row, reference)

    try:
        import mailer
        appname = mailer.app_name()
        covers = ", ".join(lic.get("modules") or grants)
        until = str(expires)[:10] if expires else ""
        mailer.send_email(
            row["email"], f"Your {appname} licence: {row['product']}",
            f"<p>Thank you for your purchase.</p>"
            f"<p>Your licence key for <strong>{row['product']}</strong> is:</p>"
            f"<p style=\"font-size:18px;letter-spacing:1px\"><strong>{key}</strong></p>"
            + (f"<p>It covers <strong>{covers}</strong>.</p>" if covers else "")
            + (f"<p>Updates are included until <strong>{until}</strong>. What you have "
               f"installed keeps working after that; renewing resumes new versions.</p>"
               if until else ""))
        print(f"[store] licence email sent to {row['email']} for {reference}", flush=True)
    except Exception as e:
        print(f"[store] licence email FAILED for {reference}: {e}", flush=True)

    print(f"[store] granted {row['product']} for {row['instance_id'][:16]} "
          f"until {until or 'perpetual'}", flush=True)
    return {"reference": reference, "licence_key": key, "product": row["product"]}


def extend_purchase(reference: str, period_end=None):
    """A module subscription renewed: push the licence term out.

    `expires_at` only ever moves outward (see store.grant), and the date is
    absolute, so re-applying the same renewal is a no-op rather than a second year.
    """
    _purchases_table()
    import db
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM store_purchases WHERE reference = %s",
                           (reference,)).fetchone()
    if not row:
        return None
    _, grants = _priced(row["product"])
    expires = period_end or _term_end()
    key, lic = _store.grant(row["instance_id"], row["email"], grants,
                            note=f"renewal {reference}", expires_at=expires)
    with db.connect() as conn:
        conn.execute("UPDATE store_purchases SET last_paid_at = now() WHERE reference = %s",
                     (reference,))
        conn.commit()
    _renewal_email(row["email"], row["product"], lic.get("expires_at"),
                   int(float(row["amount_zar"]) * 100) if row.get("amount_zar") else None,
                   kind="module")
    print(f"[store] renewed {row['product']} for {row['instance_id'][:16]} "
          f"until {lic.get('expires_at')}", flush=True)
    return {"reference": reference, "product": row["product"], "expires_at": lic.get("expires_at")}


def purchase_exists(reference: str) -> bool:
    _purchases_table()
    import db
    with db.connect() as conn:
        return bool(conn.execute("SELECT 1 FROM store_purchases WHERE reference = %s",
                                 (reference,)).fetchone())


# ── every buyer's licence key (cloud owner only) ───────────────────────────────
#
# Support's first question is "what is my key?", and the only place it lived was
# the receipt page and a cell at the end of a transaction row. This reads every
# key with who holds it, what it unlocks and which payments bought it.
#
# Cloud only, by two locks: require_console 404s on a single-user box, and the
# edition check refuses outright, because on Community everyone is the owner and
# require_admin alone would let them through. Every view is written to the audit
# log, since this is the one admin page that shows a credential in full.
@router.get("/api/admin/licence-keys")
def admin_licence_keys(user=Depends(require_console)):
    import edition
    if edition.is_community():
        raise HTTPException(404, "Not available on this installation.")
    _purchases_table()
    _store._ensure_table()
    import db
    with db.connect() as conn:
        rows = conn.execute("""
            SELECT l.key, l.email, l.modules, l.note, l.instance_id, l.expires_at, l.revoked_at,
                   l.created_at, l.bound_at,
                   (SELECT trim(coalesce(u.first_name, '') || ' ' || coalesce(u.last_name, ''))
                      FROM users u WHERE lower(u.email) = lower(l.email) LIMIT 1) AS name,
                   coalesce((SELECT json_agg(json_build_object(
                                 'reference', p.reference, 'product', p.product, 'amount_zar', p.amount_zar,
                                 'mode', p.mode, 'status', p.status, 'paid_at', p.paid_at)
                               ORDER BY p.created_at)
                               FROM store_purchases p WHERE p.licence_key = l.key), '[]'::json) AS purchases
              FROM store_licences l
             ORDER BY l.created_at DESC""").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d["status"] = ("revoked" if d["revoked_at"] else
                       "expired" if d["expires_at"] and d["expires_at"] < _dt_now() else "active")
        out.append(d)
    audit(user["email"], "licence.view_keys", "licence", None, {"count": len(out)})
    return {"licences": out,
            "totals": {"count": len(out),
                       "active": sum(1 for d in out if d["status"] == "active"),
                       "expired": sum(1 for d in out if d["status"] == "expired"),
                       "revoked": sum(1 for d in out if d["status"] == "revoked"),
                       "bought": sum(1 for d in out if d["purchases"])}}


def _dt_now():
    from datetime import datetime, timezone
    return datetime.now(timezone.utc)


# ── every payment, in one place (owner only) ───────────────────────────────────
#
# Money arrives through two doors, a module bought from the store, and a plan or
# credit top-up bought inside the app, and until now each could only be read in
# its own table. That is fine for reconciling one payment and useless for the
# question anyone actually asks, which is "what came in, and did the buyer get
# what they paid for?".
#
# So both are read into ONE shape. `delivered` is the part worth having: a
# payment whose licence never issued, or whose plan never applied, is the failure
# that matters, and it is invisible in a list of amounts.
@router.get("/api/admin/transactions")
def admin_transactions(limit: int = Query(200, le=1000),
                       kind: str = Query("", description="module | subscription | topup"),
                       user=Depends(require_admin)):
    _purchases_table()
    import db
    rows = []
    with db.connect() as conn:
        for r in conn.execute(
                "SELECT * FROM store_purchases ORDER BY created_at DESC LIMIT %s",
                (limit,)).fetchall():
            rows.append({
                "kind": "module", "reference": r["reference"], "what": r["product"],
                "email": r["email"], "instance": r["instance_id"],
                "amount_zar": float(r["amount_zar"] or 0), "amount_usd": None,
                "mode": r["mode"], "provider": "paystack", "status": r["status"],
                "created_at": r["created_at"], "paid_at": r["paid_at"],
                # A paid module with no key is the exact failure this page exists
                # to surface: charged, and nothing to show for it.
                "delivered": bool(r["licence_key"]), "detail": r["licence_key"] or "",
            })
        # billing_transactions predates the store and may not exist on a fresh
        # Community box, which has no plans to sell at all.
        try:
            for r in conn.execute(
                    "SELECT t.*, u.email FROM billing_transactions t "
                    "JOIN users u ON u.id = t.user_id "
                    "ORDER BY t.created_at DESC LIMIT %s", (limit,)).fetchall():
                rows.append({
                    "kind": r["kind"], "reference": r["reference"],
                    "what": r["plan"] or r["pack"] or r["kind"],
                    "email": r["email"], "instance": None,
                    "amount_zar": float(r["amount_zar"] or 0),
                    "amount_usd": float(r["amount_usd"] or 0),
                    # billing_transactions records the PROVIDER, never which
                    # Paystack environment it went through, so mode is unknown
                    # here rather than "paystack", which would read as live.
                    "mode": None, "provider": r["provider"], "status": r["status"],
                    "created_at": r["created_at"], "paid_at": r["completed_at"],
                    "delivered": r["status"] == "success",
                    "detail": f"{r['interval'] or ''} {r['credits'] or ''}".strip(),
                })
        except Exception as e:
            print(f"[store] transactions: no billing history readable: {e}", flush=True)

    if kind:
        rows = [r for r in rows if r["kind"] == kind]
    rows.sort(key=lambda r: r["created_at"], reverse=True)
    rows = rows[:limit]

    paid = [r for r in rows if r["status"] in ("paid", "success")]
    # Test money is not money. One total covering both would be the single figure
    # on this page nobody could trust, and the first test card run is about to
    # put rows in this table, so they are counted apart from the start.
    return {
        "transactions": rows,
        "totals": {
            "count": len(rows),
            "paid": len(paid),
            "pending": len([r for r in rows if r["status"] == "pending"]),
            "zar": round(sum(r["amount_zar"] or 0 for r in paid if r["mode"] != "test"), 2),
            "zar_test": round(sum(r["amount_zar"] or 0 for r in paid if r["mode"] == "test"), 2),
            # The one number that should always be zero.
            "undelivered": len([r for r in paid if not r["delivered"]]),
        },
    }


def _receipt_page(*, key, product, instance, back, modules, email, expires, reference):
    """What somebody sees the moment their payment goes through.

    Built here rather than in the app because the buyer is not in the app, they
    are on Paystack's return leg, on entrystation.com, and the instance they own
    may not even be reachable from this browser. So it is one self-contained
    page: no stylesheet to fetch, no script to block, nothing that can fail on
    the one screen where a person has just handed over money.

    The key is the thing on it. It is set in a monospace block at a size that
    survives being read aloud down a phone, with a copy button that reports back,
    and it is selectable, a receipt you cannot copy from is a receipt that
    failed. Everything else is secondary and reads as such.

    The instance id is NOT on it. It is the mechanism by which a licence binds to
    a box, and a buyer has no decision to make with it, it travels on the link
    by itself. Printing it on a receipt only invites somebody to reason about how
    the binding works, which is not a conversation a receipt should start.
    """
    from fastapi.responses import HTMLResponse
    import html as _html

    e = _html.escape
    covers = ", ".join(modules or []) or product
    back_btn = (f'<a class="btn primary" href="{e(back)}/modules?licence_key={e(key)}'
                f'&amp;bought={e(product)}">Return to your instance</a>') if back else ""
    return HTMLResponse(f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Payment complete · EntryStation</title>
<style>
  :root {{ color-scheme: light dark; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh; display: flex; align-items: center; justify-content: center;
    padding: 24px; background: #0b0b0c; color: #f4f4f5;
    font: 15px/1.6 -apple-system, BlinkMacSystemFont, "Segoe UI", Inter, system-ui, sans-serif;
  }}
  @media (prefers-color-scheme: light) {{ body {{ background: #fff; color: #101010; }} }}
  .card {{ width: 100%; max-width: 560px; }}
  .tick {{
    width: 44px; height: 44px; border-radius: 50%; display: grid; place-items: center;
    background: #16a34a; color: #fff; font-size: 22px; margin-bottom: 18px;
  }}
  h1 {{ margin: 0 0 6px; font-size: 25px; letter-spacing: -0.02em; }}
  .sub {{ margin: 0 0 26px; opacity: .65; font-size: 14px; }}
  .label {{ font-size: 11.5px; text-transform: uppercase; letter-spacing: .09em; opacity: .55; margin-bottom: 7px; }}
  .keyrow {{ display: flex; gap: 8px; align-items: stretch; }}
  .key {{
    flex: 1; min-width: 0; padding: 15px 16px; border-radius: 10px;
    background: #1a1a1d; border: 1px solid #2c2c31;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 19px; letter-spacing: .06em; overflow-wrap: anywhere; user-select: all;
  }}
  @media (prefers-color-scheme: light) {{
    .key {{ background: #f6f6f7; border-color: #e2e2e5; }}
  }}
  .btn {{
    display: inline-flex; align-items: center; justify-content: center; gap: 7px;
    padding: 0 18px; min-height: 46px; border-radius: 10px; border: 1px solid #2c2c31;
    background: transparent; color: inherit; font: inherit; font-weight: 600;
    cursor: pointer; text-decoration: none; white-space: nowrap;
  }}
  @media (prefers-color-scheme: light) {{ .btn {{ border-color: #d6d6da; }} }}
  .btn.primary {{ background: #f4f4f5; color: #0b0b0c; border-color: #f4f4f5; }}
  @media (prefers-color-scheme: light) {{ .btn.primary {{ background: #101010; color: #fff; border-color: #101010; }} }}
  .btn:active {{ transform: translateY(1px); }}
  .actions {{ display: flex; gap: 10px; flex-wrap: wrap; margin: 24px 0 0; }}
  .facts {{ margin: 26px 0 0; padding: 16px 0 0; border-top: 1px solid #232327; font-size: 13.5px; }}
  @media (prefers-color-scheme: light) {{ .facts {{ border-color: #ebebee; }} }}
  .facts div {{ display: flex; gap: 12px; padding: 4px 0; }}
  .facts dt {{ opacity: .55; min-width: 96px; }}
  .facts dd {{ margin: 0; overflow-wrap: anywhere; }}
  .note {{ margin: 20px 0 0; padding: 13px 15px; border-radius: 10px;
           background: #14331f; color: #b7f7cf; font-size: 13.5px; }}
  @media (prefers-color-scheme: light) {{ .note {{ background: #eaf8f0; color: #14532d; }} }}
  code {{ font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 12.5px; }}
</style></head>
<body><div class="card">
  <div class="tick">&check;</div>
  <h1>Payment complete</h1>
  <p class="sub">{e(covers)} is now licensed to this installation.</p>

  <div class="label">Licence key</div>
  <div class="keyrow">
    <div class="key" id="k">{e(key)}</div>
    <button class="btn" id="c">Copy</button>
  </div>

  <div class="note">
    You should not need this. The installation it belongs to checks in with the
    store on its own and activates it, usually within a few minutes. Keep it in
    case you move to another server.
  </div>

  <div class="actions">
    {back_btn}
    <a class="btn" href="https://entrystation.com/modules">Browse modules</a>
  </div>

  <dl class="facts">
    <div><dt>Covers</dt><dd>{e(covers)}</dd></div>
    {f'<div><dt>Updates until</dt><dd>{e(expires)}</dd></div>' if expires else ''}
    <div><dt>Receipt to</dt><dd>{e(email)}</dd></div>
    <div><dt>Reference</dt><dd><code>{e(reference)}</code></dd></div>
  </dl>
</div>
<script>
  document.getElementById('c').onclick = function () {{
    var t = document.getElementById('k').textContent;
    navigator.clipboard.writeText(t).then(function () {{
      var b = document.getElementById('c'); b.textContent = 'Copied';
      setTimeout(function () {{ b.textContent = 'Copy'; }}, 1800);
    }});
  }};
</script>
</body></html>""")


def _safe_return(raw: str) -> str:
    """Where we are willing to send a buyer after they pay.

    A URL supplied by whoever started the checkout and then handed to a browser
    is an open redirect unless something decides what is allowed. Two things are:

    A LOOPBACK address, because it can only ever mean the buyer's own machine.
    Redirecting a victim to their own localhost gains an attacker nothing, and
    refusing it is what left every local install reading raw JSON.

    An https host, because that is the shape a real instance has and the scheme
    a licence key may travel over. Plain http to somebody else's server would
    put the key on the wire in clear.
    """
    from urllib.parse import urlparse
    raw = (raw or "").strip()
    if not raw:
        return ""
    try:
        u = urlparse(raw)
    except Exception:
        return ""
    host = (u.hostname or "").lower()
    loopback = host in ("localhost", "127.0.0.1", "::1", "0.0.0.0")
    if u.scheme == "http" and loopback:
        return raw
    if u.scheme == "https" and host and "." in host:
        return raw
    return ""


def _supersede_singles(instance: str, product: str, mode: str, keep_ref: str) -> list:
    """Buying all-access ends the subscriptions it replaces.

    Otherwise the bundle is bought and every individual module goes on billing
    beside it: the customer pays twice for the same thing, every year, and the
    only way they find out is a statement. That is not a subscription somebody
    forgot to cancel; it is one this store kept charging after selling them its
    replacement.

    Only what the new product actually covers is cancelled, and only for this
    instance. Never fatal: a bundle that has been paid for must not fail to
    apply because a payment service was slow to answer.

    Both ways a single may have been bought are handled. Through Arrissa Pay
    (every purchase since 15 Dec 2026) the pay service holds the subscription
    and is asked by our reference; it used to be skipped entirely, because only
    rows with a Paystack subscription code were looked at, and every Arrissa Pay
    purchase has none, so buying Everything left the singles renewing beside
    it. Direct Paystack rows are disabled at Paystack as before.

    A purchase is marked superseded only once nothing of it can renew, so a
    failure leaves it as it was, to be seen and stopped by hand."""
    # What this product REPLACES, which is not what it grants. `_priced` returns
    # the grant token: all-access grants "all-access", and ownership expands
    # that at read time, so asking it what a bundle covers answers with the
    # bundle's own name and nothing is ever superseded.
    covered = set()
    for b in _store.bundles():
        if b["id"] == product:
            covered = set(b.get("includes") or [])
            break
    if not covered:
        return []                      # a single module supersedes nothing

    import db
    ended = []
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT reference, product, mode, subscription_code, atp_subscription_id "
            "FROM store_purchases WHERE instance_id = %s AND status = 'paid' "
            "AND reference <> %s", (instance, keep_ref)).fetchall()

    for r in rows:
        # A bundle covers the singles inside it. It does not cover another
        # bundle somebody also holds, and cancelling that would take away
        # something they are still paying for separately.
        if r["product"] == product or r["product"] not in covered:
            continue
        try:
            if r["mode"] == "atp":
                import arrissa_pay
                for s in arrissa_pay.subscriptions_for(r["reference"]):
                    if s.get("status") == "cancelled" or s.get("cancel_at_period_end"):
                        continue
                    arrissa_pay.cancel_subscription(s["subscription_id"])
            elif r["subscription_code"]:
                subs = paystack.customer_subscriptions_by_code(r["subscription_code"], r["mode"])
                token = (subs or {}).get("email_token")
                if not token:
                    print(f"[store] no email token for {r['subscription_code']}, cannot disable",
                          flush=True)
                    continue
                paystack.disable_subscription(r["subscription_code"], token, r["mode"])
            # else: a one-off with nothing that renews. Retired all the same, so
            # it cannot be credited against another purchase.
            with db.connect() as conn:
                conn.execute("UPDATE store_purchases SET status='superseded' WHERE reference=%s",
                             (r["reference"],))
                conn.commit()
            ended.append(r["product"])
        except Exception as e:
            # Logged loudly: a subscription that should have stopped and did not
            # is money leaving somebody's account for nothing.
            print(f"[store] COULD NOT CANCEL {r['product']} ({r['reference']}): {e}",
                  flush=True)
    return ended


def _combine_after(row: dict, reference: str) -> list:
    """After a bundle is paid: stop what it replaces, and tell the buyer.

    Shared by both payment paths so neither can forget it. Never raises: the
    purchase is paid and granted whatever happens here."""
    try:
        ended = _supersede_singles(row["instance_id"], row["product"], row["mode"], reference)
    except Exception as e:
        print(f"[store] supersede after {reference} failed: {e}", flush=True)
        return []
    if not ended:
        return []
    print(f"[store] {row['product']} superseded: {', '.join(ended)}", flush=True)
    try:
        import mailer
        names = {m["id"]: m.get("name") or m["id"] for m in _store.catalog()}
        what = ", ".join(names.get(p, p) for p in ended)
        mailer.send_email(
            row["email"], f"Your {mailer.app_name()} modules are now in one",
            f"<p><strong>{_display_name(row['product'])}</strong> now covers {what}.</p>"
            f"<p>{what} will not renew on {'its' if len(ended) == 1 else 'their'} own any "
            f"more, so you are not billed for the same thing twice. Nothing you installed "
            f"is affected.</p>")
    except Exception as e:
        print(f"[store] supersede email failed: {e}", flush=True)
    return ended


def record_subscription(app_reference: str, subscription_id) -> None:
    """Remember the pay service's subscription id for a purchase (from
    subscription.started). Saves a lookup later; never required."""
    if not app_reference or not subscription_id:
        return
    _purchases_table()
    import db
    with db.connect() as conn:
        conn.execute("UPDATE store_purchases SET atp_subscription_id = %s "
                     "WHERE reference = %s AND atp_subscription_id IS NULL",
                     (str(subscription_id), app_reference))
        conn.commit()


def renewal_due(app_reference: str, body: dict) -> bool:
    """A Payoneer renewal needs paying: send the buyer the link.

    Payoneer cannot charge a card on file, so the pay service mints a payment
    link before the year runs out and hands it to us to pass on. Nobody was
    passing it on: the event was ignored, so every Payoneer licence would have
    lapsed at the end of its first year without the buyer being asked. Returns
    whether an email was sent."""
    url = (body or {}).get("renewal_url") or ""
    if not url.startswith("https://"):
        return False
    _purchases_table()
    import db
    with db.connect() as conn:
        row = conn.execute("SELECT product, email, renew_usd FROM store_purchases "
                           "WHERE reference = %s", (app_reference,)).fetchone()
    if not row or not row["email"]:
        return False
    try:
        import mailer
        app = mailer.app_name()
        name = _display_name(row["product"])
        when = str(body.get("current_period_end") or "")[:10]
        amount = body.get("charged_amount_minor")
        cur = (body.get("charged_currency") or "USD").upper()
        price = (f"${int(amount) / 100:,.2f}" if cur == "USD" and amount
                 else (f"{int(amount) / 100:,.2f} {cur}" if amount else ""))
        mailer.send_email(
            row["email"], f"Renew your {app} {name}",
            f"<p>Your <strong>{name}</strong> year "
            + (f"ends on <strong>{when}</strong>" if when else "is nearly up") + ".</p>"
            + f"<p>To keep receiving updates for another year"
            + (f" ({price})" if price else "") + ", pay here:</p>"
            + f"<p><a href=\"{url}\">{url}</a></p>"
            + "<p>If you do not renew, what you have installed keeps working; only new "
              "versions stop.</p>")
        print(f"[store] renewal link sent for {app_reference}", flush=True)
        return True
    except Exception as e:
        print(f"[store] renewal link email for {app_reference} failed: {e}", flush=True)
        return False


def _renewal_email(to, what, until, amount_kobo=None, kind="module", credits=None):
    """Tell them it renewed, before the statement does.

    A silent renewal is the one people resent, the charge appears on a card
    and nothing explains it. This is short on purpose: what renewed, until when,
    and how to stop it. Never fatal: a licence that has been extended must not
    be un-extended because a mail server was down."""
    try:
        import mailer
        app = mailer.app_name()
        rands = f"R{int(amount_kobo) / 100:,.2f}" if amount_kobo else None
        when = str(until)[:10] if until else ""
        noun = "module" if kind == "module" else "plan"
        mailer.send_email(
            to, f"Your {app} {noun} has renewed",
            f"<p><strong>{what}</strong> renewed for another year.</p>"
            + (f"<p>Charged {rands}.</p>" if rands else "")
            + (f"<p>It runs until <strong>{when}</strong>.</p>" if when else "")
            + (f"<p>Your credits are topped up to <strong>{credits:,}</strong>.</p>"
               if credits else "")
            + ("<p>Nothing to do. Updates and new versions carry on as they were.</p>"
               if kind == "module" else "")
            + "<p>To stop it renewing, cancel from your billing page before the next date "
              "above. What you have keeps working either way.</p>")
    except Exception as e:
        print(f"[store] renewal email to {to} failed: {type(e).__name__}: {e}", flush=True)


@router.post("/api/store/paystack/webhook")
async def paystack_webhook(request: Request):
    """Paystack telling us a subscription renewed.

    Without this, a renewal takes the money and extends nothing: the card is
    charged every year and the licence expires anyway, which is the worst
    possible version of a subscription and the one a customer notices last.

    The signature is checked before the body is trusted at all. This endpoint is
    public by necessity: Paystack cannot log in, so an unsigned POST here
    would otherwise be a way to extend anybody's licence for free.
    """
    import hashlib
    import hmac
    import json as _json

    raw = await request.body()
    sig = request.headers.get("x-paystack-signature") or ""

    # Which mode signed it is not stated, so both are tried. A test key must
    # never be able to extend a live licence, so the mode that verified is the
    # mode the rest of this runs in.
    mode = None
    for m in ("live", "test"):
        secret = paystack.secret_key(m)
        if not secret:
            continue
        want = hmac.new(secret.encode(), raw, hashlib.sha512).hexdigest()
        if hmac.compare_digest(want, sig):
            mode = m
            break
    if not mode:
        raise HTTPException(401, "bad signature")

    try:
        body = _json.loads(raw)
    except Exception:
        return {"ok": True}                      # nothing to do, and nothing to retry

    event = body.get("event") or ""
    data = body.get("data") or {}
    if event != "charge.success":
        # subscription.create arrives with the first payment, which the callback
        # already handled; disable/not_renew are the customer's business and
        # take effect by the licence simply not being extended.
        return {"ok": True, "ignored": event}

    plan = data.get("plan") or {}
    plan_code = plan.get("plan_code") if isinstance(plan, dict) else plan
    customer = (data.get("customer") or {}).get("customer_code")
    if not plan_code or not customer:
        return {"ok": True, "ignored": "not a subscription charge"}

    import db
    _purchases_table()
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM store_purchases WHERE customer_code=%s AND plan_code=%s "
            "AND status='paid' ORDER BY created_at LIMIT 1", (customer, plan_code)).fetchone()

    if row:
        usd, grants = _priced(row["product"])
        key, lic = _store.grant(row["instance_id"], row["email"], grants,
                                note=f"renewal {data.get('reference')}", expires_at=_term_end())
        with db.connect() as conn:
            conn.execute("UPDATE store_purchases SET last_paid_at = now() WHERE reference = %s",
                         (row["reference"],))
            conn.commit()
        print(f"[store] renewed {row['product']} for {row['instance_id'][:16]} "
              f"until {lic.get('expires_at')}", flush=True)
        _renewal_email(row["email"], row["product"], lic.get("expires_at"),
                       data.get("amount"), kind="module")
        return {"ok": True, "renewed": row["product"]}

    # Not a store product, so it is one of the hosted TIERS. They subscribe
    # through Paystack too and nothing was applying their renewals either: the
    # period was written once at purchase and never moved, so a paying customer
    # was locked out on the original date.
    try:
        import billing
        done = billing.renew_subscription(customer_code=customer,
                                          subscription_code=data.get("subscription_code"),
                                          reference=data.get("reference"))
    except Exception as e:
        print(f"[billing] renewal failed: {e}", flush=True)
        done = None
    if done:
        print(f"[billing] renewed {done['plan']} for {done['user_id']} "
              f"until {done['renews_at']}", flush=True)
        try:
            with db.connect() as conn:
                u = conn.execute("SELECT email FROM users WHERE id = %s",
                                 (done["user_id"],)).fetchone()
            if u:
                _renewal_email(u["email"], done["plan"], done["renews_at"],
                               data.get("amount"), kind="plan", credits=done["credits"])
        except Exception as e:
            print(f"[billing] renewal email failed: {e}", flush=True)
        return {"ok": True, "renewed": done["plan"], "kind": "plan"}

    # Logged rather than swallowed: it means somebody is paying for something
    # this server cannot credit them for.
    print(f"[store] renewal for {plan_code} / {customer} matched nothing", flush=True)
    return {"ok": True, "unmatched": True}


@router.get("/api/store/checkout")
def store_checkout(product: str = Query(..., description="module or bundle id"),
                   instance: str = Query(..., description="the buying instance's domain or id"),
                   email: str = Query(..., description="where the key is sent"),
                   return_url: str = Query("", description="where to send the buyer back to"),
                   claim_hash: str = Query("", description="sha256 of the box's claim secret")):
    """Begin a purchase. Returns the Paystack URL to send the buyer to."""
    inst = _store.normalise_instance(instance)
    if not inst:
        raise HTTPException(400, "Send your instance domain or id, your Settings page shows it.")
    if "@" not in (email or ""):
        raise HTTPException(400, "A valid email is required, the licence key is sent to it.")

    usd, grants = _priced(product)
    if not grants:
        raise HTTPException(404, f"No module or bundle called {product!r}")
    if usd is None:
        raise HTTPException(400, f"{product} is not on sale on its own right now.")
    if not usd:
        raise HTTPException(400, f"{product} is free: install it without paying.")

    # The price for THIS installation: what it already paid for the bundle's
    # modules this year comes off the first year, and the renewals are the
    # bundle's renewal price. The same arithmetic the Buy page showed.
    q = quote(product, inst)
    if q["covered"]:
        raise HTTPException(400, f"Everything in {q['name']} is already yours on this installation.")
    usd = float(q["price_usd"])
    renews = float(q["renews_usd"] if q["renews_usd"] is not None else usd)

    import config
    import arrissa_pay

    atp = config.BILLING_PROVIDER == "atp" and arrissa_pay.configured()
    mode = "atp" if atp else paystack.get_mode()
    if not atp and not paystack.configured(mode):
        raise HTTPException(503, "Payments are not configured on this server.")

    zar = round(usd * USD_ZAR, 2)
    renew_zar = round(renews * USD_ZAR, 2)
    differs = renew_zar != zar
    ref = f"es_{int(_time.time())}_{_secrets.token_hex(5)}"
    _purchases_table()
    import db
    from psycopg.types.json import Json
    with db.connect() as conn:
        conn.execute("INSERT INTO store_purchases (reference, product, email, instance_id, "
                     "amount_zar, mode, return_url, claim_hash, amount_usd, renew_usd, "
                     "credit_usd, credited) "
                     "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                     (ref, product, email.lower().strip(), inst, zar, mode,
                      _safe_return(return_url), _clean_hash(claim_hash), usd, renews,
                      q["credit_usd"] or None, Json(q["_refs"]) if q["_refs"] else None))
        conn.commit()
    if q["credit_usd"]:
        print(f"[store] {product} for {inst[:16]}: {usd:g} USD first year "
              f"({q['credit_usd']:g} already paid), renews at {renews:g}", flush=True)

    if atp:
        # Through Arrissa Pay the provider sees a meaningless reference, no
        # metadata and no URL of ours. This path existed to send the provider
        # `metadata={"product": ..., "instance_id": ...}` and a callback_url on
        # this domain — the product and the customer's own instance, handed over
        # on every purchase. None of it leaves here now.
        # Payoneer is offered only for a first charge it will accept.
        payoneer = usd >= PAYONEER_MIN_USD
        try:
            intent = arrissa_pay.create_intent(
                app_reference=ref,
                amount_zar=zar,
                # `usd` is the catalogue price; Payoneer collects it in dollars
                # while Paystack collects `zar`. The store quotes annual licences,
                # so this is the yearly figure, matching `zar`.
                amount_usd=usd if payoneer else None,
                kind="subscription",          # the catalogue quotes /yr: it renews
                interval="annually",
                email=email.lower().strip(),
                return_url=_safe_return(return_url) or f"{SITE}/modules",
                idempotency_key=ref,
                # Held by Arrissa Pay, shown on its checkout page and in its
                # dashboard, and never passed to the provider.
                description=f"{_display_name(product)} (annual licence)",
                product_code=product,
                # What every renewal charges, when that is not what is charged
                # now: an upgrade's first year, or a first-year-only discount.
                recurring_amount_zar=renew_zar if differs else None,
                recurring_amount_usd=renews if differs and payoneer else None,
            )
        except arrissa_pay.PayError as e:
            print(f"[store] arrissa-pay checkout failed: {e}", flush=True)
            # NOT a 502. Cloudflare throws away the body of a 502 from the origin
            # and substitutes its own error page, so the buyer's browser received
            # "<!DOCTYPE html..." where it expected JSON and showed a parser
            # error instead of a reason. A 4xx is passed through untouched.
            raise HTTPException(
                400 if e.is_our_fault else 503,
                "Payments are temporarily unavailable. Please try again in a moment.",
            )
        return {"authorization_url": intent["checkout_url"], "reference": ref,
                "product": product, "instance_id": inst, "price_usd": usd,
                "renews_usd": renews, "credit_usd": q["credit_usd"],
                "amount_zar": zar, "mode": intent.get("mode"), "provider": "arrissa-pay"}

    # A PLAN, so it renews. Sold as a one-off charge a licence lapses in
    # silence: the buyer keeps what they installed, stops receiving new
    # versions, and finds out months later when something they wanted was
    # published and never arrived.
    #
    # Falls back to a single charge when no plan exists yet, because a store
    # that cannot sell is worse than one that sells without renewing, and the
    # plans are created by an admin action that may not have been run.
    #
    # And when the first year is priced differently from the renewals: a
    # Paystack plan charges its own amount, so on this direct path (the
    # fallback, used only without Arrissa Pay) such a purchase is a single
    # charge and the buyer renews by buying again. Arrissa Pay does it properly.
    plan = None if differs else paystack.plan_code(mode, f"module:{product}", "annual")
    out = paystack.initialize(
        email=email.lower().strip(), amount_zar=zar, reference=ref,
        callback_url=f"{SITE}/api/store/checkout/verify",
        plan=plan or None,
        metadata={"product": product, "instance_id": inst, "grants": grants}, mode=mode)
    return {"authorization_url": out.get("authorization_url"), "reference": ref,
            "product": product, "instance_id": inst, "price_usd": usd, "amount_zar": zar,
            "mode": mode}


@router.get("/api/store/checkout/verify")
def store_checkout_verify(reference: str = Query(...)):
    """Paystack sends the buyer back here. Verify, then issue the key.

    Idempotent on purpose: a buyer refreshing this page, or Paystack retrying,
    must not mint a second licence for one payment, so a purchase already
    marked paid returns the key it already has."""
    _purchases_table()
    import db
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM store_purchases WHERE reference = %s",
                           (reference,)).fetchone()
    if not row:
        raise HTTPException(404, "Unknown payment reference.")
    if row["status"] == "paid" and row["licence_key"]:
        # A refresh, or Paystack retrying. Same page, same key, not a second
        # licence, and not the JSON this used to fall back to.
        back = _safe_return(row.get("return_url") or "")
        if back:
            from fastapi.responses import RedirectResponse
            from urllib.parse import urlencode
            q = urlencode({"licence_key": row["licence_key"], "bought": row["product"]})
            return RedirectResponse(f"{back.rstrip('/')}/modules?{q}", status_code=303)
        return _receipt_page(key=row["licence_key"], product=row["product"],
                             instance=row["instance_id"], back=back, modules=[],
                             email=row["email"], expires="", reference=reference)

    data = paystack.verify(reference, mode=row["mode"])
    if (data.get("status") or "").lower() != "success":
        return {"status": data.get("status") or "failed", "reference": reference,
                "message": "That payment did not complete. Nothing was charged for it."}

    # Trust OUR record of what was bought, not the metadata that came back: the
    # reference we created is the thing we control.
    _, grants = _priced(row["product"])
    # The catalogue quotes "/yr" on every price, so a purchase buys a YEAR. It
    # used to issue a perpetual licence, which is not what the buyer was shown,
    # and lapsing costs them nothing they paid for: `store.can_update` keeps the
    # installed module running for good and ends only the supply of new versions.
    expires = _term_end()
    key, lic = _store.grant(row["instance_id"], row["email"], grants,
                            note=f"paystack {reference} ({row['mode']})", expires_at=expires)
    bound = {"ok": True}

    with db.connect() as conn:
        conn.execute("UPDATE store_purchases SET status='paid', licence_key=%s, paid_at=now(), "
                     "last_paid_at=now(), "
                     "customer_code=%s, subscription_code=%s, plan_code=%s WHERE reference=%s",
                     (key,
                      ((data.get("customer") or {}).get("customer_code")),
                      data.get("subscription_code"),
                      ((data.get("plan") or {}) if isinstance(data.get("plan"), dict) else {})
                      .get("plan_code") or (data.get("plan") if isinstance(data.get("plan"), str) else None),
                      reference))
        conn.commit()
    try:
        import mailer
        app = mailer.app_name()
        covers = ", ".join(lic["modules"] or grants)
        until = str(expires)[:10] if expires else ""
        mailer.send_email(
            row["email"], f"Your {app} licence: {row['product']}",
            f"<p>Thank you for your purchase.</p>"
            f"<p>Your licence key for <strong>{row['product']}</strong> is:</p>"
            f"<p style=\"font-size:18px;letter-spacing:1px\"><strong>{key}</strong></p>"
            # One key per installation, so a second purchase adds to this one
            # rather than replacing it, say what it covers NOW, or the buyer has
            # no way to tell that the thing they bought last month is still on it.
            + (f"<p>It covers <strong>{covers}</strong>.</p>" if covers else "")
            + (f"<p>Updates are included until <strong>{until}</strong>. What you have "
               f"installed keeps working after that, renewing resumes new versions.</p>"
               if until else "")
            + f"<p>It is tied to <strong>{row['instance_id']}</strong>, and that installation "
              f"activates it automatically: you should not need to enter it anywhere. "
              f"Keep it in case you move servers.</p>"
              f"<p>Reference {reference}.</p>")
    except Exception as e:
        # The key is issued and returned regardless, a mail failure must never
        # lose something already paid for. But it is LOGGED now: this used to
        # call mailer.send(), which does not exist, so every confirmation email
        # since the pipeline shipped died silently inside a bare except.
        print(f"[store] licence email to {row['email']} failed: {type(e).__name__}: {e}", flush=True)
    # Send them home, key in hand. Their Module Store reads it from the URL and
    # applies it, so "paid" and "installed" are one continuous motion rather than
    # a copy-paste out of an email.
    #
    # Only ever to the host on OUR purchase row, and only over https. The
    # instance is buyer-supplied, and a redirect that trusted it verbatim would
    # be an open redirect wearing a payment callback as a disguise. An instance
    # that is not a routable host, a generated id, localhost, a bare IP, gets
    # the key on screen instead, because there is nowhere to send them.
    # A page, not a payload. This used to answer a browser with raw JSON whenever
    # it could not redirect, which is every local install, leaving somebody who
    # had just paid to hunt a licence key out of a wall of punctuation.
    #
    # And it does not redirect on its own any more. The return address comes from
    # whoever started the checkout, so sending a browser there automatically is
    # an open redirect with a payment receipt for a disguise; a button the buyer
    # presses is the same journey without that. It also leaves the key on screen
    # long enough to copy, which was the point.
    # The singles this product replaces stop billing. Done after the licence is
    # granted, never before: cancelling first and then failing to grant would
    # leave somebody with neither.
    _combine_after(row, reference)

    back = _safe_return(row.get("return_url") or "")
    if not back:
        dest = _store.normalise_instance(row["instance_id"])
        if "." in dest and " " not in dest and not dest.startswith(("es-", "localhost")):
            back = f"https://{dest}"

    # Straight back to the instance that paid, at its Modules page, with the key
    # on the URL. The instance applies it and installs what was bought without
    # anybody pressing anything, so paying and having it are one motion.
    #
    # The address is the one recorded when the CHECKOUT WAS STARTED, never
    # anything supplied at this callback, and it has to be loopback or https to
    # have been recorded at all. So the only person who can aim this redirect is
    # the person who opened and paid for that checkout, at their own machine.
    if back:
        from fastapi.responses import RedirectResponse
        from urllib.parse import urlencode
        q = urlencode({"licence_key": key, "bought": row["product"]})
        return RedirectResponse(f"{back.rstrip('/')}/modules?{q}", status_code=303)

    # Nowhere to go back to, an older purchase, or a checkout begun somewhere
    # that could not say where it was. The key is on screen instead of lost.
    return _receipt_page(key=key, product=row["product"], instance=row["instance_id"],
                         back=back, modules=grants, email=row["email"],
                         expires=str(expires)[:10] if expires else "",
                         reference=reference)


# ── instance heartbeats (self-hosted installs say they exist) ──────────────────
# Each Community instance POSTs a small debugging snapshot about once an hour
# (backend/heartbeat.py). One row per instance, the latest snapshot replacing the
# last. It identifies the box by a one-way hash of its installation id, never the
# id itself, and nothing in it names a person. The caller's IP address is not
# kept. Unauthenticated because the caller has no account here.
PING_NEXT_S = 3600          # what instances are told: the pace of the next ping
PING_MAX_BYTES = 64_000
_pings_ready = False


def _ensure_pings():
    global _pings_ready
    if _pings_ready:
        return
    import db
    with db.connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS instance_pings (
                ping_id     TEXT PRIMARY KEY,
                first_seen  TIMESTAMPTZ NOT NULL DEFAULT now(),
                last_seen   TIMESTAMPTZ NOT NULL DEFAULT now(),
                pings       INTEGER NOT NULL DEFAULT 1,
                core        TEXT,
                payload     JSONB NOT NULL
            )""")
        conn.commit()
    _pings_ready = True


@router.post("/api/store/ping")
async def instance_ping(request: Request):
    raw = await request.body()
    if len(raw) > PING_MAX_BYTES:
        raise HTTPException(413, "Too large.")
    try:
        body = _json.loads(raw or b"{}")
    except ValueError:
        raise HTTPException(400, "Not JSON.")
    pid = str(body.get("id") or "").strip().lower() if isinstance(body, dict) else ""
    if not _re.fullmatch(r"[0-9a-f]{32}", pid):
        raise HTTPException(400, "No instance id.")
    import db
    _ensure_pings()
    core = str(body.get("core") or "")[:20] or None
    with db.connect() as conn:
        # A box that pings twice inside a minute (a restart loop) costs one row
        # update, not a growing table: the row is replaced, never appended.
        conn.execute(
            """INSERT INTO instance_pings (ping_id, core, payload) VALUES (%s, %s, %s)
               ON CONFLICT (ping_id) DO UPDATE SET
                 last_seen = now(), pings = instance_pings.pings + 1,
                 core = EXCLUDED.core, payload = EXCLUDED.payload""",
            (pid, core, _json.dumps(body)))
        conn.commit()
    return {"ok": True, "next_s": PING_NEXT_S}


@router.get("/api/admin/instances")
def list_instances(user=Depends(require_admin)):
    """Every self-hosted instance that has pinged, newest first, with which
    licence it holds when its binding matches."""
    import db
    from heartbeat import ping_id
    _ensure_pings()
    held = {}
    try:
        store.licences()                 # makes sure store_licences exists
        with db.connect() as conn:
            for r in conn.execute(
                    "SELECT key, email, instance_id FROM store_licences "
                    "WHERE instance_id IS NOT NULL AND instance_id <> '' "
                    "AND revoked_at IS NULL").fetchall():
                held.setdefault(ping_id(r["instance_id"]), []).append(
                    {"key": r["key"], "email": r["email"]})
    except Exception:
        pass
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT ping_id, first_seen, last_seen, pings, core, payload, "
            "       EXTRACT(EPOCH FROM now() - last_seen)::int AS ago_s "
            "FROM instance_pings ORDER BY last_seen DESC LIMIT 2000").fetchall()
    out = []
    for r in rows:
        p = r["payload"] if isinstance(r["payload"], dict) else _json.loads(r["payload"] or "{}")
        out.append({"id": r["ping_id"], "first_seen": r["first_seen"], "last_seen": r["last_seen"],
                    "ago_s": r["ago_s"], "pings": r["pings"], "core": r["core"],
                    "licences": held.get(r["ping_id"], []), "payload": p})
    return {"instances": out, "expected_every_s": PING_NEXT_S, "latest_core": store_core_version()}


def store_core_version():
    try:
        import modules
        return modules.CORE_VERSION
    except Exception:
        return None
