"""
Reads recent papers from the arXiv API. Knows nothing about MCP: the MCP tool and the
nightly collector both call it (same rule as conditional.py for GitHub).

arXiv is not GitHub (ADR-0004):
- no ETags: results only change when new papers come in, so answers are cached for a few hours
- one request every 3 seconds, one at a time, for all my machines together: the wait is
  shared through Postgres, so two server copies can't break it
"""
import asyncio
import re
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta, timezone

import httpx
import psycopg
from defusedxml import ElementTree  # arXiv XML is outside input: refuse XML bombs
from psycopg.types.json import Jsonb

API = "https://export.arxiv.org/api/query"
NS = {
    "atom": "http://www.w3.org/2005/Atom",
    "arxiv": "http://arxiv.org/schemas/atom",
    "opensearch": "http://a9.com/-/spec/opensearch/1.1/",
}
CATEGORY_PATTERN = r"^[a-z-]+(\.[A-Za-z-]+)?$"            # cs.AI, cs.CL, stat.ML, quant-ph
KEYWORDS_PATTERN = r"^[A-Za-z0-9 \-]{0,100}$"           # nothing that changes the query's meaning
MIN_INTERVAL_S = 3.0
RETRY_STATUSES = (429, 503)   # arXiv busy: worth waiting for
MAX_ATTEMPTS = 3
MAX_WAIT_S = 30.0
FRESH_FOR = timedelta(hours=6)

SCHEMA = """
CREATE TABLE IF NOT EXISTS arxiv_cache (
    query      text        PRIMARY KEY,           -- the exact search sent to arXiv
    papers     jsonb       NOT NULL,              -- the parsed answer
    total      integer     NOT NULL,              -- how many papers match in all
    fetched_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS rate_limits (
    host            text        PRIMARY KEY,      -- one row per API with a shared limit
    last_request_at timestamptz NOT NULL DEFAULT 'epoch'
);
INSERT INTO rate_limits (host) VALUES ('export.arxiv.org') ON CONFLICT DO NOTHING;
"""


@dataclass
class Paper:
    id: str                 # 2612.01234 (no version)
    title: str
    authors: list[str]
    summary: str
    published: str          # first version
    updated: str            # latest version
    url: str                # abstract page
    pdf_url: str | None
    primary_category: str
    categories: list[str]
    comment: str | None = None   # the authors' own note: often "Code: https://github.com/..."


class ArxivError(Exception):
    def __init__(self, response: httpx.Response):
        self.response = response
        self.status = response.status_code

    def __str__(self):
        return f"arXiv answered {self.status}"


def build_query(category: str, keywords: str | None, days: int, now: datetime) -> str:
    if not re.match(CATEGORY_PATTERN, category):
        raise ValueError(f"not an arXiv category: {category!r}")
    if keywords and not re.match(KEYWORDS_PATTERN, keywords):
        raise ValueError(f"keywords may only contain letters, digits, spaces and '-': {keywords!r}")
    # whole days in UTC, so the same question asked twice in a day is the same query (and cache row)
    first, last = window(days, now)
    parts = [f"cat:{category}", f"submittedDate:[{first:%Y%m%d}0000 TO {last:%Y%m%d}2359]"]
    parts += [f"all:{word}" for word in (keywords or "").split()]
    return " AND ".join(parts)


def window(days: int, now: datetime) -> tuple[date, date]:
    """"The last N days" as whole UTC days: from N days ago to today, both included."""
    today = now.astimezone(timezone.utc).date()
    return today - timedelta(days=days), today


def _text(entry, path: str) -> str:
    node = entry.find(path, NS)
    return " ".join(node.text.split()) if node is not None and node.text else ""


def parse_feed(xml: bytes) -> tuple[list[Paper], int]:
    root = ElementTree.fromstring(xml)
    total = int(root.findtext("opensearch:totalResults", "0", NS))
    papers = []
    for entry in root.findall("atom:entry", NS):
        abs_url = _text(entry, "atom:id")
        if "/abs/" not in abs_url:
            continue  # arXiv returns a lone error entry for a bad query
        pdf = entry.find("atom:link[@title='pdf']", NS)
        primary = entry.find("arxiv:primary_category", NS)
        papers.append(Paper(
            id=re.sub(r"v\d+$", "", abs_url.rsplit("/abs/", 1)[1]),
            title=_text(entry, "atom:title"),
            authors=[_text(a, "atom:name") for a in entry.findall("atom:author", NS)],
            summary=_text(entry, "atom:summary"),
            published=_text(entry, "atom:published"),
            updated=_text(entry, "atom:updated"),
            url=abs_url,
            pdf_url=pdf.get("href") if pdf is not None else None,
            primary_category=primary.get("term") if primary is not None else "",
            categories=[c.get("term") for c in entry.findall("atom:category", NS)],
            comment=_text(entry, "arxiv:comment") or None,
        ))
    return papers, total


class ArxivSource:
    """The cache and the shared wait, both in Postgres. Tests use a fake with the same methods."""

    def __init__(self, url: str, min_interval_s: float = MIN_INTERVAL_S):
        self.url = url
        self.min_interval_s = min_interval_s

    async def _connect(self) -> psycopg.AsyncConnection:
        return await psycopg.AsyncConnection.connect(self.url, autocommit=True)

    async def setup(self) -> None:
        async with await self._connect() as conn:
            await conn.execute(SCHEMA)

    async def cached(self, query: str) -> tuple[list[Paper], int] | None:
        async with await self._connect() as conn:
            cur = await conn.execute(
                "SELECT papers, total FROM arxiv_cache WHERE query = %s AND fetched_at > now() - %s",
                (query, FRESH_FOR),
            )
            row = await cur.fetchone()
        if row is None:
            return None
        return [Paper(**p) for p in row[0]], row[1]

    async def save(self, query: str, papers: list[Paper], total: int) -> None:
        async with await self._connect() as conn:
            await conn.execute(
                """INSERT INTO arxiv_cache (query, papers, total) VALUES (%s, %s, %s)
                   ON CONFLICT (query) DO UPDATE
                   SET papers = EXCLUDED.papers, total = EXCLUDED.total, fetched_at = now()""",
                (query, Jsonb([asdict(p) for p in papers]), total),
            )

    async def polite_get(self, client: httpx.AsyncClient, params: dict) -> httpx.Response:
        """
        Locks arXiv's row for the whole request: another copy asking at the same time waits
        for the lock (= one connection at a time), then waits until 3 s have passed since the last request.
        """
        async with await psycopg.AsyncConnection.connect(self.url) as conn:   # one transaction
            cur = await conn.execute(
                "SELECT extract(epoch FROM now() - last_request_at) FROM rate_limits "
                "WHERE host = 'export.arxiv.org' FOR UPDATE"
            )
            (elapsed,) = await cur.fetchone()
            if float(elapsed) < self.min_interval_s:
                await asyncio.sleep(self.min_interval_s - float(elapsed))
            try:
                return await client.get(API, params=params)
            finally:
                await conn.execute(
                    "UPDATE rate_limits SET last_request_at = clock_timestamp() WHERE host = 'export.arxiv.org'"
                )
                await conn.commit()


def retry_wait(response: httpx.Response, attempt: int) -> float:
    """Retry-After in seconds if arXiv sends one, otherwise 5 s, 10 s... capped at 30 s."""
    try:
        wait = float(response.headers["retry-after"])
    except (KeyError, ValueError):
        wait = 5.0 * 2 ** (attempt - 1)
    return min(wait, MAX_WAIT_S)


async def recent_papers(client: httpx.AsyncClient, source, category: str, keywords: str | None,
                        days: int, max_results: int, now: datetime | None = None) -> tuple[list[Paper], int, bool]:
    """Returns (papers, total matching, came_from_cache)."""
    query = build_query(category, keywords, days, now or datetime.now(timezone.utc))
    key = f"{query}|{max_results}"
    hit = await source.cached(key)
    if hit is not None:
        return hit[0], hit[1], True
    papers, total = await get_page(client, source, query, 0, max_results)
    await source.save(key, papers, total)
    return papers, total, False


async def get_page(client: httpx.AsyncClient, source, query: str, start: int, size: int) -> tuple[list[Paper], int]:
    """One page of results, newest first. The tool waits and retries itself on 429/503:
    a model asked to "try again in a minute" retries at once."""
    params = {"search_query": query, "start": start, "max_results": size,
              "sortBy": "submittedDate", "sortOrder": "descending"}
    for attempt in range(1, MAX_ATTEMPTS + 1):
        response = await source.polite_get(client, params)
        if response.status_code not in RETRY_STATUSES or attempt == MAX_ATTEMPTS:
            break
        await asyncio.sleep(retry_wait(response, attempt))
    if response.status_code != 200:
        raise ArxivError(response)
    return parse_feed(response.content)


async def collect_day(client: httpx.AsyncClient, source, store, category: str, day: date,
                      page_size: int = 200, skip_if_covered: bool = False) -> tuple[int, int, int]:
    """Every paper of one category submitted on one UTC day, page by page (ADR-0007).
    Returns (total arXiv says exist, collected, new). Coverage is recorded only if all were collected."""
    if skip_if_covered and await store.covers(category, day, day):
        return 0, 0, 0
    query = f"cat:{category} AND submittedDate:[{day:%Y%m%d}0000 TO {day:%Y%m%d}2359]"
    collected, new, total, start = 0, 0, 0, 0
    while True:
        papers, total = await get_page(client, source, query, start, page_size)
        new += await store.save_papers(papers)
        collected += len(papers)
        start += page_size
        if not papers or start >= total:
            break
    await store.record_coverage(category, day, total, collected)
    return total, collected, new
