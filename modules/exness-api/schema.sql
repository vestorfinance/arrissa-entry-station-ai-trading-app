-- Exness Official API: keys, accounts, the Exness sign-in, and local trade tags.
--
-- Every column added after the first release goes in as its own
-- `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` at the bottom, never inside a
-- CREATE: a CREATE TABLE IF NOT EXISTS is skipped whole on a database that
-- already has the table, so a column added inside one never lands on an
-- existing install.

-- One Trader API key. The private key is Fernet-encrypted with the app's key,
-- never logged and never returned by any endpoint ("set" is all the UI sees).
-- `access` is what Exness issued it as: 'full' trades exactly one account,
-- 'read' reads up to ten.
CREATE TABLE IF NOT EXISTS exapi_keys (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id         UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    api_key         TEXT NOT NULL,
    private_key_enc TEXT NOT NULL,
    gateway         TEXT NOT NULL,
    access          TEXT NOT NULL DEFAULT 'full',
    label           TEXT,
    last_error      TEXT,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, api_key)
);

-- One Exness account of one user. It arrives either from the Exness sign-in
-- (listed, `key_id` NULL until a key is added) or from a key. Only an account
-- with a key is a working account for the app.
CREATE TABLE IF NOT EXISTS exapi_accounts (
    user_id        UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account        TEXT NOT NULL,
    key_id         UUID REFERENCES exapi_keys(id) ON DELETE SET NULL,
    from_link      BOOLEAN NOT NULL DEFAULT false,   -- listed by the Exness sign-in
    access_point   TEXT,                             -- cached discovery answer
    name           TEXT,
    currency       TEXT,
    leverage       INT,
    account_status TEXT,                             -- active | close_only
    trade_mode     TEXT,
    execution_mode TEXT,
    is_real        BOOLEAN,
    platform       TEXT,
    server         TEXT,
    account_type   TEXT,
    balance        NUMERIC,
    info           JSONB NOT NULL DEFAULT '{}'::jsonb,
    status         TEXT NOT NULL DEFAULT 'active',   -- active | needs_key | error
    last_error     TEXT,
    last_seen      TIMESTAMPTZ,                      -- last time the sign-in listed it
    added_at       TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, account)
);
CREATE INDEX IF NOT EXISTS idx_exapi_accounts_key ON exapi_accounts(key_id);

-- The Exness sign-in (OAuth 2.1 + PKCE), one per user. Tokens encrypted.
CREATE TABLE IF NOT EXISTS exapi_links (
    user_id       UUID PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    client_id     TEXT NOT NULL,
    redirect_uri  TEXT NOT NULL,
    access_enc    TEXT,
    refresh_enc   TEXT,
    expires_at    TIMESTAMPTZ,
    scope         TEXT,
    tools         JSONB NOT NULL DEFAULT '[]'::jsonb,
    accounts_tool TEXT,
    last_sync     TIMESTAMPTZ,
    last_error    TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    updated_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Exness registers clients dynamically, one per redirect address. Reused.
CREATE TABLE IF NOT EXISTS exapi_oauth_clients (
    redirect_uri TEXT PRIMARY KEY,
    client_id    TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- A sign-in in flight: the PKCE verifier waits here for the callback.
CREATE TABLE IF NOT EXISTS exapi_oauth_pending (
    state        TEXT PRIMARY KEY,
    user_id      UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    verifier     TEXT NOT NULL,
    redirect_uri TEXT NOT NULL,
    return_to    TEXT,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Who placed a trade. Exness takes a comment on an order but returns none on
-- positions, so the app's own tag is remembered here, by position or order id.
CREATE TABLE IF NOT EXISTS exapi_tags (
    user_id    UUID NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    account    TEXT NOT NULL,
    ref_id     TEXT NOT NULL,
    tag        TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, account, ref_id)
);

-- ── additive migrations (append only, never edit the CREATEs above) ──────────
