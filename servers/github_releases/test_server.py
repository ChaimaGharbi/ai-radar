import httpx
import pytest

from mcp.client import Client

import server
from fake_store import MemoryStore


@pytest.fixture(autouse=True)
def fresh_store():
    server.store = MemoryStore()
    return server.store


# a fake github: each test says what github should answer for which path
def fake_github(routes: dict):
    def handler(request: httpx.Request) -> httpx.Response:
        status, body, headers = routes.get(request.url.path, (404, {"message": "Not Found"}, {}))
        return httpx.Response(status, json=body, headers=headers)
    return httpx.MockTransport(handler)


RELEASE = {
    "tag_name": "v2.3.0",
    "name": "v2.3.0",
    "published_at": "2026-10-02T10:00:00Z",
    "html_url": "https://github.com/modelcontextprotocol/python-sdk/releases/tag/v2.3.0",
    "prerelease": False,
    "draft": False,
}


async def call(arguments: dict, routes: dict):
    server.http_transport = fake_github(routes)
    async with Client(server.mcp) as client:
        return await client.call_tool("get_latest_release", arguments)


def text_of(result) -> str:
    return " ".join(c.text for c in result.content if hasattr(c, "text"))


# --- normalizing, no network at all ---

@pytest.mark.parametrize("given", [
    "modelcontextprotocol/python-sdk",
    "ModelContextProtocol/Python-SDK",
    "https://github.com/modelcontextprotocol/python-sdk",
    "https://github.com/modelcontextprotocol/python-sdk/",
    "https://github.com/modelcontextprotocol/python-sdk/releases",
    "http://www.github.com/modelcontextprotocol/python-sdk",
    "git@github.com:modelcontextprotocol/python-sdk.git",
    "  modelcontextprotocol/python-sdk  ",
])
def test_every_spelling_gives_one_canonical_name(given):
    assert server.normalize_repo(given) == "modelcontextprotocol/python-sdk"


@pytest.mark.parametrize("given", [
    "https://gitlab.com/modelcontextprotocol/python-sdk",
    "gitlab.com/modelcontextprotocol/python-sdk",
    "python-sdk",
    "",
])
def test_other_hosts_and_garbage_are_rejected(given):
    with pytest.raises(server.ToolError):
        server.normalize_repo(given)


# --- the tool end to end, through a real MCP client, with a fake github ---

@pytest.mark.anyio
async def test_happy_path_returns_canonical_name_and_release():
    result = await call({"repo": "https://github.com/ModelContextProtocol/python-sdk"},
                        {"/repos/modelcontextprotocol/python-sdk/releases/latest": (200, RELEASE, {})})
    assert not result.is_error
    assert result.structured_content["repo"] == "modelcontextprotocol/python-sdk"
    assert result.structured_content["tag"] == "v2.3.0"


@pytest.mark.anyio
async def test_repo_that_does_not_exist():
    result = await call({"repo": "nobody/nothing"}, {})
    assert result.is_error
    assert "No such repo" in text_of(result)


@pytest.mark.anyio
async def test_repo_that_exists_but_has_no_stable_release():
    result = await call({"repo": "some/repo"}, {"/repos/some/repo": (200, {"full_name": "some/repo"}, {})})
    assert result.is_error
    assert "no stable release" in text_of(result)


@pytest.mark.anyio
async def test_prereleases_are_found_when_asked():
    beta = dict(RELEASE, tag_name="v3.0.0b1", prerelease=True)
    result = await call({"repo": "modelcontextprotocol/python-sdk", "include_prereleases": True},
                        {"/repos/modelcontextprotocol/python-sdk/releases": (200, [beta, RELEASE], {})})
    assert not result.is_error
    assert result.structured_content["tag"] == "v3.0.0b1"
    assert result.structured_content["prerelease"] is True


@pytest.mark.anyio
async def test_rate_limit_is_not_reported_as_missing_repo():
    result = await call({"repo": "a/b"},
                        {"/repos/a/b/releases/latest": (403, {"message": "rate limit"}, {"x-ratelimit-remaining": "0"})})
    assert result.is_error
    assert "rate limit" in text_of(result)


@pytest.mark.anyio
async def test_renamed_repo_comes_back_under_its_new_name():
    moved = dict(RELEASE, html_url="https://github.com/new-owner/new-name/releases/tag/v1")
    result = await call({"repo": "old-owner/old-name"},
                        {"/repos/old-owner/old-name/releases/latest": (200, moved, {})})
    assert result.structured_content["repo"] == "new-owner/new-name"


@pytest.mark.anyio
async def test_other_host_never_reaches_github():
    result = await call({"repo": "https://gitlab.com/a/b"}, {})
    assert result.is_error


@pytest.mark.anyio
async def test_tool_contract_seen_by_the_model():
    async with Client(server.mcp) as client:
        tools = (await client.list_tools()).tools
    tool = tools[0]
    assert tool.name == "get_latest_release"
    assert "pattern" in tool.input_schema["properties"]["repo"]
    assert tool.output_schema is not None


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.mark.anyio
async def test_description_has_no_leftover_indentation():
    async with Client(server.mcp) as client:
        tool = (await client.list_tools()).tools[0]
    assert "    " not in tool.description
    assert not tool.description.endswith((" ", "\n"))


@pytest.mark.anyio
async def test_repo_with_no_releases_at_all_says_so():
    result = await call({"repo": "some/repo"}, {"/repos/some/repo": (200, {"full_name": "some/repo"}, {}),
                                               "/repos/some/repo/releases": (200, [], {})})
    assert result.is_error
    assert "no releases yet" in text_of(result)
    assert "prereleases" not in text_of(result)


@pytest.mark.anyio
async def test_repo_with_only_prereleases_says_so():
    beta = dict(RELEASE, tag_name="v0.1.0b1", prerelease=True)
    result = await call({"repo": "some/repo"}, {"/repos/some/repo": (200, {"full_name": "some/repo"}, {}),
                                               "/repos/some/repo/releases": (200, [beta], {})})
    assert result.is_error
    assert "only prereleases" in text_of(result)


# --- the shared store (ADR-0003): what is remembered between calls ---

LATEST = "/repos/a/b/releases/latest"


@pytest.fixture
def no_token(monkeypatch):
    # with GITHUB_TOKEN in the shell, the identity would not be "anonymous"
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)


@pytest.mark.anyio
async def test_first_call_saves_etag_and_body(fresh_store, no_token):
    result = await call({"repo": "a/b"}, {LATEST: (200, RELEASE, {"etag": 'W/"abc"'})})

    assert not result.is_error
    assert result.structured_content["tag"] == "v2.3.0"
    row = await fresh_store.get("anonymous", LATEST)
    assert row.etag == 'W/"abc"'
    assert row.body == RELEASE


@pytest.mark.anyio
async def test_304_answers_from_the_store(fresh_store, no_token):
    await fresh_store.save("anonymous", LATEST, 'W/"abc"', RELEASE)   # as if an earlier call happened
    seen = []

    def github_says_unchanged(request):
        seen.append(request)
        return httpx.Response(304, headers={"etag": '"abc"'})        # no body, like the real one

    server.http_transport = httpx.MockTransport(github_says_unchanged)
    async with Client(server.mcp) as client:
        result = await client.call_tool("get_latest_release", {"repo": "a/b"})

    assert not result.is_error
    assert result.structured_content["tag"] == "v2.3.0"                # the body came from the store
    assert len(seen) == 1
    assert seen[0].headers["if-none-match"] == 'W/"abc"'              # the stored ETag was sent
    assert (await fresh_store.get("anonymous", LATEST)).etag == '"abc"'  # and GitHub's current one kept


@pytest.mark.anyio
async def test_rows_are_per_identity(fresh_store, monkeypatch):
    # Exercise 1: an ETag only works for the identity that received it
    monkeypatch.setenv("GITHUB_TOKEN", "token_one")
    await call({"repo": "a/b"}, {LATEST: (200, RELEASE, {"etag": '"one"'})})
    monkeypatch.setenv("GITHUB_TOKEN", "token_two")
    await call({"repo": "a/b"}, {LATEST: (200, RELEASE, {"etag": '"two"'})})

    assert len(fresh_store.rows) == 2
    assert all("token_" not in identity for identity, _ in fresh_store.rows)   # the token itself is never stored


@pytest.mark.anyio
async def test_github_error_does_not_touch_the_store(fresh_store, no_token):
    await fresh_store.save("anonymous", LATEST, '"abc"', RELEASE)
    result = await call({"repo": "a/b"}, {LATEST: (403, {"message": "rate limit"}, {"x-ratelimit-remaining": "0"})})

    assert result.is_error
    assert (await fresh_store.get("anonymous", LATEST)).etag == '"abc"'


@pytest.mark.anyio
async def test_prereleases_are_cached_under_their_own_path(fresh_store, no_token):
    rc = {**RELEASE, "tag_name": "v2.4.0rc1", "prerelease": True}
    result = await call({"repo": "a/b", "include_prereleases": True},
                        {"/repos/a/b/releases": (200, [rc], {"etag": '"list"'})})

    assert result.structured_content["tag"] == "v2.4.0rc1"
    assert (await fresh_store.get("anonymous", "/repos/a/b/releases?per_page=5")).etag == '"list"'
    assert await fresh_store.get("anonymous", LATEST) is None     # the stable path is a different row


@pytest.mark.anyio
async def test_the_tool_declares_its_four_hints():
    async with Client(server.mcp) as client:
        tool = (await client.list_tools()).tools[0]
    assert (tool.annotations.read_only_hint, tool.annotations.destructive_hint,
            tool.annotations.idempotent_hint, tool.annotations.open_world_hint) == (True, False, True, True)
