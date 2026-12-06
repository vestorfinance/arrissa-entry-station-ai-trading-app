CREATE TABLE IF NOT EXISTS fedwatch_snapshots (
    id             BIGSERIAL PRIMARY KEY,
    fetched_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    as_of          TEXT,                  -- CME stamp as printed, e.g. "23 Jul 2026 04:02:38" (CT)
    as_of_ts       TIMESTAMPTZ,           -- the same stamp parsed (America/Chicago)
    current_rate   TEXT,                  -- current target rate, bps band e.g. "350-375"
    next_meeting   TEXT,                  -- nearest FOMC meeting, e.g. "29 Jul26"
    ease           DOUBLE PRECISION,      -- % probability of a cut at that meeting
    no_change      DOUBLE PRECISION,
    hike           DOUBLE PRECISION,
    data           JSONB NOT NULL         -- the full parsed payload (distribution, meetings, …)
);
CREATE INDEX IF NOT EXISTS idx_fedwatch_fetched ON fedwatch_snapshots(fetched_at DESC);
