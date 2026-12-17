-- Baseline: this table already existed before migrations, created at runtime with
-- IF NOT EXISTS, so applying this file to the running database changes nothing.
-- From 0008 on, a migration states a real change and does not use IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS repo_candidates (
    repo                 text PRIMARY KEY,
    papers               integer NOT NULL,
    independent_papers   integer NOT NULL,
    stars                integer,
    pushed_at            timestamptz,
    has_release          boolean,
    archived             boolean,
    is_fork              boolean,
    missing              boolean NOT NULL DEFAULT false,
    checked_at           timestamptz
);
