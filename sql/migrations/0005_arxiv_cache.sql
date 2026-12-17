-- Baseline: this table already existed before migrations, created at runtime with
-- IF NOT EXISTS, so applying this file to the running database changes nothing.
-- From 0008 on, a migration states a real change and does not use IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS arxiv_cache (
    query      text        PRIMARY KEY,           -- the exact search sent to arXiv
    papers     jsonb       NOT NULL,              -- the parsed answer
    total      integer     NOT NULL,              -- how many papers match in all
    fetched_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS rate_limits (
    host            text        PRIMARY KEY,      -- one row per API with a shared limit
    last_request_at timestamptz NOT NULL DEFAULT 'epoch'
);
INSERT INTO rate_limits (host) VALUES ('export.arxiv.org') ON CONFLICT DO NOTHING;
