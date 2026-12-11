"""
The nightly collector: goes through every source once, saves what's new as items, and
measures what the caches saved. Never goes through MCP: it calls the same functions the
servers use (conditional.py, store.py, arxiv.py).

    python collector/collect.py            # from the repo root, with DATABASE_URL set

Prints a summary and saves it in collector_runs, so runs can be compared.
"""
import asyncio
import json
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

import httpx
import psycopg
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "servers/github_releases"), str(ROOT / "servers/arxiv_papers")]

from arxiv import ArxivError, ArxivSource, recent_papers   # noqa: E402
from conditional import GithubError, fetch_with_etag       # noqa: E402
from store import Store, identity_of                        # noqa: E402

github_transport = None   # tests swap these for fakes
arxiv_transport = None

ARXIV_CATEGORIES = ["cs.AI", "cs.CL", "cs.LG", "cs.CV", "cs.SE"]
ARXIV_DAYS = 2
ARXIV_MAX = 50

SCHEMA = """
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
CREATE TABLE IF NOT EXISTS collector_runs (
    started_at  timestamptz PRIMARY KEY,
    seconds     real        NOT NULL,
    summary     jsonb       NOT NULL
);
"""


@dataclass
class Stats:
    github_repos: int = 0
    github_200: int = 0
    github_304: int = 0
    github_failed: list[str] = field(default_factory=list)
    github_bytes_downloaded: int = 0
    github_bytes_not_downloaded: int = 0   # size of the stored body a 304 let us reuse
    arxiv_queries: int = 0
    arxiv_from_cache: int = 0
    arxiv_failed: list[str] = field(default_factory=list)
    items_seen: int = 0
    items_new: int = 0


async def save_item(conn, source, external_id, title, url, published_at, raw) -> bool:
    """Insert, or only move last_seen_at if it's already there. Returns True if it was new."""
    cur = await conn.execute(
        """INSERT INTO items (source, external_id, title, url, published_at, raw)
           VALUES (%s, %s, %s, %s, %s, %s)
           ON CONFLICT (source, external_id) DO UPDATE SET last_seen_at = now()
           RETURNING (xmax = 0)""",   # xmax = 0 only for a row this statement inserted
        (source, external_id, title, url, published_at, Jsonb(raw)),
    )
    (inserted,) = await cur.fetchone()
    return inserted


def github_client() -> httpx.AsyncClient:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "c-radar"}
    if os.environ.get("GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    return httpx.AsyncClient(base_url="https://api.github.com", headers=headers,
                             timeout=10.0, follow_redirects=True, transport=github_transport)


def read_repos() -> list[str]:
    lines = (ROOT / "collector/github_repos.txt").read_text().splitlines()
    return [line.split("#")[0].strip().lower() for line in lines if line.split("#")[0].strip()]


async def collect_github(conn, store: Store, stats: Stats) -> None:
    identity = identity_of(os.environ.get("GITHUB_TOKEN"))
    async with github_client() as client:
        for repo in read_repos():
            stats.github_repos += 1
            path = f"/repos/{repo}/releases/latest"
            row = await store.get(identity, path)
            try:
                result = await fetch_with_etag(client, path, row.etag if row else None)
            except GithubError as err:
                stats.github_failed.append(f"{repo}: {err.status}")
                continue
            if result.changed:
                stats.github_200 += 1
                stats.github_bytes_downloaded += len(json.dumps(result.body))
                await store.save(identity, path, result.etag, result.body)
                release = result.body
            else:
                stats.github_304 += 1
                stats.github_bytes_not_downloaded += len(json.dumps(row.body))
                await store.touch(identity, path, result.etag)
                release = row.body
            stats.items_seen += 1
            stats.items_new += await save_item(
                conn, "github_release", f"{repo}@{release['tag_name']}",
                release.get("name") or release["tag_name"], release["html_url"],
                release.get("published_at"), release,
            )


async def collect_arxiv(conn, source: ArxivSource, stats: Stats) -> None:
    async with httpx.AsyncClient(headers={"User-Agent": "c-radar"}, timeout=20.0, transport=arxiv_transport) as client:
        for category in ARXIV_CATEGORIES:
            stats.arxiv_queries += 1
            try:
                papers, _, from_cache = await recent_papers(client, source, category, None, ARXIV_DAYS, ARXIV_MAX)
            except (ArxivError, httpx.TimeoutException) as err:
                stats.arxiv_failed.append(f"{category}: {err}")
                continue
            stats.arxiv_from_cache += from_cache
            for p in papers:
                stats.items_seen += 1
                stats.items_new += await save_item(conn, "arxiv_paper", p.id, p.title, p.url, p.published, asdict(p))


async def main() -> Stats:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set: run docker compose up -d")
    started = time.monotonic()
    store, source, stats = Store(url), ArxivSource(url), Stats()
    await store.setup()
    await source.setup()
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await conn.execute(SCHEMA)
        await collect_github(conn, store, stats)
        await collect_arxiv(conn, source, stats)
        seconds = time.monotonic() - started
        await conn.execute("INSERT INTO collector_runs VALUES (now(), %s, %s)", (seconds, Jsonb(asdict(stats))))
    print(json.dumps(asdict(stats), indent=2))
    print(f"{seconds:.1f} s · GitHub: {stats.github_304}/{stats.github_repos} unchanged (304), "
          f"{stats.github_bytes_not_downloaded:,} bytes not downloaded · arXiv: "
          f"{stats.arxiv_from_cache}/{stats.arxiv_queries} from cache · items: {stats.items_new} new of {stats.items_seen}")
    return stats


if __name__ == "__main__":
    asyncio.run(main())
