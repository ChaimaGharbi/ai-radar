-- Baseline: this table already existed before migrations, created at runtime with
-- IF NOT EXISTS, so applying this file to the running database changes nothing.
-- From 0008 on, a migration states a real change and does not use IF NOT EXISTS.

-- a link between two things the radar knows about. The target does not have to be collected:
-- "which repos do papers link to" is how the watch list grows (C-05 decision, 2026-12-14)
CREATE TABLE IF NOT EXISTS edges (
    from_source   text        NOT NULL,   -- 'arxiv_paper'
    from_id       text        NOT NULL,   -- '2612.17171'
    to_source     text        NOT NULL,   -- 'github_repo'
    to_id         text        NOT NULL,   -- 'ymeng3/assay', lowercase
    kind          text        NOT NULL,   -- 'mentions_code'
    found_by      text        NOT NULL,   -- 'arxiv_comment': how it was found, so a wrong rule can be undone
    evidence      text,                   -- the text it came from, to check by eye
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (from_source, from_id, to_source, to_id, kind)
);
CREATE INDEX IF NOT EXISTS edges_to ON edges (to_source, to_id);
