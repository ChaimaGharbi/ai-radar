import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated

import httpx
from pydantic import BaseModel, Field

from mcp.server import CacheHint, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from arxiv import (CATEGORY_PATTERN, KEYWORDS_PATTERN, MAX_ATTEMPTS, ArxivError, ArxivSource, Paper,
                   recent_papers, window)

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "common"))
from items import PaperStore   # noqa: E402  the radar's store, shared with the collector

mcp = MCPServer(
    "c-radar-arxiv",
    version="0.3.0",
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
    total_matching: int    # how many match in all, which can be far more than returned
    source: str            # where the answer came from: the radar's store, arXiv live, or both
    papers: list[PaperOut]


def shorten(authors: list[str]) -> list[str]:
    return authors if len(authors) <= 5 else authors[:5] + [f"and {len(authors) - 5} more"]


@mcp.tool(
    description="List recent papers submitted to arXiv in one category, newest first, with title, "
    "authors, abstract and link. Optionally narrow them down with keywords. "
    "Common categories: cs.AI (artificial intelligence), cs.CL (language), cs.LG (machine learning), "
    "cs.CV (vision), cs.SE (software engineering), stat.ML.",
    annotations=ToolAnnotations(title="Recent arXiv papers", read_only_hint=True, destructive_hint=False,
                                idempotent_hint=True, open_world_hint=True),
)
async def search_recent_papers(
    category: Annotated[str, Field(pattern=CATEGORY_PATTERN, description="arXiv category, e.g. 'cs.CL'")],
    keywords: Annotated[str | None, Field(pattern=KEYWORDS_PATTERN, description="words that must all appear, e.g. 'agent memory'")] = None,
    days: Annotated[int, Field(ge=1, le=14, description="how many days back, 1 to 14")] = 3,
    max_results: Annotated[int, Field(ge=1, le=50, description="at most this many papers, 1 to 50")] = 10,
) -> Papers:
    src, papers_store = await get_source_and_store()
    now = datetime.now(timezone.utc)
    query = f"{category}, last {days} day(s)" + (f", keywords '{keywords}'" if keywords else "")
    async with httpx.AsyncClient(headers={"User-Agent": "c-radar"}, timeout=TIMEOUT_S,
                                 transport=http_transport) as client:
        papers, total, source = await gather(client, src, papers_store, category, keywords,
                                             days, max_results, now)
    return Papers(query=query, total_matching=total, source=source,
                  papers=[to_out(p) for p in papers])


async def gather(client, src, store, category: str, keywords: str | None, days: int,
                 max_results: int, now: datetime) -> tuple[list[Paper], int, str]:
    """
    Days that have ended come from the radar's store; today is always asked live, because
    papers keep arriving all day and the nightly run saw only the first three minutes of it
    (ADR-0007, amended 2026-12-16).
    """
    first, last = window(days, now)
    today = now.date()
    ended_last = min(last, today - timedelta(days=1))
    parts: list[tuple[list[Paper], int]] = []
    sources: list[str] = []

    covered = first <= ended_last and await store.covers(category, first, ended_last)
    if covered:
        rows, total = await store.search(category, first, ended_last, keywords, max_results)
        parts.append(([Paper(**row) for row in rows], total))
        sources.append("store")

    # live: today alone when the store covered the rest, otherwise the whole window
    if not covered or last >= today:
        live_days = 0 if covered else days          # 0 days back = today only
        try:
            papers, total, from_cache = await live_papers(client, src, category, keywords,
                                                          live_days, max_results, now)
        except ToolError:
            if not parts:
                raise                               # nothing in the store either: the caller must know
            sources.append("arXiv unavailable for today")   # answer with the days we do have
        else:
            await store.save_papers(papers)         # the store grows with the questions asked
            parts.append((papers, total))
            sources.append("live (today)" if covered else ("live (cached)" if from_cache else "live"))

    seen: dict[str, Paper] = {}
    for papers, _ in parts:
        for paper in papers:
            seen.setdefault(paper.id, paper)        # a paper in both halves is kept once
    merged = sorted(seen.values(), key=lambda p: p.published, reverse=True)[:max_results]
    return merged, sum(total for _, total in parts), " + ".join(sources)


async def live_papers(client, src, category, keywords, days, max_results, now):
    try:
        return await recent_papers(client, src, category, keywords, days, max_results, now)
    except ArxivError as err:
        raise ToolError(f"{err} after {MAX_ATTEMPTS} attempts, so papers are unavailable right now. "
                        "Do not call this tool again in this conversation: tell the user arXiv is unavailable.")
    except httpx.TimeoutException:
        raise ToolError(f"arXiv did not answer within {TIMEOUT_S:.0f} seconds, so papers are unavailable right now. "
                        "Do not call this tool again in this conversation: tell the user arXiv is unavailable.")


class PaperCode(BaseModel):
    id: str
    title: str
    url: str
    published: str
    repos: list[str]      # what the authors named as their code, lowercase 'owner/name'


class PapersWithCode(BaseModel):
    query: str
    found: int
    papers: list[PaperCode]


@mcp.tool(
    description="List recent arXiv papers whose authors named the code that goes with them, with the "
    "GitHub repositories they point at. Use this when asked which papers come with code, or which "
    "repositories recent research uses. Only papers the radar has collected can be found, and links are "
    "built once a night, so papers from today may not have their links yet.",
    annotations=ToolAnnotations(title="Papers that come with code", read_only_hint=True, destructive_hint=False,
                                idempotent_hint=True, open_world_hint=False),
)
async def papers_with_code(
    days: Annotated[int, Field(ge=1, le=365, description="how many days back, 1 to 365")] = 7,
    category: Annotated[str | None, Field(pattern=CATEGORY_PATTERN, description="only this arXiv category, e.g. 'cs.CL'")] = None,
    max_results: Annotated[int, Field(ge=1, le=50, description="at most this many papers, 1 to 50")] = 10,
) -> PapersWithCode:
    _, store = await get_source_and_store()
    first, last = window(days, datetime.now(timezone.utc))
    rows = await store.papers_with_code(first, last, category, max_results)
    query = f"last {days} day(s)" + (f", {category}" if category else "")
    return PapersWithCode(query=query, found=len(rows), papers=[PaperCode(**row) for row in rows])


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
