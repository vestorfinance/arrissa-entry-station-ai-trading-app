-- MetaTrader Gateway: broker catalogue and per-user accounts.
--
-- Two tables, and the split between them is the point: a BROKER is operator
-- knowledge (where the gateway is, what static key its bundle ships), shared by
-- everyone on the instance; an ACCOUNT is one user's login at one broker.
--
-- Every column added after the first release goes in as its own
-- `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` below the CREATEs, never inside
-- them: a CREATE TABLE IF NOT EXISTS is skipped whole on a database that
-- already has the table, so a column added inside one never lands on an
-- existing install. That is exactly how truth-social lost itself at startup
-- (deployment.md §17e).

CREATE TABLE IF NOT EXISTS mt_brokers (
    id                 SERIAL PRIMARY KEY,
    code               TEXT UNIQUE NOT NULL,          -- 'exness', 'xm', 'fxpro'
    name               TEXT NOT NULL,
    ws_scheme          TEXT NOT NULL DEFAULT 'wss',
    ws_host            TEXT NOT NULL,
    ws_path            TEXT NOT NULL DEFAULT '/terminal',
    login_url          TEXT NOT NULL,                 -- the `url` the terminal sends on cmd 28
    crypto_secret      TEXT NOT NULL,                 -- OBFUSCATED static key, as it appears in the bundle
    crypto_obfuscation TEXT NOT NULL DEFAULT 'shift1',
    protocol_version   INT  NOT NULL DEFAULT 3,
    default_server     TEXT,
    servers            JSONB NOT NULL DEFAULT '[]'::jsonb,
    build              INT,
    origin             TEXT,
    symbol_suffix      TEXT NOT NULL DEFAULT '',      -- 'BTCUSD' -> 'BTCUSD#' on XM
    impersonate        TEXT NOT NULL DEFAULT '',      -- curl_cffi target for Cloudflare-fronted gateways
    desktop_setup_url  TEXT,
    notes              TEXT,
    created_at         TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at         TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- One user's login at one broker.
--
-- `password_enc` is the uncomfortable one, and it is deliberate: MT5 web login
-- is {account, PLAINTEXT password, url} on cmd 28 and there is no refresh
-- token, so every reconnect, after an idle reap, a restart, a dropped socket,
-- needs the password again. Fernet-encrypted with the same key that protects
-- provider keys and SMTP credentials; never logged, never returned by any
-- endpoint, reported only as "set". See METATRADERPLAN.MD §2b.
CREATE TABLE IF NOT EXISTS mt_accounts (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id      UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    broker_code  TEXT NOT NULL REFERENCES mt_brokers(code) ON DELETE RESTRICT,
    account      TEXT NOT NULL,                       -- MT5 login number, as text
    password_enc TEXT NOT NULL,
    server       TEXT,
    name         TEXT,
    currency     TEXT,
    leverage     INT,
    balance      NUMERIC,
    is_real      BOOLEAN,
    -- An investor password logs in and reads perfectly well but cannot trade.
    -- Knowing which one we hold turns "retcode 10027" into a sentence.
    read_only    BOOLEAN NOT NULL DEFAULT false,
    status       TEXT NOT NULL DEFAULT 'active',
    last_login   TIMESTAMPTZ,
    last_error   TEXT,
    added_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, broker_code, account)
);

CREATE INDEX IF NOT EXISTS idx_mt_accounts_user   ON mt_accounts(user_id);
CREATE INDEX IF NOT EXISTS idx_mt_accounts_broker ON mt_accounts(broker_code);

-- ── additive migrations (append only, never edit the CREATEs above) ──────────

-- A broker a USER imported (MT5 Gateway module), visible to that user only. NULL
-- is an operator broker, shared. Plain column, no foreign key: a user's broker
-- outliving the user is harmless, a cascade colliding with mt_accounts' RESTRICT
-- is not.
ALTER TABLE mt_brokers ADD COLUMN IF NOT EXISTS owner_id UUID;
