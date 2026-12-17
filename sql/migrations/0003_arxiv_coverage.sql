-- Baseline: this table already existed before migrations, created at runtime with
-- IF NOT EXISTS, so applying this file to the running database changes nothing.
-- From 0008 on, a migration states a real change and does not use IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS arxiv_coverage (
    category     text        NOT NULL,
    day          date        NOT NULL,   -- papers submitted on this UTC day
    total        integer     NOT NULL,   -- how many arXiv said exist
    collected    integer     NOT NULL,   -- how many we saved
    collected_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (category, day)
);
