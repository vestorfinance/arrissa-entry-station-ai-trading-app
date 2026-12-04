"""SQLite-backed broker configuration.

One row per broker holds everything needed to talk to that broker's MT5 web
gateway, so plugging in a new broker is just another INSERT — no code changes.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, replace
from pathlib import Path

from .obfuscation import resolve_static_key

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "brokers.db"

SCHEMA = """
CREATE TABLE IF NOT EXISTS brokers (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    code               TEXT    NOT NULL UNIQUE,   -- short slug, e.g. "xm"
    name               TEXT    NOT NULL,          -- display name
    ws_scheme          TEXT    NOT NULL DEFAULT 'wss',
    ws_host            TEXT    NOT NULL,           -- e.g. mt5-6.xm-bz.com
    ws_path            TEXT    NOT NULL DEFAULT '/terminal',
    login_url          TEXT    NOT NULL,           -- "url" field in cmd 28, e.g. mt5.xm.com
    crypto_secret      TEXT    NOT NULL,           -- obfuscated static key from the bundle
    crypto_obfuscation TEXT    NOT NULL DEFAULT 'shift1',
    protocol_version   INTEGER NOT NULL DEFAULT 0,
    default_server     TEXT,                       -- e.g. "XMGlobal-MT5 6"
    servers            TEXT    NOT NULL DEFAULT '[]', -- JSON list of selectable server names
    build              INTEGER,
    origin             TEXT,                       -- Origin header for the WS handshake
    symbol_suffix      TEXT    NOT NULL DEFAULT '',-- appended to API symbols, e.g. "#"
    impersonate        TEXT    NOT NULL DEFAULT '',-- browser to impersonate (curl_cffi) for Cloudflare, e.g. "chrome"
    desktop_setup_url  TEXT,
    notes              TEXT,
    created_at         TEXT    NOT NULL DEFAULT (datetime('now')),
    updated_at         TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS accounts (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    account_number INTEGER NOT NULL UNIQUE,        -- the MT5 login number
    broker_code    TEXT    NOT NULL,               -- FK -> brokers.code
    password       TEXT    NOT NULL,               -- trade password (stored to trade)
    server         TEXT,                           -- trade server name, e.g. "XMGlobal-MT5 6"
    label          TEXT,
    full_margin    INTEGER NOT NULL DEFAULT 0,      -- size entries to balance at arm time
    allow_news     INTEGER NOT NULL DEFAULT 1,      -- include in account-less (broadcast) signals
    heist_scenario TEXT,                            -- money heist group: '0' | '1' | NULL(off)
    created_at     TEXT    NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS api_keys (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    api_key      TEXT    NOT NULL UNIQUE,
    label        TEXT,
    revoked      INTEGER NOT NULL DEFAULT 0,
    calls        INTEGER NOT NULL DEFAULT 0,
    last_used_at TEXT,
    created_at   TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- standard instruments as named by the signal sender (broker-agnostic)
CREATE TABLE IF NOT EXISTS signal_instruments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT    NOT NULL UNIQUE,          -- e.g. "EURUSD", "NASDAQ"
    category    TEXT    NOT NULL DEFAULT 'fx',    -- fx | metal | index | crypto | other
    enabled     INTEGER NOT NULL DEFAULT 1,
    default_lot REAL    NOT NULL DEFAULT 0.1,     -- copied to each new account
    sort_order  INTEGER NOT NULL DEFAULT 0,
    created_at  TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- per-account default lot for each signal instrument
CREATE TABLE IF NOT EXISTS account_lots (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    account_number INTEGER NOT NULL,
    signal_name    TEXT    NOT NULL,
    lot            REAL    NOT NULL DEFAULT 0.1,
    UNIQUE(account_number, signal_name)
);

-- resolves a signal instrument to a broker's real symbol, per broker+server
CREATE TABLE IF NOT EXISTS instrument_mappings (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    signal_name   TEXT    NOT NULL,               -- FK -> signal_instruments.name
    broker_code   TEXT    NOT NULL,
    server        TEXT    NOT NULL DEFAULT '',
    broker_symbol TEXT,                            -- resolved symbol; NULL = unmapped
    status        TEXT    NOT NULL DEFAULT 'unmapped',  -- auto | manual | unmapped
    match_type    TEXT,                            -- exact | suffix | alias | manual | none
    updated_at    TEXT    NOT NULL DEFAULT (datetime('now')),
    UNIQUE(signal_name, broker_code, server)
);

-- news-trading armings: a pre-computed execution plan for each scenario, held
-- warm so a single signal push fires trades on the hot path with no lookups.
CREATE TABLE IF NOT EXISTS armings (
    arming_id       TEXT    PRIMARY KEY,
    status          TEXT    NOT NULL DEFAULT 'armed',  -- armed|fired|expired|cancelled|error
    scenarios       TEXT    NOT NULL,                  -- JSON {signal: [{instrument,side}]}
    plan            TEXT    NOT NULL DEFAULT '{}',      -- JSON {signal: [leg,...]} computed
    raw             TEXT,                               -- raw payload as received
    expiry          TEXT,                               -- ISO-8601 UTC
    target_accounts INTEGER NOT NULL DEFAULT 0,
    fired_scenario  TEXT,
    fired_at        TEXT,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- append-only timeline of everything that happened for an arming
CREATE TABLE IF NOT EXISTS arming_logs (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    arming_id  TEXT NOT NULL,
    ts         TEXT NOT NULL DEFAULT (datetime('now','subsec')),
    level      TEXT NOT NULL DEFAULT 'info',           -- info|ok|warn|error
    event      TEXT NOT NULL,                          -- received|plan|warm|skip|signal|trade|...
    detail     TEXT                                    -- JSON
);
CREATE INDEX IF NOT EXISTS idx_arming_logs ON arming_logs(arming_id, id);

-- user-defined webhook strategies: each has its own X-Api-Key listener and a
-- decoded payload schema (which field is the symbol / direction).
CREATE TABLE IF NOT EXISTS strategies (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    name            TEXT    NOT NULL,
    api_key         TEXT    NOT NULL UNIQUE,          -- X-Api-Key for its webhook
    example_payload TEXT,                             -- the sample JSON provided
    schema          TEXT    NOT NULL DEFAULT '{}',    -- JSON: how to read a signal
    close_mode      TEXT    NOT NULL DEFAULT 'none',  -- none | duration | eod_utc
    close_seconds   INTEGER NOT NULL DEFAULT 0,       -- for duration mode
    close_opposite  INTEGER NOT NULL DEFAULT 0,       -- close running trade on opposite signal
    honor_management INTEGER NOT NULL DEFAULT 1,       -- act on payload management_action
    enabled         INTEGER NOT NULL DEFAULT 1,
    created_at      TEXT    NOT NULL DEFAULT (datetime('now'))
);

-- which accounts are subscribed to which strategy
CREATE TABLE IF NOT EXISTS account_strategies (
    account_number INTEGER NOT NULL,
    strategy_id    INTEGER NOT NULL,
    UNIQUE(account_number, strategy_id)
);

-- one row per trade a strategy opened (drives close-after + close-opposite)
CREATE TABLE IF NOT EXISTS strategy_positions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id    INTEGER NOT NULL,
    account_number INTEGER NOT NULL,
    signal_symbol  TEXT,
    broker_symbol  TEXT,
    side           INTEGER,                           -- 0 buy, 1 sell
    lot            REAL,
    ticket         INTEGER,
    comment        TEXT,
    status         TEXT NOT NULL DEFAULT 'open',       -- open|closed|failed|cancelled
    close_due_at   TEXT,                               -- ISO UTC or NULL
    opened_at      TEXT NOT NULL DEFAULT (datetime('now')),
    closed_at      TEXT,
    close_reason   TEXT
);
CREATE INDEX IF NOT EXISTS idx_strat_pos ON strategy_positions(strategy_id, status);

-- append-only log of signals received + actions taken per strategy
CREATE TABLE IF NOT EXISTS strategy_events (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    strategy_id INTEGER NOT NULL,
    ts          TEXT NOT NULL DEFAULT (datetime('now','subsec')),
    level       TEXT NOT NULL DEFAULT 'info',
    event       TEXT NOT NULL,
    detail      TEXT
);
CREATE INDEX IF NOT EXISTS idx_strat_events ON strategy_events(strategy_id, id);
"""

# seeded on first run — the signal sender's standard instrument list
_DEFAULT_SIGNALS = [
    ("USDJPY", "fx"), ("USDCHF", "fx"), ("GBPUSD", "fx"), ("AUDUSD", "fx"),
    ("EURUSD", "fx"), ("XAUUSD", "metal"), ("NZDUSD", "fx"), ("NASDAQ", "index"),
]


# lightweight migration for existing DBs (adds columns if missing)
_MIGRATIONS = [
    "ALTER TABLE brokers ADD COLUMN symbol_suffix TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE brokers ADD COLUMN servers TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE brokers ADD COLUMN impersonate TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE accounts ADD COLUMN server TEXT",
    "ALTER TABLE accounts ADD COLUMN full_margin INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE accounts ADD COLUMN allow_news INTEGER NOT NULL DEFAULT 1",
    "ALTER TABLE accounts ADD COLUMN heist_scenario TEXT",
    "ALTER TABLE signal_instruments ADD COLUMN default_lot REAL NOT NULL DEFAULT 0.1",
    "ALTER TABLE strategies ADD COLUMN honor_management INTEGER NOT NULL DEFAULT 1",
]


@dataclass
class Broker:
    code: str
    name: str
    ws_scheme: str
    ws_host: str
    ws_path: str
    login_url: str
    crypto_secret: str
    crypto_obfuscation: str
    protocol_version: int
    default_server: str | None = None
    servers: str = "[]"          # JSON list of selectable server names
    build: int | None = None
    origin: str | None = None
    symbol_suffix: str = ""
    impersonate: str = ""
    desktop_setup_url: str | None = None
    notes: str | None = None
    id: int | None = None

    @property
    def ws_url(self) -> str:
        return f"{self.ws_scheme}://{self.ws_host}{self.ws_path}"

    @property
    def server_objects(self) -> list[dict]:
        """Servers as connection objects: ``{name, ws_host?, origin?, ...}``.

        Accepts legacy plain-string entries (treated as ``{name: str}``) and
        falls back to a single object for ``default_server``.
        """
        try:
            raw = json.loads(self.servers) if self.servers else []
        except (ValueError, TypeError):
            raw = []
        out: list[dict] = []
        for item in raw:
            if isinstance(item, str) and item:
                out.append({"name": item})
            elif isinstance(item, dict) and item.get("name"):
                out.append(item)
        if not out and self.default_server:
            out.append({"name": self.default_server})
        return out

    @property
    def server_names(self) -> list[str]:
        return [s["name"] for s in self.server_objects]

    def resolve_server(self, name: str | None) -> "Broker":
        """Return a Broker whose connection fields are overridden by the named
        server's config (blank overrides inherit the broker's own values)."""
        if not name:
            return self
        cfg = next((s for s in self.server_objects if s.get("name") == name), None)
        if not cfg:
            return self

        def pick(key: str, fallback):
            val = cfg.get(key)
            return val if val else fallback

        return replace(
            self,
            ws_host=pick("ws_host", self.ws_host),
            ws_scheme=pick("ws_scheme", self.ws_scheme),
            ws_path=pick("ws_path", self.ws_path),
            login_url=pick("login_url", self.login_url),
            crypto_secret=pick("crypto_secret", self.crypto_secret),
            origin=pick("origin", self.origin),
            impersonate=pick("impersonate", self.impersonate),
        )

    def api_symbol(self, symbol: str) -> str:
        """Map a plain API symbol to the broker symbol (e.g. BTCUSD -> BTCUSD#)."""
        if self.symbol_suffix and not symbol.endswith(self.symbol_suffix):
            return symbol + self.symbol_suffix
        return symbol

    @property
    def ws_origin(self) -> str:
        return self.origin or f"{self.ws_scheme.replace('ws', 'http')}://{self.ws_host}"

    def static_key(self) -> bytes:
        """Raw AES key bytes for this broker's cmd-0 handshake."""
        return resolve_static_key(self.crypto_secret, self.crypto_obfuscation)


class BrokerStore:
    def __init__(self, db_path: str | Path = DEFAULT_DB_PATH):
        self.db_path = str(db_path)
        self.conn = sqlite3.connect(self.db_path)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        for stmt in _MIGRATIONS:
            try:
                self.conn.execute(stmt)
            except sqlite3.OperationalError:
                pass  # column already exists
        # seed the signal instrument list on first run
        if not self.conn.execute("SELECT 1 FROM signal_instruments LIMIT 1").fetchone():
            for i, (name, cat) in enumerate(_DEFAULT_SIGNALS):
                self.conn.execute(
                    "INSERT OR IGNORE INTO signal_instruments (name, category, sort_order) "
                    "VALUES (?,?,?)", (name, cat, i))
        self.conn.commit()

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> "BrokerStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    # --- CRUD --------------------------------------------------------------
    def upsert(self, broker: Broker) -> None:
        cols = [
            "code", "name", "ws_scheme", "ws_host", "ws_path", "login_url",
            "crypto_secret", "crypto_obfuscation", "protocol_version",
            "default_server", "servers", "build", "origin", "symbol_suffix",
            "impersonate", "desktop_setup_url", "notes",
        ]
        values = [getattr(broker, c) for c in cols]
        placeholders = ", ".join("?" for _ in cols)
        updates = ", ".join(f"{c}=excluded.{c}" for c in cols if c != "code")
        self.conn.execute(
            f"INSERT INTO brokers ({', '.join(cols)}) VALUES ({placeholders}) "
            f"ON CONFLICT(code) DO UPDATE SET {updates}, updated_at=datetime('now')",
            values,
        )
        self.conn.commit()

    def get(self, code: str) -> Broker | None:
        row = self.conn.execute(
            "SELECT * FROM brokers WHERE code = ?", (code,)
        ).fetchone()
        return self._row_to_broker(row) if row else None

    def delete(self, code: str) -> bool:
        cur = self.conn.execute("DELETE FROM brokers WHERE code = ?", (code,))
        self.conn.commit()
        return cur.rowcount > 0

    def list(self) -> list[Broker]:
        rows = self.conn.execute("SELECT * FROM brokers ORDER BY code").fetchall()
        return [self._row_to_broker(r) for r in rows]

    @staticmethod
    def _row_to_broker(row: sqlite3.Row) -> Broker:
        return Broker(
            id=row["id"],
            code=row["code"],
            name=row["name"],
            ws_scheme=row["ws_scheme"],
            ws_host=row["ws_host"],
            ws_path=row["ws_path"],
            login_url=row["login_url"],
            crypto_secret=row["crypto_secret"],
            crypto_obfuscation=row["crypto_obfuscation"],
            protocol_version=row["protocol_version"],
            default_server=row["default_server"],
            servers=row["servers"] if "servers" in row.keys() else "[]",
            build=row["build"],
            origin=row["origin"],
            symbol_suffix=row["symbol_suffix"] if "symbol_suffix" in row.keys() else "",
            impersonate=row["impersonate"] if "impersonate" in row.keys() else "",
            desktop_setup_url=row["desktop_setup_url"],
            notes=row["notes"],
        )

    # --- accounts ----------------------------------------------------------
    def add_account(self, account_number: int, broker_code: str, password: str,
                    server: str | None = None, label: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO accounts (account_number, broker_code, password, server, label) "
            "VALUES (?,?,?,?,?) ON CONFLICT(account_number) DO UPDATE SET "
            "broker_code=excluded.broker_code, password=excluded.password, "
            "server=excluded.server, label=excluded.label",
            (account_number, broker_code, password, server, label),
        )
        self.conn.commit()

    def get_account(self, account_number: int) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM accounts WHERE account_number = ?", (account_number,)
        ).fetchone()
        return dict(row) if row else None

    def list_accounts(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM accounts ORDER BY account_number").fetchall()
        return [dict(r) for r in rows]

    def delete_account(self, account_number: int) -> bool:
        cur = self.conn.execute(
            "DELETE FROM accounts WHERE account_number = ?", (account_number,))
        self.conn.commit()
        return cur.rowcount > 0

    # --- api keys ----------------------------------------------------------
    def add_api_key(self, api_key: str, label: str | None = None) -> None:
        self.conn.execute(
            "INSERT INTO api_keys (api_key, label) VALUES (?, ?)",
            (api_key, label),
        )
        self.conn.commit()

    def list_api_keys(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM api_keys ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def get_api_key(self, api_key: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM api_keys WHERE api_key = ?", (api_key,)).fetchone()
        return dict(row) if row else None

    def revoke_api_key(self, api_key: str) -> bool:
        cur = self.conn.execute(
            "UPDATE api_keys SET revoked = 1 WHERE api_key = ?", (api_key,))
        self.conn.commit()
        return cur.rowcount > 0

    def delete_api_key(self, api_key: str) -> bool:
        cur = self.conn.execute(
            "DELETE FROM api_keys WHERE api_key = ?", (api_key,))
        self.conn.commit()
        return cur.rowcount > 0

    def revoke_api_key_by_id(self, key_id: int) -> bool:
        cur = self.conn.execute(
            "UPDATE api_keys SET revoked = 1 WHERE id = ?", (key_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def delete_api_key_by_id(self, key_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM api_keys WHERE id = ?", (key_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def touch_api_key(self, api_key: str) -> None:
        self.conn.execute(
            "UPDATE api_keys SET calls = calls + 1, "
            "last_used_at = datetime('now') WHERE api_key = ?", (api_key,))
        self.conn.commit()

    # --- signal instruments (the sender's standard list) -------------------
    def list_signal_instruments(self) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM signal_instruments ORDER BY sort_order, name").fetchall()
        return [dict(r) for r in rows]

    def add_signal_instrument(self, name: str, category: str = "fx") -> None:
        n = self.conn.execute(
            "SELECT COALESCE(MAX(sort_order), -1) + 1 FROM signal_instruments").fetchone()[0]
        self.conn.execute(
            "INSERT OR IGNORE INTO signal_instruments (name, category, sort_order) "
            "VALUES (?,?,?)", (name.strip().upper(), category, n))
        self.conn.commit()

    def set_signal_enabled(self, name: str, enabled: bool) -> None:
        self.conn.execute("UPDATE signal_instruments SET enabled = ? WHERE name = ?",
                          (1 if enabled else 0, name))
        self.conn.commit()

    def delete_signal_instrument(self, name: str) -> bool:
        cur = self.conn.execute("DELETE FROM signal_instruments WHERE name = ?", (name,))
        self.conn.execute("DELETE FROM instrument_mappings WHERE signal_name = ?", (name,))
        self.conn.commit()
        return cur.rowcount > 0

    # --- instrument mappings (per broker+server) ---------------------------
    def list_mappings(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM instrument_mappings").fetchall()
        return [dict(r) for r in rows]

    def get_mapping(self, signal_name: str, broker_code: str, server: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM instrument_mappings WHERE signal_name=? AND broker_code=? AND server=?",
            (signal_name, broker_code, server)).fetchone()
        return dict(row) if row else None

    def upsert_mapping(self, signal_name: str, broker_code: str, server: str,
                       broker_symbol: str | None, status: str, match_type: str) -> None:
        self.conn.execute(
            "INSERT INTO instrument_mappings "
            "(signal_name, broker_code, server, broker_symbol, status, match_type, updated_at) "
            "VALUES (?,?,?,?,?,?, datetime('now')) "
            "ON CONFLICT(signal_name, broker_code, server) DO UPDATE SET "
            "broker_symbol=excluded.broker_symbol, status=excluded.status, "
            "match_type=excluded.match_type, updated_at=datetime('now')",
            (signal_name, broker_code, server, broker_symbol, status, match_type))
        self.conn.commit()

    def resolve_symbol(self, signal_name: str, broker_code: str, server: str) -> str | None:
        row = self.conn.execute(
            "SELECT broker_symbol FROM instrument_mappings "
            "WHERE signal_name=? AND broker_code=? AND server=? AND status!='unmapped'",
            (signal_name, broker_code, server)).fetchone()
        return row[0] if row and row[0] else None

    def delete_mappings_for_broker(self, broker_code: str) -> None:
        self.conn.execute("DELETE FROM instrument_mappings WHERE broker_code = ?", (broker_code,))
        self.conn.commit()

    def set_signal_default_lot(self, name: str, lot: float) -> None:
        self.conn.execute("UPDATE signal_instruments SET default_lot = ? WHERE name = ?",
                          (lot, name))
        self.conn.commit()

    # --- per-account lots + full margin ------------------------------------
    def get_account_lots(self, account_number: int) -> list[dict]:
        """Effective lot per enabled signal: the account override, else the
        signal's default. ``is_default`` flags rows using the default."""
        rows = self.conn.execute(
            "SELECT si.name AS signal_name, si.category, si.default_lot, al.lot AS override "
            "FROM signal_instruments si "
            "LEFT JOIN account_lots al "
            "  ON al.signal_name = si.name AND al.account_number = ? "
            "WHERE si.enabled = 1 ORDER BY si.sort_order, si.name",
            (account_number,)).fetchall()
        out = []
        for r in rows:
            override = r["override"]
            out.append({
                "signal_name": r["signal_name"],
                "category": r["category"],
                "lot": override if override is not None else r["default_lot"],
                "is_default": override is None,
            })
        return out

    def set_account_lot(self, account_number: int, signal_name: str, lot: float) -> None:
        self.conn.execute(
            "INSERT INTO account_lots (account_number, signal_name, lot) VALUES (?,?,?) "
            "ON CONFLICT(account_number, signal_name) DO UPDATE SET lot = excluded.lot",
            (account_number, signal_name, lot))
        self.conn.commit()

    def resolve_lot(self, account_number: int, signal_name: str) -> float:
        row = self.conn.execute(
            "SELECT COALESCE("
            "  (SELECT lot FROM account_lots WHERE account_number=? AND signal_name=?),"
            "  (SELECT default_lot FROM signal_instruments WHERE name=?), 0.1)",
            (account_number, signal_name, signal_name)).fetchone()
        return row[0]

    def set_full_margin(self, account_number: int, enabled: bool) -> None:
        self.conn.execute("UPDATE accounts SET full_margin = ? WHERE account_number = ?",
                          (1 if enabled else 0, account_number))
        self.conn.commit()

    def set_allow_news(self, account_number: int, enabled: bool) -> None:
        self.conn.execute("UPDATE accounts SET allow_news = ? WHERE account_number = ?",
                          (1 if enabled else 0, account_number))
        self.conn.commit()

    def news_accounts(self) -> list[dict]:
        """Accounts that opt in to account-less (broadcast) signals. Money-heist
        accounts are excluded — they only ever run their heist scenario."""
        rows = self.conn.execute(
            "SELECT * FROM accounts WHERE allow_news = 1 "
            "AND (heist_scenario IS NULL OR heist_scenario = '') "
            "ORDER BY account_number").fetchall()
        return [dict(r) for r in rows]

    def set_heist(self, account_number: int, scenario: str | None) -> None:
        """Assign an account to a money-heist scenario group ('0'/'1'), or None
        to remove it from money heist."""
        val = scenario if scenario in ("0", "1") else None
        self.conn.execute("UPDATE accounts SET heist_scenario = ? WHERE account_number = ?",
                          (val, account_number))
        self.conn.commit()

    def heist_accounts(self) -> list[dict]:
        """Accounts assigned to a money-heist scenario group."""
        rows = self.conn.execute(
            "SELECT * FROM accounts WHERE heist_scenario IN ('0','1') "
            "ORDER BY heist_scenario, account_number").fetchall()
        return [dict(r) for r in rows]

    def delete_account_lots(self, account_number: int) -> None:
        self.conn.execute("DELETE FROM account_lots WHERE account_number = ?", (account_number,))
        self.conn.commit()

    # --- strategies (webhook trading) --------------------------------------
    def create_strategy(self, name: str, api_key: str, example_payload: str,
                        schema: str, close_mode: str, close_seconds: int,
                        close_opposite: bool, honor_management: bool = True) -> int:
        cur = self.conn.execute(
            "INSERT INTO strategies (name, api_key, example_payload, schema, "
            "close_mode, close_seconds, close_opposite, honor_management) "
            "VALUES (?,?,?,?,?,?,?,?)",
            (name, api_key, example_payload, schema, close_mode, int(close_seconds),
             1 if close_opposite else 0, 1 if honor_management else 0))
        self.conn.commit()
        return cur.lastrowid

    def update_strategy(self, strategy_id: int, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE strategies SET {cols} WHERE id = ?",
                          (*fields.values(), strategy_id))
        self.conn.commit()

    def get_strategy(self, strategy_id: int) -> dict | None:
        row = self.conn.execute("SELECT * FROM strategies WHERE id = ?",
                                (strategy_id,)).fetchone()
        return dict(row) if row else None

    def get_strategy_by_key(self, api_key: str) -> dict | None:
        row = self.conn.execute("SELECT * FROM strategies WHERE api_key = ?",
                                (api_key,)).fetchone()
        return dict(row) if row else None

    def list_strategies(self) -> list[dict]:
        rows = self.conn.execute("SELECT * FROM strategies ORDER BY created_at DESC").fetchall()
        return [dict(r) for r in rows]

    def delete_strategy(self, strategy_id: int) -> bool:
        cur = self.conn.execute("DELETE FROM strategies WHERE id = ?", (strategy_id,))
        self.conn.execute("DELETE FROM account_strategies WHERE strategy_id = ?", (strategy_id,))
        self.conn.commit()
        return cur.rowcount > 0

    def set_account_strategy(self, account_number: int, strategy_id: int, on: bool) -> None:
        if on:
            self.conn.execute(
                "INSERT OR IGNORE INTO account_strategies (account_number, strategy_id) "
                "VALUES (?,?)", (account_number, strategy_id))
        else:
            self.conn.execute(
                "DELETE FROM account_strategies WHERE account_number=? AND strategy_id=?",
                (account_number, strategy_id))
        self.conn.commit()

    def strategy_accounts(self, strategy_id: int) -> list[dict]:
        rows = self.conn.execute(
            "SELECT a.* FROM accounts a JOIN account_strategies s "
            "ON a.account_number = s.account_number WHERE s.strategy_id = ? "
            "ORDER BY a.account_number", (strategy_id,)).fetchall()
        return [dict(r) for r in rows]

    def account_strategy_ids(self, account_number: int) -> list[int]:
        rows = self.conn.execute(
            "SELECT strategy_id FROM account_strategies WHERE account_number = ?",
            (account_number,)).fetchall()
        return [r[0] for r in rows]

    def add_strategy_position(self, strategy_id: int, account_number: int,
                              signal_symbol: str, broker_symbol: str, side: int,
                              lot: float, ticket: int | None, comment: str,
                              status: str, close_due_at: str | None) -> int:
        cur = self.conn.execute(
            "INSERT INTO strategy_positions (strategy_id, account_number, signal_symbol, "
            "broker_symbol, side, lot, ticket, comment, status, close_due_at) "
            "VALUES (?,?,?,?,?,?,?,?,?,?)",
            (strategy_id, account_number, signal_symbol, broker_symbol, side, lot,
             ticket, comment, status, close_due_at))
        self.conn.commit()
        return cur.lastrowid

    def update_strategy_position(self, pos_id: int, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE strategy_positions SET {cols} WHERE id = ?",
                          (*fields.values(), pos_id))
        self.conn.commit()

    def open_positions(self, strategy_id: int, account_number: int,
                       broker_symbol: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM strategy_positions WHERE strategy_id=? AND account_number=? "
            "AND broker_symbol=? AND status='open'",
            (strategy_id, account_number, broker_symbol)).fetchall()
        return [dict(r) for r in rows]

    def due_close_positions(self, now_iso: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM strategy_positions WHERE status='open' "
            "AND close_due_at IS NOT NULL AND close_due_at <= ? ORDER BY id",
            (now_iso,)).fetchall()
        return [dict(r) for r in rows]

    def list_strategy_positions(self, strategy_id: int, limit: int = 200) -> list[dict]:
        rows = self.conn.execute(
            "SELECT * FROM strategy_positions WHERE strategy_id=? "
            "ORDER BY id DESC LIMIT ?", (strategy_id, limit)).fetchall()
        return [dict(r) for r in rows]

    def add_strategy_event(self, strategy_id: int, event: str,
                           detail: str | None = None, level: str = "info") -> None:
        self.conn.execute(
            "INSERT INTO strategy_events (strategy_id, event, detail, level) VALUES (?,?,?,?)",
            (strategy_id, event, detail, level))
        self.conn.commit()

    def get_strategy_events(self, strategy_id: int, limit: int = 200) -> list[dict]:
        rows = self.conn.execute(
            "SELECT ts, level, event, detail FROM strategy_events "
            "WHERE strategy_id=? ORDER BY id DESC LIMIT ?", (strategy_id, limit)).fetchall()
        return [dict(r) for r in rows]

    # --- armings (news trading) --------------------------------------------
    def create_arming(self, arming_id: str, scenarios: str, raw: str | None,
                       expiry: str | None, target_accounts: int = 0) -> None:
        self.conn.execute(
            "INSERT INTO armings (arming_id, scenarios, raw, expiry, target_accounts) "
            "VALUES (?,?,?,?,?) ON CONFLICT(arming_id) DO UPDATE SET "
            "scenarios=excluded.scenarios, raw=excluded.raw, expiry=excluded.expiry, "
            "target_accounts=excluded.target_accounts, status='armed', "
            "plan='{}', fired_scenario=NULL, fired_at=NULL, "
            "created_at=datetime('now')",
            (arming_id, scenarios, raw, expiry, target_accounts))
        self.conn.commit()

    def update_arming(self, arming_id: str, **fields) -> None:
        if not fields:
            return
        cols = ", ".join(f"{k} = ?" for k in fields)
        self.conn.execute(f"UPDATE armings SET {cols} WHERE arming_id = ?",
                          (*fields.values(), arming_id))
        self.conn.commit()

    def get_arming(self, arming_id: str) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM armings WHERE arming_id = ?", (arming_id,)).fetchone()
        return dict(row) if row else None

    def list_armings(self, limit: int = 100) -> list[dict]:
        rows = self.conn.execute(
            "SELECT arming_id, status, scenarios, expiry, target_accounts, "
            "fired_scenario, fired_at, created_at FROM armings "
            "ORDER BY created_at DESC LIMIT ?", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def latest_active_arming(self) -> dict | None:
        row = self.conn.execute(
            "SELECT * FROM armings WHERE status = 'armed' "
            "ORDER BY created_at DESC LIMIT 1").fetchone()
        return dict(row) if row else None

    def expire_stale_armings(self, now_iso: str) -> list[str]:
        rows = self.conn.execute(
            "SELECT arming_id FROM armings WHERE status='armed' "
            "AND expiry IS NOT NULL AND expiry < ?", (now_iso,)).fetchall()
        ids = [r[0] for r in rows]
        if ids:
            self.conn.execute(
                "UPDATE armings SET status='expired' WHERE arming_id IN (%s)"
                % ",".join("?" * len(ids)), ids)
            self.conn.commit()
        return ids

    def add_arming_log(self, arming_id: str, event: str,
                       detail: str | None = None, level: str = "info") -> None:
        self.conn.execute(
            "INSERT INTO arming_logs (arming_id, event, detail, level) VALUES (?,?,?,?)",
            (arming_id, event, detail, level))
        self.conn.commit()

    def get_arming_logs(self, arming_id: str) -> list[dict]:
        rows = self.conn.execute(
            "SELECT ts, level, event, detail FROM arming_logs "
            "WHERE arming_id = ? ORDER BY id", (arming_id,)).fetchall()
        return [dict(r) for r in rows]
