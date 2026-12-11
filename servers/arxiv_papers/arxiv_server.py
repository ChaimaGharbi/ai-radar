import os
from typing import Annotated

import httpx
from pydantic import BaseModel, Field

from mcp.server import CacheHint, MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from arxiv import CATEGORY_PATTERN, KEYWORDS_PATTERN, ArxivError, ArxivSource, recent_papers

mcp = MCPServer(
    "c-radar-arxiv",
    version="0.1.0",
    cache_hints={"tools/list": CacheHint(ttl_ms=60 * 60 * 1000, scope="public")},
)

http_transport = None   # tests swap this for a fake arXiv
source = None           # tests swap this for a fake source (cache + wait)


async def get_source():
    global source
    if source is None:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise ToolError("DATABASE_URL is not set: run docker compose up -d")
        source = ArxivSource(url)
        await source.setup()
    return source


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
    from_cache: bool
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
    src = await get_source()
    async with httpx.AsyncClient(headers={"User-Agent": "c-radar"}, timeout=20.0,
                                 transport=http_transport) as client:
        try:
            papers, total, from_cache = await recent_papers(client, src, category, keywords, days, max_results)
        except ArxivError as err:
            raise ToolError(f"{err}. arXiv may be busy: try again in a minute.")
        except httpx.TimeoutException:
            raise ToolError("arXiv took more than 20 seconds to answer. Try again later.")
    query = f"{category}, last {days} day(s)" + (f", keywords '{keywords}'" if keywords else "")
    return Papers(
        query=query,
        total_matching=total,
        from_cache=from_cache,
        papers=[PaperOut(id=p.id, title=p.title, authors=shorten(p.authors),
                         summary=p.summary[:600] + ("…" if len(p.summary) > 600 else ""),
                         published=p.published, url=p.url, primary_category=p.primary_category)
                for p in papers],
    )


if __name__ == "__main__":
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport == "http":
        mcp.run("streamable-http", host=os.environ.get("MCP_HOST", "127.0.0.1"),
                port=int(os.environ.get("MCP_PORT", "8100")), stateless_http=True)
    elif transport == "stdio":
        mcp.run()
    else:
        raise SystemExit(f"MCP_TRANSPORT must be 'stdio' or 'http', got '{transport}'")
