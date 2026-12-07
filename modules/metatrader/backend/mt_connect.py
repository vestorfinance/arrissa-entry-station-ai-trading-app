"""
Connecting an MT5 account: the login, what gets stored, and what never does.

Three jobs live here.

1. **connect** log in for real, read the account, and only then write a row.
   A connect that cannot trade must fail while the user is looking at the form,
   not on their first order a week later. So the expensive, failable part runs
   first and the database is touched last.

2. **the credential loader** the one function allowed to decrypt a stored
   password, handed to the hub so the hub itself never touches the database.

3. **the accounts view** the canonical account shape core and the agent read,
   identical to the one TradeLocker and Exness return, so nothing downstream
   learns which broker answered.

On storing the password: MT5 web login is `{account, plaintext password, url}`
on cmd 28 and there is **no refresh token**, so every reconnect needs it again.
It is Fernet-encrypted with the same key that protects provider keys and SMTP
credentials, it is never logged, and no endpoint returns it, `"set"` is all the
UI is ever told. See METATRADERPLAN.MD §2b; this is the one place in the app
where a third-party password is retained, and it is retained because the
protocol has no alternative.
"""
from __future__ import annotations

import auth  # core
import db    # core
import brokers as core_brokers

import mt_store
from mt_hub import HUB, LoginFailed, unreachable_reason
from mt5web import MT5Error, MT5WebClient
from mt5web.health import probe_broker


# ── login ──────────────────────────────────────────────────────────────────────
def _login_and_read(broker, account: int, password: str) -> dict:
    """One throwaway session: connect, log in, read the account snapshot.

    Used by connect and verify. The session is closed afterwards on purpose,
    the hub owns long-lived sessions, and a login done to validate a form should
    not leave a socket behind if the user then abandons the page.
    """
    async def go():
        client = MT5WebClient(broker)
        try:
            await client.connect()
            res = await client.login(int(account), password)
            acct = await client.get_account()
            # Proof the session can actually see the market. A login that
            # succeeds against an account with no instruments is a login that
            # will fail confusingly later.
            try:
                symbols = await client.get_symbols()
            except Exception:
                symbols = []
            return {
                "session_id": res.session_id,
                "account_info": acct.to_dict(),
                "symbol_count": len(symbols),
            }
        finally:
            try:
                await client.close()
            except Exception:
                pass

    return HUB.run_raw(go)


def connect(user_id, broker_code: str, account, password: str,
            server: str | None = None, read_only: bool = False) -> dict:
    """Add (or re-authenticate) one MT5 account for this user."""
    broker = mt_store.find(broker_code)
    if broker is None:
        raise ValueError(f"Unknown broker '{broker_code}'. Ask your operator to add it.")
    # Exness is this module's broker. Any other needs the MT5 Gateway module, and a
    # broker someone imported for themselves is theirs alone.
    if not mt_store.usable(broker.code, user_id):
        raise ValueError(
            f"{broker.name} is not an Exness server. Connecting another broker needs the "
            f"MT5 Gateway module, which imports any broker from its web terminal.")
    try:
        account = int(str(account).strip())
    except ValueError:
        raise ValueError("An MT5 account number is digits only.") from None
    if not password:
        raise ValueError("The account password is required.")

    chosen = server or broker.default_server
    try:
        info = _login_and_read(broker.resolve_server(chosen), account, password)
    except MT5Error as e:
        raise LoginFailed(
            f"{broker.name} refused account {account}. Check the password, and that "
            f"the account lives on {chosen or 'the selected server'}."
        ) from e
    except Exception as e:
        # Network faults in words that name the cause: a failed name lookup on this
        # machine is not the broker, and used to escape as raw curl text.
        why = unreachable_reason(e, broker.resolve_server(chosen), chosen)
        if why is None:
            raise
        raise core_brokers.SessionExpired(why) from e

    a = info["account_info"]
    with db.connect() as conn:
        conn.execute(
            """INSERT INTO mt_accounts
                 (user_id, broker_code, account, password_enc, server, name,
                  currency, leverage, balance, is_real, read_only,
                  status, last_login, last_error)
               VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'active',now(),NULL)
               ON CONFLICT (user_id, broker_code, account) DO UPDATE SET
                 password_enc = EXCLUDED.password_enc, server = EXCLUDED.server,
                 name = EXCLUDED.name, currency = EXCLUDED.currency,
                 leverage = EXCLUDED.leverage, balance = EXCLUDED.balance,
                 is_real = EXCLUDED.is_real, read_only = EXCLUDED.read_only,
                 status = 'active', last_login = now(), last_error = NULL,
                 updated_at = now()""",
            (user_id, broker.code, str(account), auth.encrypt(password), chosen,
             a.get("name"), a.get("currency"), a.get("leverage"), a.get("balance"),
             _is_real(chosen), bool(read_only)),
        )
        conn.commit()

    # A session opened with the OLD password must not survive a password change.
    HUB.close_account(user_id, account)

    # Connecting a broker and then being told "no active trading account" is the
    # app asking you to finish a job you thought you had finished.
    active = core_brokers.ensure_active_account(user_id, "metatrader", [str(account)])
    return {
        "ok": True, "broker": broker.code, "broker_name": broker.name,
        "account": str(account), "server": chosen,
        "read_only": bool(read_only), "symbol_count": info["symbol_count"],
        "account_info": a, "active": active.get("active"),
    }


def verify(user_id, account) -> dict:
    """Re-log in a stored account and refresh what we know about it.

    This is the button that answers "is it still connected?", and the thing
    that records WHY when it is not, so the Accounts page can say so instead of
    showing a row that merely fails later.
    """
    row = _row(user_id, account)
    if row is None:
        raise core_brokers.NoAccount(f"Account {account} is not connected.")
    broker = mt_store.find(row["broker_code"])
    if broker is None:
        raise ValueError(f"Broker '{row['broker_code']}' is no longer in the catalogue.")
    try:
        info = _login_and_read(broker.resolve_server(row["server"]),
                               int(row["account"]), auth.decrypt(row["password_enc"]))
    except Exception as e:
        msg = f"{type(e).__name__}: {e}"[:300]
        with db.connect() as conn:
            conn.execute("UPDATE mt_accounts SET status = 'error', last_error = %s, "
                         "updated_at = now() WHERE id = %s", (msg, row["id"]))
            conn.commit()
        return {"ok": False, "account": row["account"], "error": msg}

    a = info["account_info"]
    with db.connect() as conn:
        conn.execute(
            """UPDATE mt_accounts SET name=%s, currency=%s, leverage=%s, balance=%s,
                 status='active', last_login=now(), last_error=NULL, updated_at=now()
               WHERE id = %s""",
            (a.get("name"), a.get("currency"), a.get("leverage"), a.get("balance"),
             row["id"]))
        conn.commit()
    return {"ok": True, "account": row["account"], "account_info": a,
            "symbol_count": info["symbol_count"]}


def _scope(only):
    """SQL for `only`: 'exness' is this module's card, 'others' the MT5 Gateway's.
    Two cards share one table, and each must see and remove only its own."""
    if only == "exness":
        return " AND broker_code = %s", (mt_store.EXNESS,)
    if only == "others":
        return " AND broker_code <> %s", (mt_store.EXNESS,)
    return "", ()


def disconnect(user_id, account=None, only=None) -> dict:
    """Remove one account, or every one (in `only`'s scope). The stored password
    goes with the row."""
    extra, args = _scope(only)
    with db.connect() as conn:
        if account is not None:
            gone = conn.execute(
                "DELETE FROM mt_accounts WHERE user_id = %s AND account = %s" + extra
                + " RETURNING account", (user_id, str(account), *args)).fetchall()
        else:
            gone = conn.execute(
                "DELETE FROM mt_accounts WHERE user_id = %s" + extra + " RETURNING account",
                (user_id, *args)).fetchall()
        # Only the ACCOUNT pointer is cleared: `active_broker` is NOT NULL, and a
        # user with no account is between accounts, not between brokers.
        conn.execute(
            """UPDATE exness_settings SET active_account = NULL
               WHERE user_id = %s AND active_broker = 'metatrader'
                 AND NOT EXISTS (SELECT 1 FROM mt_accounts
                                 WHERE user_id = %s AND account = active_account::text)""",
            (user_id, user_id))
        conn.commit()
    for r in gone:
        HUB.close_account(user_id, r["account"])
    return {"ok": True, "removed": [r["account"] for r in gone]}


# ── the credential loader the hub uses ─────────────────────────────────────────
def load_credentials(user_id, account) -> dict | None:
    """Everything needed to log this account in. The ONLY caller is the hub.

    Returns None rather than raising when the account is unknown, because the
    hub turns that into core's `NoAccount` with a sentence about connecting one.
    """
    row = _row(user_id, account)
    if row is None:
        return None
    broker = mt_store.find(row["broker_code"])
    if broker is None:
        return None
    return {
        "broker": broker,
        "account": row["account"],
        "password": auth.decrypt(row["password_enc"]),
        "server": row["server"],
        "read_only": row["read_only"],
    }


# ── reads ──────────────────────────────────────────────────────────────────────
def _row(user_id, account):
    with db.connect() as conn:
        return conn.execute(
            "SELECT id, broker_code, account, password_enc, server, read_only "
            "FROM mt_accounts WHERE user_id = %s AND account = %s",
            (user_id, str(account))).fetchone()


def _is_real(server: str | None) -> bool:
    """Live or demo, from the server name, MT5 has no flag for it.

    Every MetaTrader server name in the wild says which it is somewhere in the
    string ('Exness-MT5Real12', 'FxPro-MT5 Demo'). An unrecognised name is
    treated as REAL: calling a live account a demo is the more expensive of the
    two mistakes.
    """
    s = (server or "").lower()
    if any(w in s for w in ("demo", "trial", "practice", "contest")):
        return False
    return True


def accounts(user_id, only=None) -> list[dict]:
    extra, args = _scope(only)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT broker_code, account, server, name, currency, leverage, balance, "
            "       is_real, read_only, status, last_login, last_error, added_at "
            "FROM mt_accounts WHERE user_id = %s" + extra + " ORDER BY added_at",
            (user_id, *args)).fetchall()
    names = {b.code: b.name for b in mt_store.all_brokers()}
    return [{
        "broker": r["broker_code"], "broker_name": names.get(r["broker_code"], r["broker_code"]),
        "account": r["account"], "server": r["server"], "name": r["name"],
        "currency": r["currency"], "leverage": r["leverage"], "balance": r["balance"],
        "is_real": r["is_real"], "read_only": r["read_only"], "status": r["status"],
        "last_login": r["last_login"], "last_error": r["last_error"],
        "password": "set",            # never the value; see the module docstring
    } for r in rows]


# Every account here goes through this one module, so the module's own logo (Exness) would
# mark an FxPro or IC Markets account as Exness. Each account carries its own: Exness's for
# Exness, MetaTrader 5's for any other broker. New file names, not icon.png: Cloudflare keeps
# an asset URL for a day.
EXNESS_LOGO = "/api/modules/metatrader/asset/exness-mt5.png"
MT5_LOGO = "/api/modules/metatrader/asset/mt5-logo.png"


def account_logo(broker_code) -> str:
    return EXNESS_LOGO if str(broker_code or "").lower() == mt_store.EXNESS else MT5_LOGO


def accounts_view(user_id, only=None) -> dict:
    """The Accounts page, in the shape every broker returns.

    `accounts` holds the CANONICAL keys, the same ones Exness and TradeLocker
    emit: so the agent, the pickers and the API read one shape regardless of
    which broker answered. `connections` carries the MT-specific detail the card
    needs on top of that.
    """
    accs = accounts(user_id, only)
    live = {(s["account"]) for s in HUB.sessions_view()}
    return {
        "connected": bool(accs),
        "brokers": mt_store.listing(user_id),
        "mt5_logo": MT5_LOGO,
        "connections": [dict(a, live=a["account"] in live, logo=account_logo(a["broker"])) for a in accs],
        "accounts": [{
            "logo": account_logo(a["broker"]),
            "account_number": a["account"],
            "account_type": a["name"] or a["broker_name"],
            "server": a["server"],
            "currency": a["currency"],
            "balance": a["balance"],
            "is_real": a["is_real"],
            "is_archived": a["status"] != "active",
            "platform": "mt5",
            "broker": a["broker"],
            "read_only": a["read_only"],
        } for a in accs if a["status"] == "active"],
    }


def probe(broker_code: str) -> dict:
    """Handshake one broker's gateway: reachable, and is our static key valid."""
    broker = mt_store.find(broker_code)
    if broker is None:
        raise ValueError(f"Unknown broker '{broker_code}'.")
    return HUB.run_raw(lambda: probe_broker(broker), timeout=20)


# The hub reads credentials through us and never touches the database itself.
HUB.set_loader(load_credentials)
