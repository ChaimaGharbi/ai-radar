"""
The nightly collector: goes through every source once, saves what's new as items, and
measures what the caches saved. Never goes through MCP: it calls the same functions the
servers use (conditional.py, store.py, arxiv.py).

    python collector/collect.py            # from the repo root, with DATABASE_URL set
    python collector/collect.py --days 14  # once, to fill the store with the last 14 days

Prints a summary and saves it in collector_runs, so runs can be compared.
"""
import asyncio
import json
import os
import sys
import time
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import psycopg
from psycopg.types.json import Jsonb

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "servers/github_releases"), str(ROOT / "servers/arxiv_papers"), str(ROOT / "common")]

from arxiv import ArxivError, ArxivSource, collect_day, window   # noqa: E402
from conditional import GithubError, fetch_with_etag       # noqa: E402
from items import PaperStore, save_item                     # noqa: E402
from store import Store, identity_of                        # noqa: E402

github_transport = None   # tests swap these for fakes
arxiv_transport = None

ARXIV_CATEGORIES = ["cs.AI", "cs.CL", "cs.LG", "cs.CV", "cs.SE"]
VERBOSE = False   # --verbose prints every number of the run as JSON
DB_ATTEMPTS = 3
DB_WAIT_S = 5.0
RESUME = False
ARXIV_DAYS = 3   # today and the 3 days before: late papers for earlier days get picked up

SCHEMA = """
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
    arxiv_days: int = 0              # category x day pairs collected
    arxiv_days_skipped: int = 0      # already complete, left alone (--resume)
    arxiv_days_complete: int = 0     # ... of which every paper was saved
    arxiv_papers: int = 0
    arxiv_failed: list[str] = field(default_factory=list)
    items_seen: int = 0
    items_new: int = 0


def github_client() -> httpx.AsyncClient:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "c-radar"}
    if os.environ.get("RADAR_GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['RADAR_GITHUB_TOKEN']}"
    return httpx.AsyncClient(base_url="https://api.github.com", headers=headers,
                             timeout=10.0, follow_redirects=True, transport=github_transport)


async def with_db_retry(make_coro, what: str):
    """The database can go away under a long run (a restart, a dropped connection). Wait and try again."""
    for attempt in range(1, DB_ATTEMPTS + 1):
        try:
            return await make_coro()
        except psycopg.OperationalError as err:
            if attempt == DB_ATTEMPTS:
                raise
            print(f"  {what}: database connection lost, retrying in {DB_WAIT_S:.0f}s ({err.__class__.__name__})",
                  flush=True)
            await asyncio.sleep(DB_WAIT_S)


def read_repos() -> list[str]:
    lines = (ROOT / "collector/github_repos.txt").read_text().splitlines()
    return [line.split("#")[0].strip().lower() for line in lines if line.split("#")[0].strip()]


async def collect_github(conn, store: Store, stats: Stats) -> None:
    identity = identity_of(os.environ.get("RADAR_GITHUB_TOKEN"))
    async with github_client() as client:
        for repo in read_repos():
            stats.github_repos += 1
            print(f"  GitHub {repo}", end="", flush=True)
            path = f"/repos/{repo}/releases/latest"
            row = await store.get(identity, path)
            try:
                result = await fetch_with_etag(client, path, row.etag if row else None)
            except GithubError as err:
                print(f": failed ({err.status})", flush=True)
                stats.github_failed.append(f"{repo}: {err.status}")
                continue
            print(": changed (200)" if result.changed else ": unchanged (304)", flush=True)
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


async def collect_arxiv(papers: PaperStore, source: ArxivSource, stats: Stats, days_back: int) -> None:
    first, today = window(days_back, datetime.now(timezone.utc))
    days = [first + timedelta(days=n) for n in range((today - first).days + 1)]
    async with httpx.AsyncClient(headers={"User-Agent": "c-radar"}, timeout=60.0, transport=arxiv_transport) as client:
        for category in ARXIV_CATEGORIES:
            for day in days:
                stats.arxiv_days += 1
                try:
                    total, collected, new = await with_db_retry(
                        lambda: collect_day(client, source, papers, category, day, skip_if_covered=RESUME),
                        f"arXiv {category} {day}")
                except (ArxivError, httpx.TimeoutException) as err:
                    stats.arxiv_failed.append(f"{category} {day}: {err or type(err).__name__}")
                    continue
                if (total, collected, new) == (0, 0, 0) and RESUME:
                    stats.arxiv_days_skipped += 1
                    stats.arxiv_days_complete += 1
                    continue
                print(f"  arXiv {category} {day}: {collected}/{total} papers, {new} new", flush=True)
                stats.arxiv_days_complete += collected >= total
                stats.arxiv_papers += collected
                stats.items_seen += collected
                stats.items_new += new


async def main(days_back: int | None = None) -> Stats:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set: run docker compose up -d")
    started = time.monotonic()
    store, source, papers, stats = Store(url), ArxivSource(url), PaperStore(url), Stats()
    await store.setup()
    await source.setup()
    await papers.setup()
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await conn.execute(SCHEMA)
        await collect_github(conn, store, stats)
        await collect_arxiv(papers, source, stats, days_back or ARXIV_DAYS)
        seconds = time.monotonic() - started
        await conn.execute("INSERT INTO collector_runs VALUES (now(), %s, %s)", (seconds, Jsonb(asdict(stats))))
    if VERBOSE:
        print(json.dumps(asdict(stats), indent=2))
    print(f"{seconds:.1f} s · GitHub: {stats.github_304}/{stats.github_repos} unchanged (304), "
          f"{stats.github_bytes_not_downloaded:,} bytes not downloaded · arXiv: "
          f"{stats.arxiv_days_complete}/{stats.arxiv_days} category-days complete"
          f"{f' ({stats.arxiv_days_skipped} already had)' if stats.arxiv_days_skipped else ''}, "
          f"{stats.arxiv_papers} papers · "
          f"items: {stats.items_new} new of {stats.items_seen}")
    return stats


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser(description="Collect every source once.")
    parser.add_argument("--days", type=int, default=ARXIV_DAYS,
                        help=f"arXiv: today and this many days before (default {ARXIV_DAYS})")
    parser.add_argument("--verbose", action="store_true", help="also print every number of the run as JSON")
    parser.add_argument("--resume", action="store_true",
                        help="skip days already collected completely: for re-running a long backfill")
    args = parser.parse_args()
    VERBOSE = args.verbose
    RESUME = args.resume
    asyncio.run(main(args.days))
