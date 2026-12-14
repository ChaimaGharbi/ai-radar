"""
Finds links between things the radar has already collected, and saves them as edges (ADR-0009).

First rule: a paper's own comment often names the code that goes with it
("Code: https://github.com/owner/name"). The authors wrote it, so the link is exact:
no model, no guessing, no embeddings.

    python linker/build_edges.py            # scan every paper that has a comment
    python linker/build_edges.py --days 7   # only papers published in the last 7 days

Safe to run again: an edge that is already there is left alone.
"""
import asyncio
import os
import sys
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "common"), str(ROOT / "linker")]

from items import SCHEMA, save_edge  
from links import github_repos    


async def build(url: str, days: int | None = None) -> dict:
    counts = {"papers_with_comment": 0, "papers_with_code": 0, "edges_found": 0, "edges_new": 0}
    where = "source = 'arxiv_paper' AND raw->>'comment' IS NOT NULL"
    params: list = []
    if days is not None:
        where += " AND published_at > now() - make_interval(days => %s)"
        params.append(days)

    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await conn.execute(SCHEMA)
        cur = await conn.execute(f"SELECT external_id, raw->>'comment' FROM items WHERE {where}", params)
        for paper_id, comment in await cur.fetchall():
            counts["papers_with_comment"] += 1
            repos = github_repos(comment)
            if not repos:
                continue
            counts["papers_with_code"] += 1
            for repo in repos:
                counts["edges_found"] += 1
                counts["edges_new"] += await save_edge(
                    conn, "arxiv_paper", paper_id, "github_repo", repo,
                    "mentions_code", "arxiv_comment", comment[:500],
                )
    return counts


async def main() -> dict:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set")
    days = None
    if "--days" in sys.argv:
        days = int(sys.argv[sys.argv.index("--days") + 1])
    counts = await build(url, days)
    print(f"{counts['papers_with_comment']} papers with a comment · "
          f"{counts['papers_with_code']} name code · "
          f"{counts['edges_found']} links ({counts['edges_new']} new)")
    return counts


if __name__ == "__main__":
    asyncio.run(main())
