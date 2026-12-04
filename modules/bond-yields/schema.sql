CREATE TABLE IF NOT EXISTS bond_yields (
    pid              TEXT PRIMARY KEY,      -- Investing.com stable pair id
    name             TEXT NOT NULL,         -- e.g. "United Kingdom 10-Year"
    country          TEXT,
    currency         TEXT,                  -- the currency this yield reflects (USD, GBP…)
    tenor            TEXT,                  -- 2Y|5Y|10Y|30Y|…
    kind             TEXT,                  -- govbond | future
    last             DOUBLE PRECISION,      -- latest yield %, the forming bar's close
    prev_close       DOUBLE PRECISION,
    change           DOUBLE PRECISION,
    change_pct       DOUBLE PRECISION,
    as_of            TEXT,                  -- timestamp of the latest bar
    interval         TEXT,                  -- bar granularity (P1D, PT1H, …)
    history          JSONB NOT NULL DEFAULT '[]',   -- last ≤30 bars [{t,o,h,l,c}]
    affected_symbols TEXT[] NOT NULL DEFAULT '{}',  -- tradable symbols these rates move
    fetched_at       TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS idx_bond_yields_ccy ON bond_yields(currency);
CREATE INDEX IF NOT EXISTS idx_bond_yields_affected ON bond_yields USING GIN (affected_symbols);
