SELECT i.published_at::date AS day,
       i.title,
       i.url,
       e.to_id AS repo
FROM items i
JOIN edges e
  ON e.from_source = i.source
 AND e.from_id = i.external_id
WHERE i.source = 'arxiv_paper'
  AND e.kind = 'mentions_code'
  AND i.published_at > now() - make_interval(days => :days)
ORDER BY i.published_at DESC, i.external_id;
