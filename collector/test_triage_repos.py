import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import psycopg
import pytest
from psycopg.types.json import Jsonb

sys.path[:0] = [str(Path(__file__).resolve().parent.parent / "common"), str(Path(__file__).resolve().parent)]
import triage_repos                       # noqa: E402
from items import SCHEMA, save_edge       # noqa: E402

URL = os.environ.get("DATABASE_URL")
needs_db = pytest.mark.skipif(URL is None, reason="needs Postgres")
NOW = datetime.now(timezone.utc)


@pytest.fixture
def anyio_backend():
    return "asyncio"


def test_two_papers_by_the_same_group_count_as_one():
    same = [["Ada Lovelace", "Alan Turing"], ["Alan Turing", "Grace Hopper"]]
    assert triage_repos.independent_count(same) == 1


def test_two_papers_by_different_groups_count_as_two():
    different = [["Ada Lovelace"], ["Grace Hopper", "Ken Thompson"]]
    assert triage_repos.independent_count(different) == 2


def test_author_names_are_compared_loosely():
    assert triage_repos.independent_count([["Émile Borel"], ["emile  borel"]]) == 1


@pytest.mark.parametrize("row, expected", [
    ({"missing": False, "archived": False, "is_fork": False, "has_release": True,
      "independent_papers": 2, "pushed_at": NOW - timedelta(days=5)}, True),
    ({"missing": False, "archived": False, "is_fork": False, "has_release": False,
      "independent_papers": 3, "pushed_at": NOW}, False),
    ({"missing": False, "archived": False, "is_fork": False, "has_release": True,
      "independent_papers": 1, "pushed_at": NOW}, False),
    ({"missing": False, "archived": False, "is_fork": False, "has_release": True,
      "independent_papers": 2, "pushed_at": NOW - timedelta(days=200)}, False),
    ({"missing": False, "archived": True, "is_fork": False, "has_release": True,
      "independent_papers": 5, "pushed_at": NOW}, False),
    ({"missing": True, "archived": None, "is_fork": None, "has_release": None,
      "independent_papers": 9, "pushed_at": None}, False),
])
def test_the_rule(row, expected):
    assert triage_repos.passes(row, NOW) is expected


def fake_github(request):
    repo = request.url.path.removeprefix("/repos/").removesuffix("/releases")
    if repo == "gone/repo":
        return httpx.Response(404, json={"message": "Not Found"})
    if request.url.path.endswith("/releases"):
        return httpx.Response(200, json=[{"tag_name": "v1"}] if repo == "ships/often" else [])
    return httpx.Response(200, headers={"x-ratelimit-remaining": "4999"}, json={
        "stargazers_count": 42, "pushed_at": NOW.isoformat(), "archived": False, "fork": False})


@pytest.fixture
async def seeded(monkeypatch, tmp_path):
    (tmp_path / "collector").mkdir()
    (tmp_path / "collector/github_repos.txt").write_text("already/watched\n")
    monkeypatch.setattr(triage_repos, "ROOT", tmp_path)
    monkeypatch.setattr(triage_repos, "http_transport", httpx.MockTransport(fake_github))
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute(SCHEMA)
        await conn.execute(triage_repos.SCHEMA)
        await conn.execute("TRUNCATE items, edges, repo_candidates")
        for paper, authors in [("p1", ["Ada"]), ("p2", ["Grace"]), ("p3", ["Ada"])]:
            await conn.execute(
                """INSERT INTO items (source, external_id, title, url, published_at, raw)
                   VALUES ('arxiv_paper', %s, 't', 'u', now(), %s)""",
                (paper, Jsonb({"authors": authors})))
        for paper, repo in [("p1", "ships/often"), ("p2", "ships/often"),
                            ("p1", "quiet/repo"), ("p3", "quiet/repo"),
                            ("p1", "gone/repo"), ("p2", "gone/repo"),
                            ("p1", "already/watched"), ("p2", "already/watched")]:
            await save_edge(conn, "arxiv_paper", paper, "github_repo", repo, "mentions_code", "arxiv_comment", "c")


@pytest.mark.anyio
@needs_db
async def test_only_independently_named_repos_are_asked_about(seeded):
    counts = await triage_repos.check(URL, limit=50)
    assert counts["checked"] == 2 and counts["missing"] == 1
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        rows = dict(await (await conn.execute(
            "SELECT repo, checked_at IS NOT NULL FROM repo_candidates")).fetchall())
    assert rows == {"ships/often": True, "gone/repo": True, "quiet/repo": False}


@pytest.mark.anyio
@needs_db
async def test_promote_returns_only_repos_that_ship(seeded):
    await triage_repos.check(URL, limit=50)
    winners = await triage_repos.promote(URL)
    assert [w["repo"] for w in winners] == ["ships/often"]


@pytest.mark.anyio
@needs_db
async def test_checking_again_skips_what_was_already_asked(seeded):
    await triage_repos.check(URL, limit=50)
    counts = await triage_repos.check(URL, limit=50)
    assert counts["checked"] == 0
