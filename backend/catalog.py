"""
The buying side: what THIS instance knows about modules it could have.

The Modules page is a shop window, and a shop window needs two things this
machine cannot supply on its own: what exists, and what it costs. Both come from
the store over HTTPS, and are merged here with the one thing the store cannot
know: what is already installed and running right now.

Every failure mode ends with a usable page. No network, no licence, a store that
is down: the page still lists what is installed and says plainly why the rest is
missing, because an operator whose instance cannot reach the store still needs to
disable a module.
"""
from __future__ import annotations

import os
import time
from pathlib import Path

import auth
import db
import versions

STORE_URL = os.getenv("ENTRYSTATION_STORE", "https://entrystation.com").rstrip("/")
CACHE_TTL_S = 300

_cache = {"at": 0.0, "data": None, "error": None,
          "terms": {"currency": "USD", "billing": "yearly", "bundles": []}}


# ── the instance's licence key ─────────────────────────────────────────────────
_column_ready = False


def _ensure_column():
    """Once per process, not once per read.

    ALTER TABLE takes an ACCESS EXCLUSIVE lock even when it changes nothing, so
    running it on every licence lookup made two ordinary page loads able to
    deadlock against each other, which is exactly what a Modules page that
    loads the catalogue and claims entitlements at the same time does. Observed
    live: `DeadlockDetected ... ALTER TABLE admin_settings`."""
    global _column_ready
    if _column_ready:
        return
    with db.connect() as conn:
        conn.execute("INSERT INTO admin_settings (id) VALUES (1) ON CONFLICT DO NOTHING")
        conn.execute("ALTER TABLE admin_settings ADD COLUMN IF NOT EXISTS "
                     "store_licence_enc TEXT")
        # Which free modules this instance has already been given. Not the same
        # question as "what is installed": removing one deletes its record, so
        # without this a module the owner deliberately removed would be handed
        # back on the next restart, for ever.
        conn.execute("ALTER TABLE admin_settings ADD COLUMN IF NOT EXISTS "
                     "seeded_modules TEXT")
        conn.commit()
    _column_ready = True


def licence_key() -> str:
    _ensure_column()
    with db.connect() as conn:
        row = conn.execute("SELECT store_licence_enc FROM admin_settings WHERE id = 1").fetchone()
    if not row or not row["store_licence_enc"]:
        return ""
    try:
        return auth.decrypt(row["store_licence_enc"])
    except Exception:
        return ""


def set_licence_key(raw: str) -> bool:
    _ensure_column()
    enc = auth.encrypt(raw.strip()) if raw and raw.strip() else None
    with db.connect() as conn:
        conn.execute("UPDATE admin_settings SET store_licence_enc = %s, updated_at = now() "
                     "WHERE id = 1", (enc,))
        conn.commit()
    _cache.update(at=0.0, data=None, error=None)      # entitlements just changed
    # A paid module refused for want of this key starts now, not at the next restart.
    try:
        import module_licence
        module_licence.licence_changed()
    except Exception:
        pass
    return bool(enc)


# ── the free modules, already there ────────────────────────────────────────────
#
# A Community box is somebody's own server, and the free modules are not a
# reward for finding them, they are what the app IS without paying anyone. So
# they are installed for the owner rather than displayed to them: a shop window
# is the wrong shape for the things that were never for sale.
#
# Seeded ONCE each, remembered by id. A module the owner then removes stays
# removed: the alternative is software that undoes their decisions every time
# it restarts: while a newly published free module is picked up on the next
# start, because its id has not been seen before.
def _seeded() -> set:
    _ensure_column()
    with db.connect() as conn:
        row = conn.execute("SELECT seeded_modules FROM admin_settings WHERE id = 1").fetchone()
    if not row or not row["seeded_modules"]:
        return set()
    try:
        import json
        return set(json.loads(row["seeded_modules"]))
    except Exception:
        return set()


def _mark_seeded(ids) -> None:
    import json
    _ensure_column()
    with db.connect() as conn:
        conn.execute("UPDATE admin_settings SET seeded_modules = %s WHERE id = 1",
                     (json.dumps(sorted(_seeded() | set(ids))),))
        conn.commit()


_HISTORY_DUE: list = []


def backfill_bundled(log=print) -> None:
    """History for the modules the install image already carried, queued by
    install_free. Run after the modules have loaded, off the startup path: the
    store can be slow or down, and the app must not wait on it. Never raises."""
    import modules as module_system
    while _HISTORY_DUE:
        mid = _HISTORY_DUE.pop(0)
        try:
            spec = module_system.read_manifest(module_system.MODULES_DIR / mid).get("backfill") or {}
            if not spec.get("tables"):
                continue
            got = backfill(mid, log=log)
            if got.get("rows"):
                log(f"[seed] {mid}: {got['rows']} historical row(s) from the store")
        except Exception as e:
            log(f"[seed] {mid}: history could not be fetched: {e}")


def install_free(log=print) -> list:
    """Put every free module the store offers onto this instance. Returns what
    it did, and raises nothing: no network, a store that is down, or one module
    that will not install must never stop the app from starting."""
    import modules as module_system

    try:
        offered, err = remote()
    except Exception as e:
        log(f"[seed] the store could not be read ({e}), no free modules were added")
        return []
    if err and not offered:
        log(f"[seed] {err}, no free modules were added")
        return []

    already = _seeded()
    done, added = [], []
    for m in offered:
        mid = m.get("id")
        # price 0 is free; price None is BUNDLED, and its parent's licence opens
        # it: handing that out would be giving away something that is sold.
        if not mid or m.get("price_usd") != 0 or mid in already:
            continue
        if (module_system.MODULES_DIR / mid).is_dir():
            added.append(mid)                     # present already: seeded, quietly
            # The Docker image carries the bundled modules, so they land here and
            # used to get no history at all: Truth Social and Fed Watch opened
            # empty. Their tables do not exist until they load, so the fill is
            # queued for after load_all (main.py), and runs once, like the seed.
            _HISTORY_DUE.append(mid)
            continue
        if not m.get("deliverable"):
            log(f"[seed] {mid} is free but the store has no build of it yet")
            continue
        try:
            import tempfile
            import module_installer
            with tempfile.TemporaryDirectory() as tmp:
                res = module_installer.install(download(mid, tmp))
            done.append(res)
            added.append(mid)
            log(f"[seed] {mid} {res.get('version')} installed: free with this instance")
            # And its history, so a first boot has something to show rather than
            # an empty chart and a week of waiting.
            try:
                got = backfill(mid, log=log)
                if got.get("rows"):
                    log(f"[seed] {mid}: {got['rows']} historical row(s) from the store")
            except Exception as e:
                log(f"[seed] {mid}: history could not be fetched: {e}")
        except Exception as e:
            # Named, not swallowed. A free module that cannot install is a broken
            # promise the owner should hear about, and the app still starts.
            log(f"[seed] {mid} could not be installed: {type(e).__name__}: {e}")

    if added:
        _mark_seeded(added)
    return done


# ── claiming what this box has already bought ──────────────────────────────────
#
# Pasting a key was never a step anyone wanted. The operator pays on
# entrystation.com and comes back here, and this box can simply ASK what it owns
# the purchase was made in its name, so the answer belongs to it.
#
# It has to prove it is itself first, or the question would be a way of stealing
# other people's keys: the store issues a challenge, this holds it in memory and
# serves it at a public URL, and the store comes back to look. Nothing is
# persisted, because a challenge that outlived the claim would be a credential
# lying around for no reason.
#
# The key stays as the fallback it should always have been: for moving servers,
# and for a box the store cannot reach.
_challenge = {"value": "", "at": 0.0}
CHALLENGE_TTL_S = 300


def published_challenge() -> str:
    """What this instance is currently proving, if anything. Empty when idle,
    there is no standing secret here, only one that exists during a claim."""
    if not _challenge["value"] or time.time() - _challenge["at"] > CHALLENGE_TTL_S:
        return ""
    return _challenge["value"]


def claim(instance: str) -> dict:
    """Fetch and apply whatever `instance` has bought. Returns what happened.

    Never raises for the ordinary failures, an unreachable store, a box with no
    public name, nothing bought yet. Those are things to SAY on the page, and a
    Modules page that failed to load because a licence check failed would be a
    worse page than one with a line of explanation on it."""
    from curl_cffi import requests as creq
    import store as _store

    host = _store.normalise_instance(instance)
    if not host:
        return {"applied": False, "reason": "This instance has no name to claim with."}
    try:
        r = creq.post(f"{STORE_URL}/api/store/claim/start", params={"instance": host},
                      impersonate="chrome", timeout=20)
        if r.status_code == 400:
            return {"applied": False, "reason": (r.json() or {}).get("detail")
                    or f"{host} cannot be verified from the store."}
        r.raise_for_status()
        started = r.json() or {}
        _challenge.update(value=started.get("challenge") or "", at=time.time())
        # A claim by instance id has NO challenge: the id itself is the proof, so the
        # store sends an empty one on purpose. Treating that as a failure meant no
        # localhost install could ever collect what it had bought.
        if not _challenge["value"] and not started.get("by_id"):
            return {"applied": False, "reason": "The store issued no challenge."}

        # The store now fetches /api/modules/instance-check on this box. That is a
        # second request arriving while this one is still open, which is fine:
        # these handlers are threaded, so this one waiting does not stop that one
        # being answered.
        r = creq.post(f"{STORE_URL}/api/store/claim/finish",
                      params={"claim_token": started.get("claim_token")},
                      impersonate="chrome", timeout=30)
        if r.status_code in (400, 403, 404):
            return {"applied": False, "reason": (r.json() or {}).get("detail")
                    or "The claim could not be proved."}
        r.raise_for_status()
        out = r.json() or {}
    except Exception as e:
        return {"applied": False,
                "reason": f"Could not reach the store at {STORE_URL}: {e}"}
    finally:
        _challenge.update(value="", at=0.0)          # the proof is spent either way

    key = out.get("licence_key")
    if not key:
        return {"applied": False, "modules": out.get("modules", []),
                "reason": out.get("reason") or "Nothing has been bought for this instance yet."}
    if key == licence_key():
        return {"applied": False, "already": True, "modules": out.get("modules", []),
                "reason": "This instance's licence was already up to date."}
    set_licence_key(key)
    return {"applied": True, "modules": out.get("modules", []),
            "expires_at": out.get("expires_at")}


# ── the store's catalogue ──────────────────────────────────────────────────────
def remote(force=False, max_age=None) -> tuple[list, str | None]:
    """(modules, error). Cached briefly: the shop window is opened often and the
    prices change rarely.

    `max_age` is for the caller that cannot tolerate five minutes. The update
    check is one: somebody who has just been told there is a new version does
    the obvious thing and refreshes the page, and a five-minute cache means the
    obvious thing cannot work. Prices can be stale for five minutes; "are you
    behind" cannot."""
    now = time.time()
    ttl = CACHE_TTL_S if max_age is None else max_age
    if not force and _cache["data"] is not None and now - _cache["at"] < ttl:
        return _cache["data"], _cache["error"]
    try:
        from curl_cffi import requests as creq
        key = licence_key()
        params = {"key": key} if key else {}
        # Who is asking, so a bundle comes back priced for THIS installation:
        # what it already paid for the bundle's modules comes off the first year.
        try:
            import instance as _instance
            ident = _instance.ident()
            if ident:
                params["instance"] = ident
        except Exception:
            pass
        r = creq.get(f"{STORE_URL}/api/store/catalog",
                     params=params or None,
                     impersonate="chrome", timeout=15)
        r.raise_for_status()
        body = r.json() or {}
        mods = body.get("modules", [])
        _cache["terms"] = {"currency": body.get("currency", "USD"),
                           "billing": body.get("billing", "yearly"),
                           "bundles": body.get("bundles", []),
                           "store_core": (body.get("core") or {}).get("version"),
                           "store_build": body.get("core") or {},
                           # What the STORE says this key covers and until when.
                           # The instance cannot work it out: its own
                           # store_licences table is empty by definition.
                           "licence": body.get("licence") or {}}
        _cache.update(at=now, data=mods, error=None)
        return mods, None
    except Exception as e:
        err = f"could not reach the module store at {STORE_URL}: {e}"
        # Keep whatever was last fetched. A store outage should cost the page its
        # prices, not its list.
        #
        # But only extend the cache window if there IS something cached. Stamping
        # `at` after a failure with nothing to serve starts a five-minute
        # cooldown on an empty catalogue, so an instance whose FIRST fetch
        # happened to land during a store restart reports that no module exists
        # for five minutes, and describes everything installed as sideloaded.
        # With no data, the next caller retries.
        if _cache["data"] is not None:
            _cache.update(at=now, error=err)
        else:
            _cache.update(error=err)
        return (_cache["data"] or []), err


def _update_gate(module_id: str, offered: bool, row: dict = None) -> dict:
    """Whether a newer build may actually be fetched, and if not, why.

    Said in the same breath as the offer: an Update button that fails with 402
    when pressed is worse than one that explains itself before you press it.

    FREE is decided from the row the store just sent, not by asking store.py.
    `store._is_free` reads store/catalog.json: a file that exists on the store
    and on no instance, so on a self-hosted box every module looked unpriced,
    fell through to the licence check, and a free module was told it needed a
    live subscription to update. The remote row carries `price_usd`, which is
    the same fact from the machine that actually knows it."""
    if not offered:
        return {"can_update": False, "update_blocked": ""}
    if (row or {}).get("price_usd") == 0 or is_store():
        return {"can_update": True, "update_blocked": ""}

    # OWNERSHIP is the store's answer, not ours.
    #
    # This asked `store.can_update`, which reads the store_licences table, and
    # on an instance that table is the INSTANCE'S OWN and permanently empty. So
    # every paid module was refused on every self-hosted box, whatever the
    # licence covered, with "not covered by this licence" about a licence the
    # store had already confirmed. The row in hand carries `owned`, computed by
    # the machine that issued the key.
    if row is not None and "owned" in row:
        if not row.get("owned"):
            return {"can_update": False,
                    "update_blocked": f"{module_id} is not on this installation's licence."}
        # Owned, but the year may be up. The store sends the licence's validity
        # alongside; what lapses is the right to NEW versions, never the module.
        lic = (_cache["terms"] or {}).get("licence") or {}
        if lic and lic.get("expired"):
            until = str(lic.get("expires_at") or "")[:10]
            return {"can_update": False,
                    "update_blocked": (f"Your subscription ended{f' on {until}' if until else ''}. "
                                       "What is installed keeps working, renew for new versions.")}
        return {"can_update": True, "update_blocked": ""}

    # No opinion from the store (an old store, or a module it does not list).
    # Falling back to the local table is wrong on an instance, so the honest
    # answer is to allow the attempt and let the download refuse it.
    return {"can_update": True, "update_blocked": ""}


def is_store() -> bool:
    """Is this instance the store itself? The cloud edition is: entrystation.com
    sells the modules, so every one of them, paid included, is the house's own.

    It asked itself what it owned, with no licence key (it has never bought
    anything from itself), and was told nothing: the admin's Modules page put a
    Buy button and the Everything offer on modules that were already running
    there. Only a self-hosted box buys; the store never does."""
    import edition
    return not edition.is_community()


def view(max_age=None) -> dict:
    """The shop window: everything on offer, merged with what is installed.

    One row per module, whether it came from the store, from disk, or both, a
    module installed from a hand-built ZIP that the store has never heard of is
    still a module, and hiding it would make the page lie about what is running.
    """
    import modules as module_system
    import registry

    offered, error = remote(max_age=max_age)
    local = {m["id"]: m for m in module_system.status()["modules"]}
    house = is_store()

    rows = {}
    for m in offered:
        mid = m["id"]
        if house:
            m = {**m, "owned": True}
        inst = local.get(mid)
        rows[mid] = {
            **m,
            "installed": bool(inst),
            "status": (inst or {}).get("status"),
            "installed_version": (inst or {}).get("version"),
            "enabled": (inst or {}).get("status") not in ("disabled", None),
            "error": (inst or {}).get("error"),
            "provides": (inst or {}).get("provides", []),
            # STRICTLY newer. This was `!=`, and dist/ held tradelocker-1.0.0
            # while 1.1.0 was installed, so every user was offered a downgrade
            # with "update available" written on it.
            "update_available": bool(inst) and versions.newer(m.get("version"),
                                                              inst.get("version")),
            **_update_gate(mid, bool(inst) and versions.newer(m.get("version"),
                                                              inst.get("version")), m),
        }
    for mid, inst in local.items():
        if mid in rows:
            continue
        rows[mid] = {
            "id": mid, "name": inst.get("name") or mid, "icon": None, "group": "other",
            # Two different situations, and saying the wrong one is worse than
            # saying nothing: a module genuinely sideloaded, versus one the
            # store could not be asked about. Claiming it is not listed when
            # nothing could be reached is a statement the instance cannot make.
            "tagline": ("The store could not be reached, so this could not be looked up."
                        if error else "Installed from a file. Not listed in the store."),
            "price_usd": None, "purchase_url": None, "requires": [],
            "version": inst.get("version"), "deliverable": False, "owned": True,
            "installed": True, "status": inst.get("status"),
            "installed_version": inst.get("version"),
            "enabled": inst.get("status") not in ("disabled", None),
            "error": inst.get("error"), "provides": inst.get("provides", []),
            "update_available": False,
        }

    order = {"broker": 0, "trading": 1, "analysis": 2, "other": 3}
    out = sorted(rows.values(),
                 key=lambda r: (order.get(r.get("group") or "other", 3),
                                (r.get("price_usd") if r.get("price_usd") is not None else 999),
                                r["name"]))
    # Is CORE itself behind? Modules announce their versions through the
    # catalogue and core had no equivalent, so an instance could sit a year
    # behind without anything ever saying so.
    import modules as module_system
    import build_info
    store_core = _cache["terms"].get("store_core")
    theirs = _cache["terms"].get("store_build") or {}
    mine = build_info.describe()

    # The BUILD decides it, not the version name. CORE_VERSION is a constant a
    # person raises by hand, and twice it shipped unraised, so every instance
    # compared 1.2.0 against 1.2.0 and correctly concluded there was nothing to
    # do while sixteen commits sat published. The stamp is written by the act of
    # publishing, so it cannot be forgotten and cannot disagree with the code.
    #
    # The version name is still consulted, for a store or an instance old enough
    # to carry no stamp: an update must not go unreported just because one end
    # of the conversation predates this.
    core_update = build_info.newer_than(mine, theirs)
    if not core_update and store_core:
        core_update = bool(versions.newer(store_core, module_system.CORE_VERSION))

    return {"store_url": STORE_URL, "has_licence": bool(licence_key()),
            **_cache["terms"], "error": error, "modules": out,
            "core": {**mine, "latest": store_core,
                     "latest_build": theirs.get("date"),
                     "update_available": core_update}}


# ── history that came before this instance existed ────────────────────────────
#
# A module installed today starts with an empty table, and none of what these
# modules collect can be collected retrospectively: Fed Watch is a running
# series, news is what was published while something was watching. So a fresh
# instance has the capability and nothing to point it at, and looks broken for
# weeks through no fault of its own.
#
# The store has been gathering it the whole time. This asks for it.
def backfill(module_id: str, log=print) -> dict:
    """Fill a newly installed module's tables from the store. Never raises."""
    import edition

    # The cloud instance IS the store. Asking itself for its own rows would be a
    # round trip to insert what it already has.
    if not edition.is_community():
        return {"skipped": "this instance is the store"}

    try:
        from curl_cffi import requests as creq
        r = creq.get(f"{STORE_URL}/api/store/backfill/{module_id}",
                     params={"key": licence_key()} if licence_key() else None,
                     impersonate="chrome", timeout=120)
        if r.status_code == 402:
            return {"skipped": "not licensed for this module"}
        r.raise_for_status()
        body = r.json() or {}
    except Exception as e:
        log(f"[backfill] {module_id}: the store could not be reached: {e}")
        return {"error": str(e)}

    tables = body.get("tables") or {}
    if not tables:
        return {"rows": 0, "note": body.get("note") or "the store had nothing to send"}

    import json
    import re
    ok = re.compile(r"^[a-z_][a-z0-9_]*$")
    written, failed, first_error = 0, 0, None
    with db.connect() as conn:
        for name, rows in tables.items():
            if not ok.match(name) or not rows:
                continue
            cols = list(rows[0].keys())
            if not all(ok.match(c) for c in cols):
                continue
            collist = ", ".join(cols)
            marks = ", ".join(["%s"] * len(cols))
            # ON CONFLICT DO NOTHING is what makes this safe to run twice, and
            # what stops it overwriting anything this instance gathered itself:
            # the local row always wins.
            sql = (f"INSERT INTO {name} ({collist}) VALUES ({marks}) "
                   f"ON CONFLICT DO NOTHING")
            # A list column (text[]) arrives as JSON text, '["GBPUSD", ...]',
            # which Postgres refuses as an array literal: every calendar event
            # failed on its instruments. Such values go back to a list, which
            # the driver sends as a real array.
            arrays = {r["column_name"] for r in conn.execute(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_name = %s AND data_type = 'ARRAY'", (name,)).fetchall()}
            for row in rows:
                vals = []
                for c in cols:
                    v = row.get(c)
                    if c in arrays and isinstance(v, str) and v.startswith("["):
                        try:
                            v = json.loads(v)
                        except ValueError:
                            pass
                    vals.append(v)
                # One malformed row must not cost the other 19,999. A savepoint
                # per row: a plain rollback here undid every row before it too.
                conn.execute("SAVEPOINT backfill_row")
                try:
                    cur = conn.execute(sql, tuple(vals))
                    conn.execute("RELEASE SAVEPOINT backfill_row")
                    written += max(cur.rowcount or 0, 0)
                except Exception as e:
                    conn.execute("ROLLBACK TO SAVEPOINT backfill_row")
                    failed += 1
                    first_error = first_error or f"{name}: {type(e).__name__}: {str(e)[:200]}"
        conn.commit()
    # The rows came with the store's ids: move this instance's counters past them, or its own
    # next save collides with one (Fed Watch stopped saving for good that way).
    import modules as module_system
    for m in module_system.catch_up_counters(list(tables)):
        log(f"[backfill] {module_id}: id counter moved past copied-in rows ({m})")
    if failed:
        log(f"[backfill] {module_id}: {failed} row(s) refused, first: {first_error}")
    log(f"[backfill] {module_id}: {written} row(s) from the store")
    return {"rows": written, "refused": failed}


def download(module_id: str, dest_dir) -> Path:
    """Fetch a module's archive from the store into `dest_dir`.

    The bytes are NOT trusted on arrival, they go through the same installer as
    a hand-uploaded ZIP, signature check and all. Downloading is a delivery
    mechanism, not a reason to skip verification."""
    p = Path(dest_dir) / f"{module_id}.zip"
    if is_store():
        # The store installs its own builds from its own shelf. Asking itself
        # over HTTP, with no licence, was refused 402 for every paid module.
        import shutil
        import store
        src = store.zip_for(module_id)
        if src is None:
            raise FileNotFoundError(f"no published build of {module_id} in the store")
        shutil.copyfile(src, p)
        return p

    from curl_cffi import requests as creq

    key = licence_key()
    r = creq.get(f"{STORE_URL}/api/store/download/{module_id}",
                 params={"key": key} if key else None,
                 impersonate="chrome", timeout=120)
    if r.status_code == 402:
        raise PermissionError((r.json() or {}).get("detail")
                              or f"no licence for {module_id}")
    r.raise_for_status()
    p.write_bytes(r.content)
    return p


# ── Collecting a licence automatically ────────────────────────────────────────
#
# A buyer pays and their instance has its licence a few seconds later, with
# nothing to copy and nothing to type. That was the missing half of the shop:
# the money arrived, the key was issued, and the box still said "Not purchased"
# because it had no way to find out.
#
# The claim flow cannot cover this. It proves a box by having the store fetch a
# challenge FROM it, which needs the box to be reachable from the internet. An
# instance on localhost, on a laptop, or behind NAT never is, and those buyers
# were left pasting a key out of an email.
#
# So the proof runs the other way. Before sending the buyer to checkout this box
# mints a secret, keeps it here, and sends only sha256(secret) with the
# purchase. Afterwards it presents the secret and the store hands back the key.
# The secret never leaves this machine, so the checkout URL, the browser history
# and the store's own logs are all useless for collecting somebody else's key.

CLAIM_POLL_SECONDS = 5
CLAIM_GIVE_UP_AFTER = 3600          # an hour of asking is plenty for a card payment


def _claims_table():
    with db.connect() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS store_claims (
                secret      TEXT PRIMARY KEY,
                product     TEXT NOT NULL,
                created_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
                collected_at TIMESTAMPTZ,
                licence_key TEXT
            )""")
        conn.commit()


def start_claim(product: str) -> str:
    """Mint and remember a claim secret for a purchase about to be started."""
    import secrets as _secrets
    _claims_table()
    secret = _secrets.token_hex(32)
    with db.connect() as conn:
        conn.execute("INSERT INTO store_claims (secret, product) VALUES (%s, %s)",
                     (secret, product))
        # Old attempts are not interesting and should not be polled forever.
        conn.execute("DELETE FROM store_claims WHERE collected_at IS NULL "
                     "AND created_at < now() - interval '1 day'")
        conn.commit()
    return secret


def claim_hash_of(secret: str) -> str:
    import hashlib
    return hashlib.sha256(secret.encode()).hexdigest()


def buy_url(product: str, instance: str, email: str, return_url: str) -> str:
    """The address to send a buyer to, carrying the hash of a fresh secret."""
    from urllib.parse import urlencode
    secret = start_claim(product)
    q = urlencode({
        "product": product,
        "instance": instance,
        "email": email or "",
        "return_url": return_url or "",
        "claim_hash": claim_hash_of(secret),
    })
    return f"{STORE_URL}/modules/{product}?{q}"


def collect_once() -> dict:
    """Ask the store about every outstanding claim, and apply what comes back.

    Returns what happened rather than raising: this runs on a timer and in a
    request, and neither wants an exception because the store was restarting.
    """
    from curl_cffi import requests as creq
    _claims_table()
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT secret, product FROM store_claims WHERE collected_at IS NULL "
            "AND created_at > now() - interval '1 day' ORDER BY created_at").fetchall()

    applied = []
    for row in rows:
        try:
            r = creq.post(f"{STORE_URL}/api/store/claim/collect",
                          params={"secret": row["secret"]},
                          impersonate="chrome", timeout=20)
            if r.status_code != 200:
                continue
            out = r.json() or {}
        except Exception:
            continue                      # the store is unreachable; try again later
        if not out.get("ready") or not out.get("licence_key"):
            continue                      # not paid yet, which is the normal answer

        key = out["licence_key"]
        set_licence_key(key)              # this is the whole point: no typing
        with db.connect() as conn:
            conn.execute("UPDATE store_claims SET collected_at = now(), licence_key = %s "
                         "WHERE secret = %s", (key, row["secret"]))
            conn.commit()
        applied.append({"product": out.get("product") or row["product"],
                        "expires_at": out.get("expires_at")})
        print(f"[store] licence collected automatically for {out.get('product')}, "
              f"applied without the operator doing anything", flush=True)

    return {"checked": len(rows), "applied": applied}


def _collect_loop():
    """Poll while a purchase is outstanding, and sleep when none is.

    Nothing is asked of the store while nobody is buying: the loop looks at a
    local table first and only goes out when there is something to collect.
    """
    import time as _time
    while True:
        try:
            _claims_table()
            with db.connect() as conn:
                row = conn.execute(
                    "SELECT count(*) AS n FROM store_claims WHERE collected_at IS NULL "
                    "AND created_at > now() - make_interval(secs => %s)", (CLAIM_GIVE_UP_AFTER,)
                ).fetchone()
            if row and row["n"]:
                collect_once()
        except Exception as e:
            print(f"[store] licence collector: {e}", flush=True)
        _time.sleep(CLAIM_POLL_SECONDS)


def start_collector():
    import threading
    threading.Thread(target=_collect_loop, daemon=True, name="licence-collector").start()
