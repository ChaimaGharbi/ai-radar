import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest
from psycopg.types.json import Jsonb

sys.path[:0] = [str(Path(__file__).resolve().parent.parent / "common"), str(Path(__file__).resolve().parent)]
import weekly                       # noqa: E402
from items import PaperStore, save_edge, save_item   # noqa: E402

URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(URL is None, reason="needs Postgres: docker compose up -d, then set DATABASE_URL")
NOW = datetime.now(timezone.utc)


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def filled(tmp_path, monkeypatch):
    store = PaperStore(URL)
    await store.setup()
    monkeypatch.setattr(weekly, "ROOT", tmp_path)
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute("TRUNCATE items, edges")
        await save_item(conn, "github_release", "a/one@v2.0.0", "v2.0.0", "https://github.com/a/one/releases/tag/v2.0.0",
                        NOW - timedelta(days=2), {"tag_name": "v2.0.0"})
        await save_item(conn, "github_release", "b/two@v1.0.0", "v1.0.0", "https://github.com/b/two/releases/tag/v1.0.0",
                        NOW - timedelta(days=400), {"tag_name": "v1.0.0"})
        await conn.execute("UPDATE items SET first_seen_at = now() - interval '300 days' WHERE external_id = 'b/two@v1.0.0'")
        await save_item(conn, "arxiv_paper", "2612.1", "A paper with code", "http://arxiv.org/abs/2612.1v1",
                        NOW - timedelta(days=1), {"categories": ["cs.LG"]})
        await save_edge(conn, "arxiv_paper", "2612.1", "github_repo", "a/one", "mentions_code", "arxiv_comment", "c")
    return tmp_path


@pytest.mark.anyio
async def test_digest_has_every_section(filled):
    path, text = await weekly.build(URL, 7, NOW)
    assert path.read_text() == text
    assert path.parent.name == "digests" and path.name.endswith(".md")
    assert "## Releases (1)" in text
    assert "[a/one](https://github.com/a/one/releases/tag/v2.0.0) | v2.0.0" in text
    assert "b/two" not in text
    assert "[A paper with code](http://arxiv.org/abs/2612.1v1)" in text
    assert "| [a/one](https://github.com/a/one) | 1 |" in text
    assert "| arxiv_paper | 1 | 1 |" in text
    assert "| links between them | 1 | 1 |" in text


@pytest.mark.anyio
async def test_old_release_seen_this_week_counts(filled):
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute("UPDATE items SET first_seen_at = now() WHERE external_id = 'b/two@v1.0.0'")
    _, text = await weekly.build(URL, 7, NOW)
    assert "## Releases (2)" in text and "b/two" in text


@pytest.mark.anyio
async def test_empty_week_still_writes_a_file(filled):
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute("TRUNCATE items, edges")
    path, text = await weekly.build(URL, 7, NOW)
    assert path.exists()
    assert "Nothing new from the watched repositories." in text
