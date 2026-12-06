CREATE TABLE IF NOT EXISTS truth_users (
    account_id   TEXT PRIMARY KEY,          -- Truth Social numeric account id
    handle       TEXT NOT NULL,
    display_name TEXT,
    watch        BOOLEAN NOT NULL DEFAULT true,   -- continuously listened to?
    added_at     TIMESTAMPTZ NOT NULL DEFAULT now(),
    last_checked TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS truth_posts (
    post_id       TEXT PRIMARY KEY,            -- Truth Social status id (dedup)
    account_id    TEXT NOT NULL,
    handle        TEXT NOT NULL,
    posted_at     TIMESTAMPTZ NOT NULL,
    content       TEXT NOT NULL,
    origin        TEXT NOT NULL DEFAULT 'original',   -- original | repost
    fetched_at    TIMESTAMPTZ NOT NULL DEFAULT now(),
    impact        TEXT,                        -- 'high' | 'low' | NULL (unclassified), market impact
    impact_reason TEXT,                        -- one-line reason from the classifier
    classified_at TIMESTAMPTZ                  -- when the DeepSeek gate labelled it
);
-- The impact columns above only land on a database young enough for the CREATE
-- TABLE to have run. On one that already had truth_posts, IF NOT EXISTS skips
-- the whole statement and the index below dies on a column that was never
-- added: which is how a restored older dump loses this module at startup.
ALTER TABLE truth_posts ADD COLUMN IF NOT EXISTS impact        TEXT;
ALTER TABLE truth_posts ADD COLUMN IF NOT EXISTS impact_reason TEXT;
ALTER TABLE truth_posts ADD COLUMN IF NOT EXISTS classified_at TIMESTAMPTZ;

CREATE INDEX IF NOT EXISTS idx_truth_posts_acct ON truth_posts(account_id, posted_at DESC);
CREATE INDEX IF NOT EXISTS idx_truth_posts_handle ON truth_posts(lower(handle), posted_at DESC);
CREATE INDEX IF NOT EXISTS idx_truth_posts_impact ON truth_posts(impact, posted_at DESC);

-- Why a post has no label yet. NULL impact used to mean both "not looked at" and
-- "the classifier could not reach a model", which are different problems and only
-- one of them is worth showing somebody.
ALTER TABLE truth_posts ADD COLUMN IF NOT EXISTS classify_attempts INT NOT NULL DEFAULT 0;
ALTER TABLE truth_posts ADD COLUMN IF NOT EXISTS classify_error TEXT;
ALTER TABLE truth_posts ADD COLUMN IF NOT EXISTS classify_model TEXT;
