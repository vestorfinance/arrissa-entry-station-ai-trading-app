-- Life Tokens. Per account: whether it is on, the balance its money rules are measured against, and
-- each agent's settings. Per agent and account: its life in each body part, alive or dead, what it
-- spent today. Every change is in the ledger, and each closed trade and finished goal counts once.
CREATE TABLE IF NOT EXISTS life_accounts (
    user_id        UUID NOT NULL,
    account        TEXT NOT NULL,
    enabled        BOOLEAN NOT NULL DEFAULT FALSE,
    enabled_at     TIMESTAMPTZ,
    basis_balance  NUMERIC(18,2),
    settings       JSONB NOT NULL DEFAULT '{}',
    updated_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, account)
);
CREATE TABLE IF NOT EXISTS life_state (
    user_id     UUID NOT NULL,
    account     TEXT NOT NULL,
    agent       TEXT NOT NULL,
    parts       JSONB NOT NULL DEFAULT '{}',
    alive       BOOLEAN NOT NULL DEFAULT TRUE,
    died_at     TIMESTAMPTZ,
    day         DATE,
    used_today  NUMERIC(18,4) NOT NULL DEFAULT 0,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (user_id, account, agent)
);
CREATE TABLE IF NOT EXISTS life_events (
    id          BIGSERIAL PRIMARY KEY,
    user_id     UUID NOT NULL,
    account     TEXT NOT NULL,
    agent       TEXT NOT NULL,
    kind        TEXT NOT NULL,
    action      TEXT,
    amount      NUMERIC(18,4) NOT NULL DEFAULT 0,
    part        TEXT,
    life_after  NUMERIC(18,4),
    note        TEXT,
    at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_life_events ON life_events(user_id, account, at DESC);
CREATE TABLE IF NOT EXISTS life_seen (
    key  TEXT PRIMARY KEY,
    at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- The owner's one switch for every account: off, no account counts life, each keeps its own setting.
CREATE TABLE IF NOT EXISTS life_user (
    user_id     UUID PRIMARY KEY,
    enabled     BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);
