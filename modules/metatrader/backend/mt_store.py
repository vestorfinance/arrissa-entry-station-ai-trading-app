"""
The broker catalogue, on Postgres.

`mt5web` ships its own `BrokerStore` backed by SQLite, and we do not use it. Not
because it is wrong, it is the right shape for a standalone tool, but because
this app is Postgres, runs **two instances** on one box (cloud and community),
and backs up with `pg_dump`. A `brokers.db` file in `/opt` would be invisible to
that backup and would silently drift between the two installs, so an operator
who added a broker on one would find it missing on the other with nothing to
explain why.

What is reused is the part that matters: `mt5web.config.Broker`, the dataclass
`MT5WebClient` actually consumes, including its `static_key()`, `resolve_server()`
and `api_symbol()` behaviour. Only the storage changes, so the protocol layer
never learns where its configuration came from and can be re-synced from
upstream without a merge.
"""
from __future__ import annotations

import json
from pathlib import Path

import db  # core

from mt5web.config import Broker
from mt5web.obfuscation import resolve_static_key

_SEED = Path(__file__).parent / "brokers_seed.json"

# Every column `Broker` carries that we persist, in the order the dataclass
# wants them. Kept as data so adding a field upstream is one edit here.
_COLUMNS = (
    "code", "name", "ws_scheme", "ws_host", "ws_path", "login_url",
    "crypto_secret", "crypto_obfuscation", "protocol_version", "default_server",
    "servers", "build", "origin", "symbol_suffix", "impersonate",
    "desktop_setup_url", "notes",
)


class UnknownBroker(KeyError):
    """No broker with that code is in the catalogue."""


def validate_secret(secret: str, scheme: str = "shift1") -> int:
    """Prove a crypto secret resolves to a usable AES key, returning its length.

    This runs BEFORE a broker is saved and before its gateway is probed, because
    a wrong secret does not fail where you would look for it: the WebSocket
    connects perfectly, the cmd-0 handshake is sent, and the reply then fails to
    decrypt: which presents as "the broker is down". Checking the key first
    turns that into "that secret is not a key".
    """
    try:
        key = resolve_static_key(secret, scheme)
    except Exception as e:
        raise ValueError(f"crypto secret does not resolve to a key: {e}") from e
    if len(key) not in (16, 24, 32):
        raise ValueError(
            f"crypto secret resolves to {len(key)} bytes; AES needs 16, 24 or 32")
    return len(key)


def _row_to_broker(row) -> Broker:
    """A DB row as the dataclass `MT5WebClient` expects.

    `servers` is jsonb here and a JSON **string** on the dataclass (upstream
    stores it as text in SQLite), so it is re-serialised rather than passed
    through: `Broker.server_objects` calls `json.loads` on it.
    """
    servers = row["servers"]
    if not isinstance(servers, str):
        servers = json.dumps(servers or [])
    return Broker(
        code=row["code"], name=row["name"],
        ws_scheme=row["ws_scheme"], ws_host=row["ws_host"], ws_path=row["ws_path"],
        login_url=row["login_url"],
        crypto_secret=row["crypto_secret"],
        crypto_obfuscation=row["crypto_obfuscation"],
        protocol_version=row["protocol_version"],
        default_server=row["default_server"], servers=servers,
        build=row["build"], origin=row["origin"],
        symbol_suffix=row["symbol_suffix"] or "",
        impersonate=row["impersonate"] or "",
        desktop_setup_url=row["desktop_setup_url"], notes=row["notes"],
        id=row["id"],
    )


def get(code: str) -> Broker:
    """One broker by code. Raises UnknownBroker: a missing broker is a fact
    about configuration, not a 500."""
    with db.connect() as conn:
        row = conn.execute(
            f"SELECT id, {', '.join(_COLUMNS)} FROM mt_brokers WHERE code = %s",
            (str(code).strip().lower(),)).fetchone()
    if not row:
        raise UnknownBroker(code)
    return _row_to_broker(row)


def find(code: str) -> Broker | None:
    try:
        return get(code)
    except UnknownBroker:
        return None


def all_brokers() -> list[Broker]:
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT id, {', '.join(_COLUMNS)} FROM mt_brokers ORDER BY name").fetchall()
    return [_row_to_broker(r) for r in rows]


# The broker this module is for. Every other broker needs the MT5 Gateway module
# (`mt5-gateway`), which registers `metatrader:any-broker` while it is installed.
EXNESS = "exness"
# Where somebody without an Exness account opens one: the owner's partner link.
# One copy, used by the Connections card and the Accounts page's connect form.
EXNESS_SIGNUP = "https://one.toexness.com/boarding/sign-up/a/entrystati"


def any_broker() -> bool:
    """Is the paid any-broker module installed and on? Asked of the registry at
    the moment it matters, so turning the module off takes effect at once."""
    try:
        import registry
        return registry.get("metatrader:any-broker") is not None
    except Exception:
        return False


def owners() -> dict:
    """code -> the user who imported it, for brokers a user brought themselves.
    A broker with no owner is the operator's, and everyone's."""
    with db.connect() as conn:
        rows = conn.execute("SELECT code, owner_id FROM mt_brokers").fetchall()
    return {r["code"]: r["owner_id"] for r in rows}


def usable(code: str, user_id, own: dict | None = None) -> bool:
    """May this user connect an account at this broker? Exness always; any other
    only with the any-broker module, and a user's own import only by that user.

    `own` is the owners map when the caller already has it: a listing asks this
    of every broker, and reading the same table once per broker was a database
    trip each."""
    code = str(code or "").strip().lower()
    if code == EXNESS:
        return True
    if not any_broker():
        return False
    owner = (own if own is not None else owners()).get(code, "missing")
    return owner is None or (user_id is not None and str(owner) == str(user_id))


def listing(user_id=None) -> list[dict]:
    """The catalogue as the UI may see it: the brokers this user can connect.

    `crypto_secret` is NOT included. It is not a user secret, it is lifted from
    a public JS bundle, but it is also not something a trading page has any use
    for, and the admin editor fetches it explicitly.
    """
    own = owners()
    return [{
        "code": b.code, "name": b.name, "ws_host": b.ws_host,
        "login_url": b.login_url, "default_server": b.default_server,
        "servers": b.server_names, "build": b.build,
        "symbol_suffix": b.symbol_suffix,
        "desktop_setup_url": b.desktop_setup_url, "notes": b.notes,
        "imported": own.get(b.code) is not None,
        "signup_url": EXNESS_SIGNUP if b.code == EXNESS else None,
    } for b in all_brokers() if usable(b.code, user_id, own)]


def admin_listing() -> list[dict]:
    """The catalogue for the operator: everything, including the secret, so the
    editor can round-trip a broker without blanking the field it did not show."""
    out = []
    for b in all_brokers():
        d = {c: getattr(b, c) for c in _COLUMNS}
        d["servers"] = b.server_objects
        d["id"] = b.id
        try:
            d["key_bytes"] = validate_secret(b.crypto_secret, b.crypto_obfuscation)
        except ValueError as e:
            d["key_bytes"] = None
            d["key_error"] = str(e)
        out.append(d)
    return out


def save(fields: dict, owner_id=None) -> Broker:
    """Create or update a broker by code. The secret is validated first.

    `owner_id` marks a broker a user imported for themselves; it is set when the
    row is created and never changed by an update."""
    f = dict(fields or {})
    code = str(f.get("code") or "").strip().lower()
    if not code:
        raise ValueError("a broker needs a code")
    for req in ("name", "ws_host", "login_url", "crypto_secret"):
        if not str(f.get(req) or "").strip():
            raise ValueError(f"a broker needs {req}")

    scheme = str(f.get("crypto_obfuscation") or "shift1")
    validate_secret(f["crypto_secret"], scheme)

    servers = f.get("servers") or []
    if isinstance(servers, str):
        servers = json.loads(servers or "[]")

    from psycopg.types.json import Json
    vals = {
        "code": code, "name": f["name"].strip(),
        "ws_scheme": f.get("ws_scheme") or "wss",
        "ws_host": f["ws_host"].strip(),
        "ws_path": f.get("ws_path") or "/terminal",
        "login_url": f["login_url"].strip(),
        "crypto_secret": f["crypto_secret"],
        "crypto_obfuscation": scheme,
        "protocol_version": int(f.get("protocol_version") or 0),
        "default_server": f.get("default_server") or None,
        "servers": Json(servers),
        "build": int(f["build"]) if f.get("build") else None,
        "origin": f.get("origin") or None,
        "symbol_suffix": f.get("symbol_suffix") or "",
        "impersonate": f.get("impersonate") or "",
        "desktop_setup_url": f.get("desktop_setup_url") or None,
        "notes": f.get("notes") or None,
    }
    cols = list(vals)
    sets = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols if c != "code")
    if owner_id is not None:
        vals["owner_id"] = str(owner_id)
        cols.append("owner_id")
    with db.connect() as conn:
        conn.execute(
            f"INSERT INTO mt_brokers ({', '.join(cols)}) "
            f"VALUES ({', '.join(['%s'] * len(cols))}) "
            f"ON CONFLICT (code) DO UPDATE SET {sets}, updated_at = now()",
            tuple(vals[c] for c in cols))
        conn.commit()
    return get(code)


def delete(code: str) -> None:
    """Remove a broker. Refused while an account still references it, the FK
    would refuse anyway, but not in a sentence anyone can act on."""
    code = str(code).strip().lower()
    with db.connect() as conn:
        n = conn.execute("SELECT count(*) AS n FROM mt_accounts WHERE broker_code = %s",
                         (code,)).fetchone()["n"]
        if n:
            raise ValueError(
                f"{n} connected account(s) still use {code}. Disconnect them first.")
        conn.execute("DELETE FROM mt_brokers WHERE code = %s", (code,))
        conn.commit()


def seed() -> int:
    """Install the bundled brokers, once, on an empty catalogue.

    Only ever ADDS: an operator who corrected a `ws_host` by hand must not have
    that correction undone by a restart, so a code already present is skipped
    entirely rather than merged.
    """
    if not _SEED.exists():
        return 0
    try:
        data = json.loads(_SEED.read_text())
    except (OSError, ValueError) as e:
        print(f"[metatrader] broker seed unreadable: {e}", flush=True)
        return 0

    with db.connect() as conn:
        have = {r["code"] for r in conn.execute("SELECT code FROM mt_brokers").fetchall()}

    added = 0
    for code, row in (data or {}).items():
        code = str(code).strip().lower()
        if code in have:
            continue
        fields = dict(row or {})
        fields["code"] = code
        try:
            save(fields)
            added += 1
        except Exception as e:                       # one bad seed row must not
            print(f"[metatrader] seed {code}: {e}", flush=True)   # stop the rest
    if added:
        print(f"[metatrader] seeded {added} broker(s)", flush=True)
    return added
