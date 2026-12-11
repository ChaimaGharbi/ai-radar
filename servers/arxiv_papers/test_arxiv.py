"""
No network: a fake arXiv answers with a small Atom feed in arXiv's documented format.
The two tests at the end need Postgres and skip themselves without DATABASE_URL.
"""
import asyncio
import os
import time
from datetime import datetime, timezone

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


@pytest.fixture(autouse=True)
def fresh_source():
    server.source = MemorySource()
    return server.source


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
    assert out["from_cache"] is False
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
    assert result.structured_content["from_cache"] is True
    assert fresh_source.requests == 1


@pytest.mark.anyio
async def test_different_question_is_not_the_cache(fresh_source):
    await call({"category": "cs.CL"}, fake_arxiv())
    await call({"category": "cs.CL", "keywords": "agent"}, fake_arxiv())
    assert fresh_source.requests == 2


@pytest.mark.anyio
async def test_arxiv_failure_is_a_tool_error(fresh_source):
    result = await call({"category": "cs.CL"}, fake_arxiv(status=503))
    assert result.is_error
    assert "arXiv answered 503" in result.content[0].text
    assert fresh_source.rows == {}                                     # a failure is never cached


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
