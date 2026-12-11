"""
Storage for the Exness Official API module: keys, accounts, trade tags.

The one rule here: the private key is encrypted on the way in (core's Fernet
key, the same one that protects AI provider keys and SMTP passwords), decrypted
only in `credentials()` for the hub, and never returned by anything else.
"""
from __future__ import annotations

import json

import auth  # core
import db    # core


# ── keys ───────────────────────────────────────────────────────────────────────
def save_key(user_id, api_key: str, private_key: str, gateway: str, access: str,
             label: str | None = None) -> str:
    """Add a key, or replace the secret and host of one already stored. Returns its id."""
    with db.connect() as conn:
        row = conn.execute(
            """INSERT INTO exapi_keys (user_id, api_key, private_key_enc, gateway, access, label)
               VALUES (%s, %s, %s, %s, %s, %s)
               ON CONFLICT (user_id, api_key) DO UPDATE SET
                 private_key_enc = EXCLUDED.private_key_enc, gateway = EXCLUDED.gateway,
                 access = EXCLUDED.access, label = COALESCE(EXCLUDED.label, exapi_keys.label),
                 last_error = NULL, updated_at = now()
               RETURNING id""",
            (user_id, api_key, auth.encrypt(private_key), gateway, access, label)).fetchone()
        conn.commit()
    return str(row["id"])


def keys(user_id) -> list:
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT k.id, k.api_key, k.gateway, k.access, k.label, k.last_error, k.created_at,
                      COALESCE(array_agg(a.account) FILTER (WHERE a.account IS NOT NULL), '{}')
                        AS accounts
               FROM exapi_keys k LEFT JOIN exapi_accounts a ON a.key_id = k.id
               WHERE k.user_id = %s GROUP BY k.id ORDER BY k.created_at""",
            (user_id,)).fetchall()
    return [{"id": str(r["id"]), "api_key": mask(r["api_key"]), "gateway": r["gateway"],
             "access": r["access"], "label": r["label"], "last_error": r["last_error"],
             "accounts": sorted(str(a) for a in (r["accounts"] or [])),
             "private_key": "set"} for r in rows]


def delete_key(user_id, key_id) -> list:
    """Remove a key. Accounts listed by the Exness sign-in stay (they go back to
    needing a key); accounts that only existed through this key go with it."""
    with db.connect() as conn:
        accts = [r["account"] for r in conn.execute(
            "SELECT account FROM exapi_accounts WHERE user_id = %s AND key_id = %s",
            (user_id, key_id)).fetchall()]
        conn.execute("DELETE FROM exapi_accounts WHERE user_id = %s AND key_id = %s "
                     "AND NOT from_link", (user_id, key_id))
        conn.execute("UPDATE exapi_accounts SET key_id = NULL, status = 'needs_key', "
                     "updated_at = now() WHERE user_id = %s AND key_id = %s", (user_id, key_id))
        conn.execute("DELETE FROM exapi_keys WHERE user_id = %s AND id = %s", (user_id, key_id))
        conn.commit()
    return accts


def prune_keys(user_id) -> int:
    """Drop keys that no account uses any more (an account given a new key)."""
    with db.connect() as conn:
        n = conn.execute("""DELETE FROM exapi_keys k WHERE k.user_id = %s AND NOT EXISTS
                              (SELECT 1 FROM exapi_accounts a WHERE a.key_id = k.id)
                            RETURNING id""", (user_id,)).fetchall()
        conn.commit()
    return len(n)


def mask(api_key: str) -> str:
    s = str(api_key or "")
    return (s[:6] + "…" + s[-4:]) if len(s) > 12 else "set"


# ── accounts ───────────────────────────────────────────────────────────────────
_FIELDS = ("name", "currency", "leverage", "account_status", "trade_mode", "execution_mode",
           "is_real", "platform", "server", "account_type", "balance")


def upsert_account(user_id, account, *, key_id=None, from_link=None, status=None,
                   info: dict | None = None, seen: bool = False, **fields) -> None:
    """Create or update one account. Only the fields given are written."""
    account = str(account)
    cols = {k: v for k, v in fields.items() if k in _FIELDS and v is not None}
    with db.connect() as conn:
        conn.execute("INSERT INTO exapi_accounts (user_id, account, status) VALUES (%s, %s, %s) "
                     "ON CONFLICT (user_id, account) DO NOTHING",
                     (user_id, account, status or ("active" if key_id else "needs_key")))
        sets, args = [], []
        for k, v in cols.items():
            sets.append(f"{k} = %s")
            args.append(v)
        if key_id is not None:
            sets.append("key_id = %s")
            args.append(key_id)
        if from_link is not None:
            sets.append("from_link = %s")
            args.append(bool(from_link))
        if status is not None:
            sets.append("status = %s")
            args.append(status)
            if status == "active":
                sets.append("last_error = NULL")
        if info is not None:
            sets.append("info = info || %s::jsonb")
            args.append(json.dumps(info, default=str))
        if seen:
            sets.append("last_seen = now()")
        if sets:
            conn.execute(f"UPDATE exapi_accounts SET {', '.join(sets)}, updated_at = now() "
                         f"WHERE user_id = %s AND account = %s", (*args, user_id, account))
        conn.commit()


def set_access_point(user_id, account, access_point: str) -> None:
    with db.connect() as conn:
        conn.execute("UPDATE exapi_accounts SET access_point = %s WHERE user_id = %s "
                     "AND account = %s", (access_point, user_id, str(account)))
        conn.commit()


def set_error(user_id, account, message: str | None, status: str | None = None) -> None:
    with db.connect() as conn:
        if status:
            conn.execute("UPDATE exapi_accounts SET last_error = %s, status = %s, "
                         "updated_at = now() WHERE user_id = %s AND account = %s",
                         ((message or "")[:400] or None, status, user_id, str(account)))
        else:
            conn.execute("UPDATE exapi_accounts SET last_error = %s, updated_at = now() "
                         "WHERE user_id = %s AND account = %s",
                         ((message or "")[:400] or None, user_id, str(account)))
        conn.commit()


def account_row(user_id, account):
    with db.connect() as conn:
        return conn.execute(
            """SELECT a.*, k.access AS key_access, k.api_key AS key_api_key
               FROM exapi_accounts a LEFT JOIN exapi_keys k ON k.id = a.key_id
               WHERE a.user_id = %s AND a.account = %s""",
            (user_id, str(account))).fetchone()


def accounts(user_id) -> list:
    with db.connect() as conn:
        rows = conn.execute(
            """SELECT a.*, k.access AS key_access, k.api_key AS key_api_key, k.label AS key_label
               FROM exapi_accounts a LEFT JOIN exapi_keys k ON k.id = a.key_id
               WHERE a.user_id = %s ORDER BY a.added_at""", (user_id,)).fetchall()
    return [_public(r) for r in rows]


def _public(r) -> dict:
    return {
        "account": r["account"], "name": r["name"], "currency": r["currency"],
        "leverage": r["leverage"], "balance": float(r["balance"]) if r["balance"] is not None else None,
        "is_real": r["is_real"], "platform": r["platform"], "server": r["server"],
        "account_type": r["account_type"], "account_status": r["account_status"],
        "trade_mode": r["trade_mode"], "execution_mode": r["execution_mode"],
        "status": r["status"], "last_error": r["last_error"],
        "has_key": r["key_id"] is not None, "key_id": str(r["key_id"]) if r["key_id"] else None,
        "key": mask(r["key_api_key"]) if r["key_id"] else None,
        "key_label": r.get("key_label"),
        "read_only": bool(r["key_id"]) and r["key_access"] != "full",
        "from_link": r["from_link"],
        "last_seen": r["last_seen"].isoformat() if r["last_seen"] else None,
    }


def working_accounts(user_id) -> list:
    """Accounts the app can use: listed with a key, not errored out."""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT account FROM exapi_accounts WHERE user_id = %s AND key_id IS NOT NULL "
            "AND status <> 'needs_key' ORDER BY added_at", (user_id,)).fetchall()
    return [str(r["account"]) for r in rows]


def remove_account(user_id, account) -> bool:
    """Forget one account. A key that is left serving nothing is removed too:
    a Full-access key belongs to exactly one account."""
    with db.connect() as conn:
        row = conn.execute("DELETE FROM exapi_accounts WHERE user_id = %s AND account = %s "
                           "RETURNING key_id", (user_id, str(account))).fetchone()
        if row and row["key_id"]:
            conn.execute("""DELETE FROM exapi_keys k WHERE k.id = %s AND NOT EXISTS
                              (SELECT 1 FROM exapi_accounts a WHERE a.key_id = k.id)""",
                         (row["key_id"],))
        conn.execute("DELETE FROM exapi_tags WHERE user_id = %s AND account = %s",
                     (user_id, str(account)))
        conn.execute(
            """UPDATE exness_settings SET active_account = NULL
               WHERE user_id = %s AND active_broker = 'exness-api' AND active_account = %s""",
            (user_id, str(account)))
        conn.commit()
    return row is not None


def credentials(user_id, account) -> dict | None:
    """Everything the hub needs to talk to one account. The ONLY decrypting reader."""
    with db.connect() as conn:
        r = conn.execute(
            """SELECT a.account, a.access_point, a.key_id, k.api_key, k.private_key_enc,
                      k.gateway, k.access, k.updated_at
               FROM exapi_accounts a JOIN exapi_keys k ON k.id = a.key_id
               WHERE a.user_id = %s AND a.account = %s""",
            (user_id, str(account))).fetchone()
    if r is None:
        return None
    return {"account": r["account"], "access_point": r["access_point"],
            "api_key": r["api_key"], "private_key": auth.decrypt(r["private_key_enc"]),
            "gateway": r["gateway"], "access": r["access"],
            "fingerprint": f"{r['key_id']}:{r['updated_at'].timestamp()}"}


# ── tags: who placed a trade ───────────────────────────────────────────────────
def tag_set(user_id, account, ref_id, tag: str) -> None:
    if not tag or ref_id in (None, ""):
        return
    with db.connect() as conn:
        conn.execute("INSERT INTO exapi_tags (user_id, account, ref_id, tag) VALUES (%s,%s,%s,%s) "
                     "ON CONFLICT (user_id, account, ref_id) DO UPDATE SET tag = EXCLUDED.tag",
                     (user_id, str(account), str(ref_id), str(tag)[:64]))
        conn.commit()


def tags(user_id, account) -> dict:
    with db.connect() as conn:
        rows = conn.execute("SELECT ref_id, tag FROM exapi_tags WHERE user_id = %s AND account = %s",
                            (user_id, str(account))).fetchall()
    return {r["ref_id"]: r["tag"] for r in rows}
