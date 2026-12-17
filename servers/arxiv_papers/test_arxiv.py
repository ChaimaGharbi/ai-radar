"""
No network: a fake arXiv answers with a small Atom feed in arXiv's documented format.
The two tests at the end need Postgres and skip themselves without DATABASE_URL.
"""
import asyncio
import os
import time
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from mcp.client import Client

import arxiv
import arxiv_server as server

FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/"
      xmlns:arxiv="http://arxiv.org/schemas/atom">
  <title>arXiv Query</title>
  <opensearch:totalResults>137</opensearch:totalResults>
  <entry>
    <id>http://arxiv.org/abs/2612.01234v2</id>
    <updated>2026-12-10T18:00:00Z</updated>
    <published>2026-12-09T17:30:00Z</published>
    <title>Agents That
      Remember</title>
    <summary>  We study memory
      for agents.  </summary>
    <author><name>Ada Lovelace</name></author>
    <author><name>Alan Turing</name></author>
    <link href="http://arxiv.org/abs/2612.01234v2" rel="alternate" type="text/html"/>
    <link title="pdf" href="http://arxiv.org/pdf/2612.01234v2" rel="related" type="application/pdf"/>
    <arxiv:comment>17 pages, 7 figures. Code: https://github.com/ymeng3/assay</arxiv:comment>
    <arxiv:primary_category term="cs.CL" scheme="http://arxiv.org/schemas/atom"/>
    <category term="cs.CL" scheme="http://arxiv.org/schemas/atom"/>
    <category term="cs.AI" scheme="http://arxiv.org/schemas/atom"/>
  </entry>
  <entry>
    <id>http://arxiv.org/abs/2612.00999v1</id>
    <updated>2026-12-09T10:00:00Z</updated>
    <published>2026-12-09T10:00:00Z</published>
    <title>Seven Authors</title>
    <summary>Short.</summary>
    <author><name>A</name></author><author><name>B</name></author><author><name>C</name></author>
    <author><name>D</name></author><author><name>E</name></author><author><name>F</name></author>
    <author><name>G</name></author>
    <arxiv:primary_category term="cs.LG" scheme="http://arxiv.org/schemas/atom"/>
    <category term="cs.LG" scheme="http://arxiv.org/schemas/atom"/>
  </entry>
</feed>"""

ERROR_FEED = b"""<?xml version="1.0" encoding="UTF-8"?>
<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">
  <opensearch:totalResults>1</opensearch:totalResults>
  <entry><id>http://arxiv.org/api/errors#incorrect_id_format</id><title>Error</title>
  <summary>incorrect id format</summary></entry>
</feed>"""

NOW = datetime(2026, 12, 11, 9, 30, tzinfo=timezone.utc)


class MemorySource:
    """Same methods as ArxivSource, kept in a dict, no waiting."""
    def __init__(self):
        self.rows = {}
        self.requests = 0

    async def setup(self):
        pass

    async def cached(self, query):
        return self.rows.get(query)

    async def save(self, query, papers, total):
        self.rows[query] = (papers, total)

    async def polite_get(self, client, params):
        self.requests += 1
        return await client.get(arxiv.API, params=params)


@pytest.fixture
def anyio_backend():
    return "asyncio"


class MemoryPaperStore:
    """Same methods as PaperStore. `covered` decides whether the tool may answer from here."""
    def __init__(self, covered=False, rows=None):
        self.covered = covered
        self.rows = rows or []
        self.searched = None
        self.asked_to_cover = None
        self.saved = []
        self.coverage = []

    async def setup(self):
        pass

    async def covers(self, category, first, last):
        self.asked_to_cover = (first, last)
        return self.covered

    async def search(self, category, first, last, keywords, limit):
        self.searched = (first, last)
        return self.rows[:limit], len(self.rows)

    async def save_papers(self, papers):
        self.saved += papers
        return len(papers)

    async def record_coverage(self, category, day, total, collected):
        self.coverage.append((category, day, total, collected))

    async def papers_with_code(self, first, last, category, limit):
        self.asked_with_code = (first, last, category, limit)
        return [{"id": "2612.17171", "title": "ASSAY", "url": "http://arxiv.org/abs/2612.17171v1",
                 "published": "2026-12-10T17:37:56+00:00", "repos": ["ymeng3/assay"]}][:limit]


@pytest.fixture(autouse=True)
def fresh_source():
    server.source = MemorySource()
    server.store = MemoryPaperStore()
    return server.source


@pytest.fixture
def paper_store():
    return server.store


def fake_arxiv(status=200, body=FEED, seen=None):
    def handler(request):
        if seen is not None:
            seen.append(request)
        return httpx.Response(status, content=body)
    return httpx.MockTransport(handler)


async def call(arguments, transport):
    server.http_transport = transport
    async with Client(server.mcp) as client:
        return await client.call_tool("search_recent_papers", arguments)


# --- building the query ---

def test_query_has_category_and_whole_utc_days():
    q = arxiv.build_query("cs.CL", None, 3, NOW)
    assert q == "cat:cs.CL AND submittedDate:[202612080000 TO 202612112359]"


def test_query_is_the_same_all_day():
    morning = datetime(2026, 12, 11, 1, 0, tzinfo=timezone.utc)
    evening = datetime(2026, 12, 11, 22, 0, tzinfo=timezone.utc)
    assert arxiv.build_query("cs.AI", None, 1, morning) == arxiv.build_query("cs.AI", None, 1, evening)


def test_keywords_become_one_term_each():
    q = arxiv.build_query("cs.AI", "agent memory", 1, NOW)
    assert q.endswith("AND all:agent AND all:memory")


@pytest.mark.parametrize("keywords", ["x) OR cat:math", 'agent" OR "', "a:b"])
def test_keywords_cannot_change_the_query(keywords):
    with pytest.raises(ValueError):
        arxiv.build_query("cs.AI", keywords, 1, NOW)


@pytest.mark.parametrize("category", ["cs.AI", "cs.CL", "stat.ML", "quant-ph"])
def test_real_categories_pass(category):
    arxiv.build_query(category, None, 1, NOW)


# --- reading the feed ---

def test_parse_reads_every_field():
    papers, total = arxiv.parse_feed(FEED)
    assert total == 137
    p = papers[0]
    assert p.id == "2612.01234"                       # version removed
    assert p.title == "Agents That Remember"          # line breaks and spaces cleaned
    assert p.summary == "We study memory for agents."
    assert p.authors == ["Ada Lovelace", "Alan Turing"]
    assert p.pdf_url == "http://arxiv.org/pdf/2612.01234v2"
    assert p.primary_category == "cs.CL"
    assert p.categories == ["cs.CL", "cs.AI"]
    assert p.comment == "17 pages, 7 figures. Code: https://github.com/ymeng3/assay"
    assert papers[1].comment is None            # most papers have none


def test_parse_skips_arxivs_error_entry():
    papers, _ = arxiv.parse_feed(ERROR_FEED)
    assert papers == []


def test_parse_refuses_an_xml_bomb():
    bomb = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]><feed>&b;</feed>'
    with pytest.raises(Exception):
        arxiv.parse_feed(bomb)


# --- the MCP tool ---

@pytest.mark.anyio
async def test_tool_returns_papers(fresh_source):
    seen = []
    result = await call({"category": "cs.CL", "days": 3}, fake_arxiv(seen=seen))
    assert not result.is_error
    out = result.structured_content
    assert out["total_matching"] == 137
    assert out["source"] == "live"
    assert out["papers"][0]["title"] == "Agents That Remember"
    assert out["papers"][1]["authors"] == ["A", "B", "C", "D", "E", "and 2 more"]
    params = seen[0].url.params
    assert params["sortBy"] == "submittedDate" and params["max_results"] == "10"
    assert params["search_query"].startswith("cat:cs.CL AND submittedDate:[")


@pytest.mark.anyio
async def test_second_call_comes_from_cache(fresh_source):
    await call({"category": "cs.CL"}, fake_arxiv())
    result = await call({"category": "cs.CL"}, fake_arxiv(status=500))   # arXiv would fail now
    assert not result.is_error
    assert result.structured_content["source"] == "live (cached)"
    assert fresh_source.requests == 1


@pytest.mark.anyio
async def test_different_question_is_not_the_cache(fresh_source):
    await call({"category": "cs.CL"}, fake_arxiv())
    await call({"category": "cs.CL", "keywords": "agent"}, fake_arxiv())
    assert fresh_source.requests == 2


@pytest.fixture
def no_sleep(monkeypatch):
    waits = []
    async def fake_sleep(seconds):
        waits.append(seconds)
    monkeypatch.setattr(arxiv.asyncio, "sleep", fake_sleep)
    return waits


@pytest.mark.anyio
async def test_arxiv_failure_is_a_tool_error(fresh_source, no_sleep):
    result = await call({"category": "cs.CL"}, fake_arxiv(status=503))
    assert result.is_error
    text = result.content[0].text
    assert "arXiv answered 503 after 3 attempts" in text
    assert "Do not call this tool again" in text                       # the model must not retry it
    assert fresh_source.requests == 3
    assert fresh_source.rows == {}                                     # a failure is never cached


@pytest.mark.anyio
async def test_busy_then_ok_is_retried_by_the_tool(fresh_source, no_sleep):
    answers = iter([httpx.Response(429, headers={"retry-after": "7"}), httpx.Response(200, content=FEED)])
    result = await call({"category": "cs.CL"}, httpx.MockTransport(lambda r: next(answers)))
    assert not result.is_error
    assert fresh_source.requests == 2
    assert no_sleep == [7.0]                                           # waited as long as arXiv asked


@pytest.mark.anyio
async def test_other_errors_are_not_retried(fresh_source, no_sleep):
    result = await call({"category": "cs.CL"}, fake_arxiv(status=400))
    assert result.is_error
    assert fresh_source.requests == 1 and no_sleep == []


def test_retry_wait_without_header_grows_and_is_capped():
    plain = httpx.Response(429)
    assert [arxiv.retry_wait(plain, n) for n in (1, 2, 3, 4)] == [5.0, 10.0, 20.0, 30.0]
    assert arxiv.retry_wait(httpx.Response(429, headers={"retry-after": "600"}), 1) == 30.0


@pytest.mark.anyio
async def test_bad_input_is_refused_before_my_code(fresh_source):
    result = await call({"category": "cs.CL", "days": 30}, fake_arxiv())
    assert result.is_error
    result = await call({"category": "DROP TABLE"}, fake_arxiv())
    assert result.is_error
    assert fresh_source.requests == 0


@pytest.mark.anyio
async def test_long_summary_is_cut(fresh_source):
    long_feed = FEED.replace(b"We study memory", b"word " * 300)
    result = await call({"category": "cs.CL"}, fake_arxiv(body=long_feed))
    assert len(result.structured_content["papers"][0]["summary"]) <= 601


# --- answering from the radar's store (ADR-0007) ---

@pytest.mark.anyio
async def test_ended_days_come_from_the_store_and_today_is_asked_live(fresh_source):
    stored = arxiv.parse_feed(FEED)[0]
    server.store = MemoryPaperStore(covered=True, rows=[arxiv.asdict(p) for p in stored])
    seen = []
    result = await call({"category": "cs.CL", "days": 3}, fake_arxiv(seen=seen))
    assert not result.is_error
    out = result.structured_content
    assert out["source"] == "store + live (today)"
    assert out["papers"][0]["title"] == "Agents That Remember"
    assert fresh_source.requests == 1                       # one call, and only for today
    asked = seen[0].url.params["search_query"]
    today = datetime.now(timezone.utc).strftime("%Y%m%d")
    assert asked.endswith(f"submittedDate:[{today}0000 TO {today}2359]")


@pytest.mark.anyio
async def test_the_store_is_only_trusted_for_days_that_have_ended(fresh_source):
    store = MemoryPaperStore(covered=True)
    server.store = store
    await call({"category": "cs.CL", "days": 3}, fake_arxiv())
    yesterday = datetime.now(timezone.utc).date() - timedelta(days=1)
    assert store.asked_to_cover[1] == yesterday      # today is never asked of the store
    assert store.searched[1] == yesterday


@pytest.mark.anyio
async def test_a_paper_in_both_halves_is_returned_once(fresh_source):
    stored = arxiv.parse_feed(FEED)[0]                      # the same two papers in the store...
    server.store = MemoryPaperStore(covered=True, rows=[arxiv.asdict(p) for p in stored])
    result = await call({"category": "cs.CL"}, fake_arxiv())  # ...and from arXiv for today
    ids = [p["id"] for p in result.structured_content["papers"]]
    assert ids == sorted(set(ids), reverse=True) and len(ids) == 2


@pytest.mark.anyio
async def test_store_still_answers_when_arxiv_is_down_for_today(fresh_source, no_sleep):
    stored = arxiv.parse_feed(FEED)[0]
    server.store = MemoryPaperStore(covered=True, rows=[arxiv.asdict(p) for p in stored])
    result = await call({"category": "cs.CL"}, fake_arxiv(status=429))
    assert not result.is_error                              # the days we have are still worth answering with
    assert result.structured_content["source"] == "store + arXiv unavailable for today"
    assert len(result.structured_content["papers"]) == 2


@pytest.mark.anyio
async def test_uncovered_question_goes_live_and_is_saved(fresh_source, paper_store):
    result = await call({"category": "cs.RO"}, fake_arxiv())
    assert result.structured_content["source"] == "live"
    assert fresh_source.requests == 1
    assert [p.id for p in paper_store.saved] == ["2612.01234", "2612.00999"]   # the store grows


def test_window_is_whole_days_both_included():
    assert arxiv.window(3, NOW) == (datetime(2026, 12, 8).date(), datetime(2026, 12, 11).date())


# --- collecting one day completely, page by page ---

def feed_page(ids, total):
    entries = "".join(
        f"<entry><id>http://arxiv.org/abs/{i}v1</id><title>Paper {i}</title><summary>s</summary>"
        f"<published>2026-12-10T10:00:00Z</published><updated>2026-12-10T10:00:00Z</updated>"
        f"<author><name>A</name></author></entry>" for i in ids)
    return (f'<feed xmlns="http://www.w3.org/2005/Atom" xmlns:opensearch="http://a9.com/-/spec/opensearch/1.1/">'
            f"<opensearch:totalResults>{total}</opensearch:totalResults>{entries}</feed>").encode()


@pytest.mark.anyio
async def test_collect_day_pages_until_everything_is_saved(fresh_source, paper_store):
    pages = {"0": feed_page(["2612.1", "2612.2"], 3), "2": feed_page(["2612.3"], 3)}
    seen = []

    def handler(request):
        seen.append(request.url.params)
        return httpx.Response(200, content=pages[request.url.params["start"]])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        total, collected, new = await arxiv.collect_day(client, fresh_source, paper_store, "cs.CL",
                                                        datetime(2026, 12, 10).date(), page_size=2)
    assert (total, collected, new) == (3, 3, 3)
    assert [p["start"] for p in seen] == ["0", "2"]
    assert seen[0]["search_query"] == "cat:cs.CL AND submittedDate:[202612100000 TO 202612102359]"
    assert paper_store.coverage == [("cs.CL", datetime(2026, 12, 10).date(), 3, 3)]


@pytest.mark.anyio
async def test_collect_day_failure_records_no_coverage(fresh_source, paper_store, no_sleep):
    async with httpx.AsyncClient(transport=fake_arxiv(status=429)) as client:
        with pytest.raises(arxiv.ArxivError):
            await arxiv.collect_day(client, fresh_source, paper_store, "cs.CL", datetime(2026, 12, 10).date())
    assert paper_store.coverage == []


# --- Postgres: cache rows and the shared 3-second wait ---

URL = os.environ.get("DATABASE_URL")
needs_db = pytest.mark.skipif(URL is None, reason="needs Postgres: docker compose up -d, then set DATABASE_URL")


@pytest.mark.anyio
@needs_db
async def test_postgres_cache_round_trip():
    src = arxiv.ArxivSource(URL)
    await src.setup()
    papers, total = arxiv.parse_feed(FEED)
    await src.save("test-query", papers, total)
    assert await src.cached("test-query") == (papers, total)
    assert await src.cached("never-asked") is None


@pytest.mark.anyio
@needs_db
async def test_two_copies_share_the_wait():
    # two sources = two server copies; 0.5 s instead of 3 s to keep the test short
    a, b = arxiv.ArxivSource(URL, min_interval_s=0.5), arxiv.ArxivSource(URL, min_interval_s=0.5)
    await a.setup()
    started = []

    def handler(request):
        started.append(time.monotonic())
        return httpx.Response(200, content=FEED)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        await asyncio.gather(a.polite_get(client, {}), b.polite_get(client, {}))
    assert len(started) == 2
    assert abs(started[1] - started[0]) >= 0.45     # the second waited for the first, across copies


# --- Postgres: the store's coverage rule and keyword search ---

sys_path_common = str(__import__("pathlib").Path(__file__).resolve().parents[2] / "common")
if sys_path_common not in __import__("sys").path:
    __import__("sys").path.insert(0, sys_path_common)
import items  # noqa: E402

DAY = datetime(2026, 12, 10).date()


@pytest.fixture
async def real_store():
    store = items.PaperStore(URL)
    await store.setup()
    async with await __import__("psycopg").AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute("TRUNCATE items, arxiv_coverage")
    return store


@pytest.mark.anyio
@needs_db
async def test_coverage_needs_every_day_complete(real_store):
    await real_store.record_coverage("cs.CL", DAY, 10, 10)
    assert await real_store.covers("cs.CL", DAY, DAY)
    assert not await real_store.covers("cs.CL", DAY - __import__("datetime").timedelta(days=1), DAY)   # a day missing
    assert not await real_store.covers("cs.RO", DAY, DAY)                                             # not collected
    await real_store.record_coverage("cs.CL", DAY, 300, 200)                                          # incomplete now
    assert not await real_store.covers("cs.CL", DAY, DAY)


@pytest.mark.anyio
@needs_db
async def test_old_early_collection_is_not_coverage(real_store):
    from datetime import timedelta
    day = datetime.now(timezone.utc).date() - timedelta(days=3)
    await real_store.record_coverage("cs.CL", day, 10, 10)
    async with await __import__("psycopg").AsyncConnection.connect(URL, autocommit=True) as conn:
        # complete, but collected only one day after that day, and that was two days ago:
        # too early to trust (late papers), too old to count as fresh
        await conn.execute("UPDATE arxiv_coverage SET collected_at = now() - interval '2 days'")
    assert not await real_store.covers("cs.CL", day, day)
    async with await __import__("psycopg").AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute("UPDATE arxiv_coverage SET collected_at = now() - interval '1 hour'")
    assert await real_store.covers("cs.CL", day, day)                     # fresh: counts


@pytest.mark.anyio
@needs_db
async def test_store_search_finds_word_forms_and_cross_listed_papers(real_store):
    papers, _ = arxiv.parse_feed(FEED)
    await real_store.save_papers(papers)
    first, last = datetime(2026, 12, 9).date(), datetime(2026, 12, 9).date()
    found, total = await real_store.search("cs.AI", first, last, "agent", 10)    # "Agents That Remember", cross-listed
    assert total == 1 and found[0]["id"] == "2612.01234"
    assert (await real_store.search("cs.AI", first, last, "robots", 10))[1] == 0
    assert (await real_store.search("cs.LG", first, last, None, 10))[1] == 1     # no keywords: the whole day
    assert (await real_store.search("cs.CL", DAY, DAY, None, 10))[1] == 0        # another day


# --- papers that come with code (the first tool built on the edges) ---

@pytest.mark.anyio
async def test_papers_with_code_reads_the_store(fresh_source, paper_store):
    server.http_transport = fake_arxiv(status=500)          # arXiv must not be touched
    async with Client(server.mcp) as client:
        result = await client.call_tool("papers_with_code", {"days": 7, "category": "cs.LG"})
    assert not result.is_error
    out = result.structured_content
    assert out["found"] == 1
    assert out["papers"][0]["repos"] == ["ymeng3/assay"]
    assert paper_store.asked_with_code[2] == "cs.LG"
    assert fresh_source.requests == 0


@pytest.mark.anyio
async def test_papers_with_code_refuses_a_silly_window(fresh_source):
    async with Client(server.mcp) as client:
        result = await client.call_tool("papers_with_code", {"days": 400})
    assert result.is_error


@pytest.mark.anyio
@needs_db
async def test_papers_with_code_against_postgres(real_store):
    import psycopg
    from psycopg.types.json import Jsonb
    from items import save_edge
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        for paper_id, cats, when in [("2612.1", ["cs.LG", "cs.AI"], "1 days"),
                                     ("2612.2", ["cs.CL"], "2 days"),
                                     ("2612.3", ["cs.LG"], "60 days")]:
            await conn.execute(
                """INSERT INTO items (source, external_id, title, url, published_at, raw)
                   VALUES ('arxiv_paper', %s, %s, 'u', now() - make_interval(days => %s), %s)""",
                (paper_id, f"Paper {paper_id}", int(when.split()[0]), Jsonb({"categories": cats})))
        await save_edge(conn, "arxiv_paper", "2612.1", "github_repo", "b/two", "mentions_code", "arxiv_comment", "c")
        await save_edge(conn, "arxiv_paper", "2612.1", "github_repo", "a/one", "mentions_code", "arxiv_comment", "c")
        await save_edge(conn, "arxiv_paper", "2612.2", "github_repo", "a/one", "mentions_code", "arxiv_comment", "c")
        await save_edge(conn, "arxiv_paper", "2612.3", "github_repo", "old/repo", "mentions_code", "arxiv_comment", "c")

    today = datetime.now(timezone.utc).date()
    week = (today - timedelta(days=7), today)
    rows = await real_store.papers_with_code(*week, None, 10)
    assert [r["id"] for r in rows] == ["2612.1", "2612.2"]        # the 60-day-old one is outside
    assert rows[0]["repos"] == ["a/one", "b/two"]                 # both repos of one paper, in one row

    only_lg = await real_store.papers_with_code(*week, "cs.LG", 10)
    assert [r["id"] for r in only_lg] == ["2612.1"]               # cross-listed paper found by either category

    assert await real_store.top_repos(*week, 10) == [("a/one", 2), ("b/two", 1)]   # not the 60-day-old repo


@pytest.mark.anyio
async def test_every_tool_declares_its_four_hints(fresh_source):
    async with Client(server.mcp) as client:
        tools = (await client.list_tools()).tools
    assert {t.name for t in tools} == {"search_recent_papers", "papers_with_code"}
    for tool in tools:
        hints = tool.annotations
        assert hints.read_only_hint is True
        assert hints.destructive_hint is False
        assert hints.idempotent_hint is True
        assert hints.open_world_hint is not None
    by_name = {t.name: t.annotations.open_world_hint for t in tools}
    assert by_name["search_recent_papers"] is True
    assert by_name["papers_with_code"] is False
