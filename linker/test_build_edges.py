"""Needs Postgres (docker compose up -d, DATABASE_URL set); skips itself without it."""
import os
import sys
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

sys.path[:0] = [str(Path(__file__).resolve().parent.parent / "common"), str(Path(__file__).resolve().parent)]
import build_edges                      
from items import SCHEMA                # noqa: E402

URL = os.environ.get("DATABASE_URL")
needs_db = pytest.mark.skipif(URL is None, reason="needs Postgres: docker compose up -d, then set DATABASE_URL")


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def clean():
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute(SCHEMA)
        await conn.execute("TRUNCATE items, edges")
        for paper_id, comment in [
            ("2612.1", "17 pages. Code: https://github.com/Owner/Repo"),
            ("2612.2", "Accepted at SLT 2026"),                       # no code
            ("2612.3", None),                                          # no comment at all
            ("2612.4", "Code: https://github.com/Owner/Repo.git and https://github.com/Owner/Repo and https://github.com/other/thing"),
        ]:
            raw = {"id": paper_id, "comment": comment}
            await conn.execute(
                """INSERT INTO items (source, external_id, title, url, published_at, raw)
                   VALUES ('arxiv_paper', %s, 'T', 'u', now(), %s)""", (paper_id, Jsonb(raw)))


@pytest.mark.anyio
@needs_db
async def test_builds_edges_from_comments(clean):
    counts = await build_edges.build(URL)
    assert counts["papers_with_comment"] == 3          # the one with no comment is not even read
    assert counts["papers_with_code"] == 2
    assert counts["edges_found"] == 3                  # the same repo twice in one comment counts once
    assert counts["edges_new"] == 3
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        rows = await (await conn.execute(
            "SELECT from_id, to_id, kind, found_by FROM edges ORDER BY from_id, to_id")).fetchall()
    assert rows == [
        ("2612.1", "owner/repo", "mentions_code", "arxiv_comment"),
        ("2612.4", "other/thing", "mentions_code", "arxiv_comment"),
        ("2612.4", "owner/repo", "mentions_code", "arxiv_comment"),
    ]


@pytest.mark.anyio
@needs_db
async def test_running_again_adds_nothing(clean):
    await build_edges.build(URL)
    counts = await build_edges.build(URL)
    assert counts["edges_found"] == 3 and counts["edges_new"] == 0


@pytest.mark.anyio
@needs_db
async def test_days_limits_the_window(clean):
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute("UPDATE items SET published_at = now() - interval '30 days' WHERE external_id = '2612.1'")
    counts = await build_edges.build(URL, days=7)
    assert counts["papers_with_comment"] == 2 and counts["edges_new"] == 2
