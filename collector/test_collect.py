"""
Two collector runs against a fake GitHub and a fake arXiv, on a real Postgres
(skips itself without DATABASE_URL). The second run must find nothing new and
get a 304 for every repo.
"""
import os
import sys
from pathlib import Path

import httpx
import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).parent))
sys.path.insert(0, str(Path(__file__).parent.parent / "servers/arxiv_papers"))
import collect                     # noqa: E402
from test_arxiv import FEED        # noqa: E402  same fake feed as the arXiv server tests

URL = os.environ.get("DATABASE_URL")
pytestmark = pytest.mark.skipif(URL is None, reason="needs Postgres: docker compose up -d, then set DATABASE_URL")


@pytest.fixture
def anyio_backend():
    return "asyncio"


def fake_github(request):
    repo = request.url.path.removeprefix("/repos/").removesuffix("/releases/latest")
    if repo == "nobody/nothing":
        return httpx.Response(404, json={"message": "Not Found"})
    etag = f'"{repo}-v1"'
    if request.headers.get("if-none-match") == etag:
        return httpx.Response(304, headers={"etag": etag})
    return httpx.Response(200, headers={"etag": etag}, json={
        "tag_name": "v1.0.0", "name": "v1.0.0", "published_at": "2026-12-10T10:00:00Z",
        "html_url": f"https://github.com/{repo}/releases/tag/v1.0.0", "body": "x" * 500,
    })


@pytest.fixture
async def clean_db(monkeypatch, tmp_path):
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        for table in ("items", "collector_runs", "github_cache", "arxiv_cache"):
            await conn.execute(f"DROP TABLE IF EXISTS {table}")
    # 3 repos instead of the real list: two exist, one doesn't
    (tmp_path / "collector").mkdir()
    (tmp_path / "collector/github_repos.txt").write_text("a/one\nb/two  # a comment\n\nnobody/nothing\n")
    monkeypatch.setattr(collect, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "ARXIV_CATEGORIES", ["cs.CL"])
    monkeypatch.setattr(collect, "github_transport", httpx.MockTransport(fake_github))
    monkeypatch.setattr(collect, "arxiv_transport", httpx.MockTransport(lambda r: httpx.Response(200, content=FEED)))
    monkeypatch.setattr(collect.ArxivSource, "__init__",
                        lambda self, url, min_interval_s=0.0: setattr(self, "url", url) or setattr(self, "min_interval_s", 0.0))


@pytest.mark.anyio
async def test_first_run_downloads_and_saves_everything(clean_db):
    stats = await collect.main()
    assert stats.github_repos == 3
    assert stats.github_200 == 2 and stats.github_304 == 0
    assert stats.github_failed == ["nobody/nothing: 404"]       # reported, not fatal
    assert stats.items_new == 4 and stats.items_seen == 4       # 2 releases + 2 papers


@pytest.mark.anyio
async def test_second_run_gets_304s_and_finds_nothing_new(clean_db):
    await collect.main()
    stats = await collect.main()
    assert stats.github_304 == 2 and stats.github_200 == 0
    assert stats.github_bytes_downloaded == 0
    assert stats.github_bytes_not_downloaded > 1000
    assert stats.arxiv_from_cache == 1
    assert stats.items_new == 0 and stats.items_seen == 4


@pytest.mark.anyio
async def test_first_seen_never_moves(clean_db):
    await collect.main()
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        first = await (await conn.execute("SELECT first_seen_at FROM items WHERE external_id = 'a/one@v1.0.0'")).fetchone()
        await collect.main()
        again = await (await conn.execute("SELECT first_seen_at, last_seen_at FROM items WHERE external_id = 'a/one@v1.0.0'")).fetchone()
        runs = await (await conn.execute("SELECT count(*) FROM collector_runs")).fetchone()
    assert again[0] == first[0]
    assert again[1] > again[0]
    assert runs[0] == 2
