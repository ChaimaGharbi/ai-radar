import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Annotated

import httpx
from pydantic import BaseModel, Field

from mcp.server import CacheHint, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from arxiv import (CATEGORY_PATTERN, KEYWORDS_PATTERN, MAX_ATTEMPTS, ArxivError, ArxivSource, Paper,
                   recent_papers, window)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "common"))
from items import PaperStore   # noqa: E402  the radar's store, shared with the collector

mcp = MCPServer(
    "c-radar-arxiv",
    version="0.2.0",
    cache_hints={"tools/list": CacheHint(ttl_ms=60 * 60 * 1000, scope="public")},
)

http_transport = None   # tests swap this for a fake arXiv
source = None           # tests swap these for fakes: arXiv's cache + shared wait,
store = None            # and the radar's store of collected papers
TIMEOUT_S = 60.0        # arXiv finishes slow searches anyway: giving up early wastes the request


async def get_source_and_store():
    global source, store
    if source is None or store is None:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise ToolError("DATABASE_URL is not set: run docker compose up -d")
        source, store = ArxivSource(url), PaperStore(url)
        await source.setup()
        await store.setup()
    return source, store


class PaperOut(BaseModel):
    id: str
    title: str
    authors: list[str]     # the first 5, then "and N more"
    summary: str           # cut to 600 characters: the model reads every word of it
    published: str
    url: str
    primary_category: str


class Papers(BaseModel):
    query: str
    total_matching: int    # can be far more than returned
    source: str            # "store": collected by the radar · "live": asked arXiv now · "live (cached)": asked arXiv in the last 6 hours
    papers: list[PaperOut]


def shorten(authors: list[str]) -> list[str]:
    return authors if len(authors) <= 5 else authors[:5] + [f"and {len(authors) - 5} more"]


@mcp.tool(
    description="List recent papers submitted to arXiv in one category, newest first, with title, "
    "authors, abstract and link. Optionally narrow them down with keywords. "
    "Common categories: cs.AI (artificial intelligence), cs.CL (language), cs.LG (machine learning), "
    "cs.CV (vision), cs.SE (software engineering), stat.ML."
)
async def search_recent_papers(
    category: Annotated[str, Field(pattern=CATEGORY_PATTERN, description="arXiv category, e.g. 'cs.CL'")],
    keywords: Annotated[str | None, Field(pattern=KEYWORDS_PATTERN, description="words that must all appear, e.g. 'agent memory'")] = None,
    days: Annotated[int, Field(ge=1, le=14, description="how many days back, 1 to 14")] = 3,
    max_results: Annotated[int, Field(ge=1, le=50, description="at most this many papers, 1 to 50")] = 10,
) -> Papers:
    src, papers_store = await get_source_and_store()
    first, last = window(days, datetime.now(timezone.utc))
    query = f"{category}, last {days} day(s)" + (f", keywords '{keywords}'" if keywords else "")

    if await papers_store.covers(category, first, last):
        rows, total = await papers_store.search(category, first, last, keywords, max_results)
        return Papers(query=query, total_matching=total, source="store",
                      papers=[to_out(Paper(**row)) for row in rows])

    async with httpx.AsyncClient(headers={"User-Agent": "c-radar"}, timeout=TIMEOUT_S,
                                 transport=http_transport) as client:
        try:
            papers, total, from_cache = await recent_papers(client, src, category, keywords, days, max_results)
        except ArxivError as err:
            raise ToolError(f"{err} after {MAX_ATTEMPTS} attempts, so papers are unavailable right now. "
                            "Do not call this tool again in this conversation: tell the user arXiv is unavailable.")
        except httpx.TimeoutException:
            raise ToolError(f"arXiv did not answer within {TIMEOUT_S:.0f} seconds, so papers are unavailable right now. "
                            "Do not call this tool again in this conversation: tell the user arXiv is unavailable.")
    await papers_store.save_papers(papers)   # the store grows with the questions actually asked
    return Papers(query=query, total_matching=total, source="live (cached)" if from_cache else "live",
                  papers=[to_out(p) for p in papers])


def to_out(p: Paper) -> PaperOut:
    return PaperOut(id=p.id, title=p.title, authors=shorten(p.authors),
                    summary=p.summary[:600] + ("…" if len(p.summary) > 600 else ""),
                    published=p.published, url=p.url, primary_category=p.primary_category)

if __name__ == "__main__":
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport == "http":
        mcp.run("streamable-http", host=os.environ.get("MCP_HOST", "127.0.0.1"),
                port=int(os.environ.get("MCP_PORT", "8100")), stateless_http=True)
    elif transport == "stdio":
        mcp.run()
    else:
        raise SystemExit(f"MCP_TRANSPORT must be 'stdio' or 'http', got '{transport}'")
