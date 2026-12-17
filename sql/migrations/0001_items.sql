-- Baseline: this table already existed before migrations, created at runtime with
-- IF NOT EXISTS, so applying this file to the running database changes nothing.
-- From 0008 on, a migration states a real change and does not use IF NOT EXISTS.

CREATE TABLE IF NOT EXISTS items (
    source        text        NOT NULL,  -- 'github_release' or 'arxiv_paper'
    external_id   text        NOT NULL,  -- 'owner/name@tag' or the arXiv id: the same thing seen twice is one row
    title         text        NOT NULL,
    url           text        NOT NULL,  -- where it came from (provenance)
    published_at  timestamptz,           -- when the source says it happened
    first_seen_at timestamptz NOT NULL DEFAULT now(),  -- when the radar first saw it: never changes
    last_seen_at  timestamptz NOT NULL DEFAULT now(),  -- when the radar last saw it
    raw           jsonb       NOT NULL,  -- the source's own data, to reprocess later without asking again
    PRIMARY KEY (source, external_id)
);
-- words of the title and abstract, reduced to their root ("agents" -> "agent"), kept up to date by Postgres
ALTER TABLE items ADD COLUMN IF NOT EXISTS search tsvector GENERATED ALWAYS AS (
    to_tsvector('english'::regconfig, title || ' ' || coalesce(raw->>'summary', ''))
) STORED;
CREATE INDEX IF NOT EXISTS items_search ON items USING gin (search);
CREATE INDEX IF NOT EXISTS items_published ON items (source, published_at);
