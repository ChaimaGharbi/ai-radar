import os
import re
from typing import Annotated

import httpx
from pydantic import BaseModel, Field

from mcp.server import CacheHint, MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from conditional import GithubError, fetch_with_etag
from store import Store, identity_of


mcp = MCPServer(
    "c-radar-github-releases",
    version="0.3.0",
    # the tool list only changes when i deploy, so clients may keep it for an hour instead of asking every time
    cache_hints={"tools/list": CacheHint(ttl_ms=60 * 60 * 1000, scope="public")},
)

GITHUB_API = "https://api.github.com"

# owner/name, or a github.com link (https, http, www, ssh, .git, and anything after the name)
# no other host passes: "gitlab.com/a/b" fails because owners can't contain a dot
REPO_PATTERN = r"^\s*(?:(?:https?://)?(?:www\.)?github\.com/|git@github\.com:)?([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?(?:/.*)?\s*$"

# tests swap this for a fake github, the real server leaves it as None
http_transport = None

store = None   # the tests swap this for MemoryStore, like http_transport above

async def get_store():
    global store
    if store is None:
        url = os.environ.get("DATABASE_URL")
        if not url:
            raise ToolError("DATABASE_URL is not set: run docker compose up -d")
        store = Store(url)
        await store.setup()
    return store

class Release(BaseModel):
    repo: str  # canonical owner/name, lowercase, so i can see the normalizing worked
    tag: str
    name: str | None
    published_at: str | None
    url: str
    prerelease: bool


def normalize_repo(repo: str) -> str:
    match = re.match(REPO_PATTERN, repo)
    if match is None:
        raise ToolError(f"'{repo}' is not a GitHub repo. Send 'owner/name' or a github.com link.")
    owner, name = match.group(1), match.group(2)
    return f"{owner}/{name}".lower()


def make_client() -> httpx.AsyncClient:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "c-radar"}
    # optional for now: without a token github allows 60 requests an hour
    token = os.environ.get("GITHUB_TOKEN")
    if token:
        headers["Authorization"] = f"Bearer {token}"
    # follow_redirects because github answers a renamed repo with a 301
    return httpx.AsyncClient(base_url=GITHUB_API, headers=headers, timeout=10.0,
                             follow_redirects=True, transport=http_transport)


def explain_failure(response: httpx.Response, canonical: str) -> str:
    status = response.status_code
    if status in (403, 429):
        # 403 is also used for "you're not allowed", the header tells them apart
        if status == 429 or response.headers.get("x-ratelimit-remaining") == "0":
            return f"GitHub rate limit reached while reading {canonical}. Try later or set GITHUB_TOKEN."
        return f"GitHub refused access to {canonical} (403)."
    if status == 451:
        return f"{canonical} is blocked by GitHub for legal reasons (451)."
    return f"GitHub answered {status} for {canonical}."


async def why_not_found(client: httpx.AsyncClient, canonical: str, include_prereleases: bool) -> str:
    # a 404 on releases means two different things, only a second call can tell which
    repo_response = await client.get(f"/repos/{canonical}")
    if repo_response.status_code == 404:
        return f"No such repo on GitHub: {canonical}."
    if repo_response.status_code != 200:
        return explain_failure(repo_response, canonical)
    if include_prereleases:
        return f"{canonical} exists but has no releases yet."
    # /releases/latest skips prereleases, so look at the full list before saying which case it is
    list_response = await client.get(f"/repos/{canonical}/releases", params={"per_page": 1})
    if list_response.status_code == 200 and list_response.json():
        return f"{canonical} has no stable release, only prereleases: try include_prereleases=true."
    if list_response.status_code == 200:
        return f"{canonical} exists but has no releases yet. A git tag alone is not a GitHub release."
    return f"{canonical} exists but has no stable release. It may have prereleases: try include_prereleases=true."


def to_release(data: dict, fallback: str) -> Release:
    # the html link carries the repo's current name, so a renamed repo comes back under its new name
    html_url = data.get("html_url", "")
    try:
        canonical = normalize_repo(html_url)
    except ToolError:
        canonical = fallback
    return Release(
        repo=canonical,
        tag=data["tag_name"],
        name=data.get("name") or None,
        published_at=data.get("published_at"),
        url=html_url,
        prerelease=data.get("prerelease", False),
    )


async def fetch_cached(client: httpx.AsyncClient, path: str, canonical: str, include_prereleases: bool) -> dict | list:
    """Ask GitHub "changed since my copy?" and answer from the shared store when it says no (ADR-0003)."""
    identity = identity_of(os.environ.get("GITHUB_TOKEN"))
    cache = await get_store()
    row = await cache.get(identity, path)
    try:
        result = await fetch_with_etag(client, path, row.etag if row else None)
    except GithubError as err:
        if err.status == 404:
            raise ToolError(await why_not_found(client, canonical, include_prereleases))
        raise ToolError(explain_failure(err.response, canonical))
    if result.changed:
        await cache.save(identity, path, result.etag, result.body)
        return result.body
    await cache.touch(identity, path, result.etag)
    return row.body


# the description is passed here rather than as a docstring:
# a docstring keeps its indentation, and the model would read those spaces too
@mcp.tool(
    description="Get the most recent release of a GitHub repository: tag, date and link. "
    "By default only stable releases count. Set include_prereleases to also see betas and release candidates.",
    annotations=ToolAnnotations(title="Latest GitHub release", read_only_hint=True, destructive_hint=False,
                                idempotent_hint=True, open_world_hint=True),
)
async def get_latest_release(
    repo: Annotated[str, Field(pattern=REPO_PATTERN, description="'owner/name' or a github.com link, e.g. 'modelcontextprotocol/python-sdk'")],
    include_prereleases: Annotated[bool, Field(description="also count betas and release candidates")] = False,
) -> Release:
    canonical = normalize_repo(repo)

    if include_prereleases:
        # /releases/latest skips prereleases, so read the list and take the newest one
        path = f"/repos/{canonical}/releases?per_page=5"
    else:
        path = f"/repos/{canonical}/releases/latest"

    async with make_client() as client:
        data = await fetch_cached(client, path, canonical, include_prereleases)
        if include_prereleases:
            # drafts only show up with a token, skip them anyway
            published = [r for r in data if not r.get("draft")]
            if not published:
                raise ToolError(await why_not_found(client, canonical, include_prereleases))
            data = published[0]

    return to_release(data, canonical)


if __name__ == "__main__":
    # stdio by default: the Inspector or Claude starts the server itself, same machine only
    # http to reach it over the network: MCP_TRANSPORT=http MCP_PORT=8001 python server.py
    transport = os.environ.get("MCP_TRANSPORT", "stdio")
    if transport == "http":
        mcp.run(
            "streamable-http",
            host=os.environ.get("MCP_HOST", "127.0.0.1"),  # 127.0.0.1 = this machine only, 0.0.0.0 = reachable from outside
            port=int(os.environ.get("MCP_PORT", "8000")),
            # no sessions even for old clients that still send initialize, so any copy can answer any request
            stateless_http=True,
        )
    elif transport == "stdio":
        mcp.run()
    else:
        raise SystemExit(f"MCP_TRANSPORT must be 'stdio' or 'http', got '{transport}'")