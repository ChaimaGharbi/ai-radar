-- Papers of the last :days days whose authors named their code, newest first.
-- One row per link, so a paper that names two repos appears twice.
--   psql "$DATABASE_URL" -v days=7 -f sql/papers_with_code.sql
SELECT i.published_at::date AS day,
       i.title,
       i.url,
       e.to_id AS repo
FROM items i
JOIN edges e
  ON e.from_source = i.source        -- an id is only unique inside its source,
 AND e.from_id     = i.external_id   -- so the join needs both halves of the key
WHERE i.source = 'arxiv_paper'
  AND e.kind = 'mentions_code'
  AND i.published_at > now() - make_interval(days => :days)
ORDER BY i.published_at DESC, i.external_id;
