-- Baseline: this table already existed before migrations, created at runtime with
-- IF NOT EXISTS, so applying this file to the running database changes nothing.
-- From 0008 on, a migration states a real change and does not use IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS collector_runs (
    started_at  timestamptz PRIMARY KEY,
    seconds     real        NOT NULL,
    summary     jsonb       NOT NULL
);
