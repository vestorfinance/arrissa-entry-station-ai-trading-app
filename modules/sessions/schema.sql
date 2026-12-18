-- Trading Sessions: each instrument's measured session profile, so a restart or an update does
-- not have to read weeks of bars again. Market facts, keyed by the account that served them.
CREATE TABLE IF NOT EXISTS session_profiles (
    account      TEXT NOT NULL,
    symbol       TEXT NOT NULL,
    days         INT  NOT NULL,
    profile      JSONB NOT NULL,
    offset_h     INT,
    computed_at  TIMESTAMPTZ NOT NULL DEFAULT now(),
    PRIMARY KEY (account, symbol, days)
);
