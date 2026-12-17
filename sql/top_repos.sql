-- Which repos the papers of the last :days days point at most.
-- The answer to "what is my watch list missing", written by the research instead of by me.
--   psql "$DATABASE_URL" -v days=30 -f sql/top_repos.sql
SELECT e.to_id AS repo,
       count(DISTINCT e.from_id) AS papers    -- DISTINCT: one paper counts once, however it links
FROM edges e
JOIN items i
  ON e.from_source = i.source
 AND e.from_id     = i.external_id
WHERE e.kind = 'mentions_code'
  AND i.published_at > now() - make_interval(days => :days)
GROUP BY e.to_id
ORDER BY papers DESC, repo
LIMIT 10;
