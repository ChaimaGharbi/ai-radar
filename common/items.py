"""
The radar's store of things it has seen (ADR-0005), shared by the collector and the servers.
For papers it also records which category and day were collected completely, so a tool knows
when it can answer from here instead of asking arXiv live (ADR-0007).
"""
from dataclasses import asdict
from datetime import date, datetime, time, timedelta, timezone

import psycopg
from psycopg.types.json import Jsonb


# a day counts as covered if it was collected completely in the last 24 hours,
# or collected completely at least 3 days after it ended (late papers have shown up by then)
COVERAGE_RULE = """
    collected >= total
    AND (collected_at > now() - interval '24 hours' OR collected_at::date >= day + 3)
"""


async def save_item(conn, source, external_id, title, url, published_at, raw) -> bool:
    """Insert, or only move last_seen_at if it's already there. Returns True if it was new."""
    cur = await conn.execute(
        """INSERT INTO items (source, external_id, title, url, published_at, raw)
           VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (source, external_id) DO UPDATE SET last_seen_at = now(), raw = EXCLUDED.raw
           RETURNING (xmax = 0)""",   # xmax = 0 only for a row this statement inserted
        (source, external_id, title, url, published_at, Jsonb(raw)),
    )
    (inserted,) = await cur.fetchone()
    return inserted


async def save_edge(conn, from_source, from_id, to_source, to_id, kind, found_by, evidence) -> bool:
    """Insert a link, or do nothing if it is already there. Returns True if it was new."""
    cur = await conn.execute(
        """INSERT INTO edges (from_source, from_id, to_source, to_id, kind, found_by, evidence)
           VALUES (%s, %s, %s, %s, %s, %s, %s)
           ON CONFLICT DO NOTHING RETURNING true""",
        (from_source, from_id, to_source, to_id, kind, found_by, evidence),
    )
    return await cur.fetchone() is not None


def day_bounds(first: date, last: date) -> tuple[datetime, datetime]:
    """From the start of the first day to the start of the day after the last, in UTC."""
    start = datetime.combine(first, time.min, tzinfo=timezone.utc)
    end = datetime.combine(last + timedelta(days=1), time.min, tzinfo=timezone.utc)
    return start, end


class PaperStore:
    def __init__(self, url: str):
        self.url = url

    async def _connect(self) -> psycopg.AsyncConnection:
        return await psycopg.AsyncConnection.connect(self.url, autocommit=True)

    async def setup(self) -> None:
        """The schema comes from sql/migrations, applied by common/migrate.py, not from here."""
        async with await self._connect() as conn:
            await conn.execute("SELECT 1")

    async def covers(self, category: str, first: date, last: date) -> bool:
        wanted = (last - first).days + 1
        async with await self._connect() as conn:
            cur = await conn.execute(
                f"SELECT count(*) FROM arxiv_coverage WHERE category = %s AND day BETWEEN %s AND %s AND {COVERAGE_RULE}",
                (category, first, last),
            )
            (covered,) = await cur.fetchone()
        return covered == wanted

    async def search(self, category: str, first: date, last: date, keywords: str | None,
                     limit: int) -> tuple[list[dict], int]:
        """Newest first. Returns (papers as stored, how many match in all)."""
        start, end = day_bounds(first, last)
        where = """source = 'arxiv_paper' AND raw->'categories' ? %(category)s
                   AND published_at >= %(start)s AND published_at < %(end)s
                   AND (%(keywords)s::text IS NULL OR search @@ plainto_tsquery('english', %(keywords)s))"""
        params = {"category": category, "start": start, "end": end, "keywords": keywords or None, "limit": limit}
        async with await self._connect() as conn:
            total = (await (await conn.execute(f"SELECT count(*) FROM items WHERE {where}", params)).fetchone())[0]
            cur = await conn.execute(
                f"SELECT raw FROM items WHERE {where} ORDER BY published_at DESC LIMIT %(limit)s", params)
            papers = [row[0] for row in await cur.fetchall()]
        return papers, total

    async def papers_with_code(self, first: date, last: date, category: str | None,
                               limit: int) -> list[dict]:
        """Papers of these days whose authors named their code, newest first, one row per paper."""
        start, end = day_bounds(first, last)
        async with await self._connect() as conn:
            cur = await conn.execute(
                """SELECT i.external_id, i.title, i.url, i.published_at,
                          array_agg(DISTINCT e.to_id) AS repos
                   FROM items i
                   JOIN edges e ON e.from_source = i.source AND e.from_id = i.external_id
                   WHERE i.source = 'arxiv_paper' AND e.kind = 'mentions_code'
                     AND i.published_at >= %(start)s AND i.published_at < %(end)s
                     AND (%(category)s::text IS NULL OR i.raw->'categories' ? %(category)s)
                   GROUP BY i.external_id, i.title, i.url, i.published_at
                   ORDER BY i.published_at DESC, i.external_id   -- a tiebreak, so the same question gives the same answer
                   LIMIT %(limit)s""",
                {"start": start, "end": end, "category": category or None, "limit": limit},
            )
            rows = await cur.fetchall()
        return [{"id": r[0], "title": r[1], "url": r[2], "published": r[3].isoformat(), "repos": sorted(r[4])}
                for r in rows]

    async def top_repos(self, first: date, last: date, limit: int) -> list[tuple[str, int]]:
        """Which repos the papers of these days point at most: what the watch list is missing."""
        start, end = day_bounds(first, last)
        async with await self._connect() as conn:
            cur = await conn.execute(
                """SELECT e.to_id, count(DISTINCT e.from_id) AS papers
                   FROM edges e
                   JOIN items i ON e.from_source = i.source AND e.from_id = i.external_id
                   WHERE e.kind = 'mentions_code'
                     AND i.published_at >= %s AND i.published_at < %s
                   GROUP BY e.to_id ORDER BY papers DESC, e.to_id LIMIT %s""",
                (start, end, limit),
            )
            return [(r[0], r[1]) for r in await cur.fetchall()]

    async def save_papers(self, papers) -> int:
        """Save Paper objects (from arxiv.py). Returns how many were new."""
        new = 0
        async with await self._connect() as conn:
            for p in papers:
                new += await save_item(conn, "arxiv_paper", p.id, p.title, p.url, p.published, asdict(p))
        return new

    async def record_coverage(self, category: str, day: date, total: int, collected: int) -> None:
        async with await self._connect() as conn:
            await conn.execute(
                """INSERT INTO arxiv_coverage (category, day, total, collected) VALUES (%s, %s, %s, %s)
                   ON CONFLICT (category, day) DO UPDATE
                   SET total = EXCLUDED.total, collected = EXCLUDED.collected, collected_at = now()""",
                (category, day, total, collected),
            )
