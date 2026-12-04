-- Myfxbook retail long/short sentiment. Deliberately NOT a history: one row per
-- tracked symbol, overwritten in place every 10–30s, so the table stays tiny.
CREATE TABLE IF NOT EXISTS sentiment (
    symbol              TEXT PRIMARY KEY,
    category            TEXT NOT NULL,          -- major|cross|metal|energy|crypto|index
    long_percent        DOUBLE PRECISION,
    short_percent       DOUBLE PRECISION,
    long_volume         DOUBLE PRECISION,       -- API source only
    short_volume        DOUBLE PRECISION,
    long_positions      INTEGER,
    short_positions     INTEGER,
    total_positions     INTEGER,
    avg_long_price      DOUBLE PRECISION,
    avg_short_price     DOUBLE PRECISION,
    long_distance_pips  INTEGER,                -- HTML source only
    short_distance_pips INTEGER,
    popularity_percent  DOUBLE PRECISION,
    current_price       DOUBLE PRECISION,
    source              TEXT,
    fetched_at          TIMESTAMPTZ NOT NULL DEFAULT now()
);
