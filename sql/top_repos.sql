SELECT e.to_id AS repo,
       count(DISTINCT e.from_id) AS papers
FROM edges e
JOIN items i
  ON e.from_source = i.source
 AND e.from_id     = i.external_id
WHERE e.kind = 'mentions_code'
  AND i.published_at > now() - make_interval(days => :days)
GROUP BY e.to_id
ORDER BY papers DESC, repo
LIMIT 10;
