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
from test_arxiv import feed_page   # noqa: E402  same fake feeds as the arXiv server tests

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
    monkeypatch.delenv("RADAR_GITHUB_TOKEN", raising=False)
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        # emptied, not dropped: the tables come from the migrations, nothing recreates them at runtime
        await conn.execute("TRUNCATE items, collector_runs, github_cache, arxiv_cache, arxiv_coverage")
    # 3 repos instead of the real list: two exist, one doesn't
    (tmp_path / "collector").mkdir()
    (tmp_path / "collector/github_repos.txt").write_text("a/one\nb/two  # a comment\n\nnobody/nothing\n")
    monkeypatch.setattr(collect, "ROOT", tmp_path)
    monkeypatch.setattr(collect, "ARXIV_CATEGORIES", ["cs.CL"])
    monkeypatch.setattr(collect, "ARXIV_DAYS", 1)     # 2 days: today and yesterday, same 2 papers each time
    monkeypatch.setattr(collect, "github_transport", httpx.MockTransport(fake_github))
    monkeypatch.setattr(collect, "arxiv_transport",
                        httpx.MockTransport(lambda r: httpx.Response(200, content=feed_page(["2612.1", "2612.2"], 2))))
    monkeypatch.setattr(collect.ArxivSource, "__init__",
                        lambda self, url, min_interval_s=0.0: setattr(self, "url", url) or setattr(self, "min_interval_s", 0.0))


@pytest.mark.anyio
async def test_first_run_downloads_and_saves_everything(clean_db):
    stats = await collect.main()
    assert stats.github_repos == 3
    assert stats.github_200 == 2 and stats.github_304 == 0
    assert stats.github_failed == ["nobody/nothing: 404"]       # reported, not fatal
    assert stats.arxiv_days == 2 and stats.arxiv_days_complete == 2
    assert stats.items_seen == 2 + 4 and stats.items_new == 2 + 2   # 2 releases + the same 2 papers on 2 days


@pytest.mark.anyio
async def test_second_run_gets_304s_and_finds_nothing_new(clean_db):
    await collect.main()
    stats = await collect.main()
    assert stats.github_304 == 2 and stats.github_200 == 0
    assert stats.github_bytes_downloaded == 0
    assert stats.github_bytes_not_downloaded > 1000
    assert stats.items_new == 0 and stats.items_seen == 6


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


@pytest.mark.anyio
async def test_days_back_widens_the_arxiv_window(clean_db):
    stats = await collect.main(days_back=4)
    assert stats.arxiv_days == 5          # today and the 4 days before, one category


@pytest.mark.anyio
async def test_resume_skips_days_already_collected(clean_db, monkeypatch):
    calls = []
    monkeypatch.setattr(collect, "arxiv_transport", httpx.MockTransport(
        lambda r: (calls.append(r), httpx.Response(200, content=feed_page(["2612.1", "2612.2"], 2)))[1]))
    await collect.main(days_back=1)
    asked_first_time = len(calls)
    assert asked_first_time > 0

    monkeypatch.setattr(collect, "RESUME", True)
    stats = await collect.main(days_back=1)
    assert stats.arxiv_days_skipped == 2
    assert stats.arxiv_days_complete == 2
    assert len(calls) == asked_first_time


@pytest.mark.anyio
async def test_a_dropped_database_connection_is_retried(clean_db, monkeypatch):
    monkeypatch.setattr(collect, "DB_WAIT_S", 0)
    real = collect.collect_day
    failures = {"left": 1}

    async def flaky(*args, **kwargs):
        if failures["left"]:
            failures["left"] -= 1
            raise psycopg.OperationalError("server closed the connection unexpectedly")
        return await real(*args, **kwargs)

    monkeypatch.setattr(collect, "collect_day", flaky)
    stats = await collect.main(days_back=1)
    assert failures["left"] == 0
    assert stats.arxiv_days_complete == 2


@pytest.mark.anyio
async def test_the_run_gives_up_after_three_database_failures(clean_db, monkeypatch):
    monkeypatch.setattr(collect, "DB_WAIT_S", 0)

    async def always_fails(*args, **kwargs):
        raise psycopg.OperationalError("server closed the connection unexpectedly")

    monkeypatch.setattr(collect, "collect_day", always_fails)
    with pytest.raises(psycopg.OperationalError):
        await collect.main(days_back=1)
