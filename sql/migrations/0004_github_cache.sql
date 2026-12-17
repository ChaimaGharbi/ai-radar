-- Baseline: this table already existed before migrations, created at runtime with
-- IF NOT EXISTS, so applying this file to the running database changes nothing.
-- From 0008 on, a migration states a real change and does not use IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS github_cache (
    identity   text        NOT NULL,  -- who asked: 'anonymous' or 'sha256:' + hash of the token
    path       text        NOT NULL,  -- what was asked, e.g. /repos/a/b/releases/latest
    etag       text,                  -- GitHub's fingerprint of the answer, can be missing
    body       jsonb       NOT NULL,  -- the last full answer (a 304 has none)
    fetched_at timestamptz NOT NULL DEFAULT now(),  -- last 200: when the body last came in
    checked_at timestamptz NOT NULL DEFAULT now(),  -- last 200 or 304: when GitHub last confirmed it
    PRIMARY KEY (identity, path)
);
