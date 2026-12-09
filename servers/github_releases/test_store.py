"""
Tests against a real Postgres (docker compose up -d), skipped if DATABASE_URL is not set.
Each test starts from an empty table.
"""
import os

import psycopg
import pytest

from store import Cached, Store, identity_of

URL = os.environ.get("DATABASE_URL")
needs_db = pytest.mark.skipif(URL is None, reason="needs Postgres: docker compose up -d, then set DATABASE_URL")
PATH = "/repos/a/b/releases/latest"


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
async def store():
    s = Store(URL)
    await s.setup()
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute("TRUNCATE github_cache")
    return s


def test_identity_never_contains_the_token():
    token = "github_pat_secret123"
    identity = identity_of(token)
    assert token not in identity
    assert identity.startswith("sha256:")
    assert identity == identity_of(token)              # same token, same identity
    assert identity != identity_of("another_token")


def test_no_token_is_anonymous():
    assert identity_of(None) == "anonymous"
    assert identity_of("") == "anonymous"


@pytest.mark.anyio
@needs_db
async def test_empty_store_returns_none(store):
    assert await store.get("anonymous", PATH) is None


@pytest.mark.anyio
@needs_db
async def test_save_then_get(store):
    await store.save("anonymous", PATH, 'W/"abc"', {"tag_name": "v1.0.0"})
    assert await store.get("anonymous", PATH) == Cached('W/"abc"', {"tag_name": "v1.0.0"})


@pytest.mark.anyio
@needs_db
async def test_save_replaces_etag_and_body(store):
    await store.save("anonymous", PATH, '"old"', {"tag_name": "v1.0.0"})
    await store.save("anonymous", PATH, '"new"', {"tag_name": "v1.1.0"})
    assert await store.get("anonymous", PATH) == Cached('"new"', {"tag_name": "v1.1.0"})


@pytest.mark.anyio
@needs_db
async def test_rows_are_per_identity(store):
    # Exercise 1: the same release has another ETag for another identity
    await store.save("anonymous", PATH, 'W/"e6d8"', {"tag_name": "v1.0.0"})
    await store.save("sha256:me", PATH, '"3c3b"', {"tag_name": "v1.0.0"})
    assert (await store.get("anonymous", PATH)).etag == 'W/"e6d8"'
    assert (await store.get("sha256:me", PATH)).etag == '"3c3b"'


@pytest.mark.anyio
@needs_db
async def test_rows_are_per_path(store):
    await store.save("anonymous", PATH, '"one"', {"tag_name": "v1.0.0"})
    await store.save("anonymous", "/repos/a/b/releases?per_page=5", '"many"', [{"tag_name": "v1.1.0rc1"}])
    assert (await store.get("anonymous", PATH)).etag == '"one"'
    assert (await store.get("anonymous", "/repos/a/b/releases?per_page=5")).body == [{"tag_name": "v1.1.0rc1"}]


@pytest.mark.anyio
@needs_db
async def test_touch_keeps_body_and_updates_etag(store):
    await store.save("anonymous", PATH, 'W/"abc"', {"tag_name": "v1.0.0"})
    await store.touch("anonymous", PATH, '"abc"')
    assert await store.get("anonymous", PATH) == Cached('"abc"', {"tag_name": "v1.0.0"})


@pytest.mark.anyio
@needs_db
async def test_touch_on_missing_row_creates_nothing(store):
    await store.touch("anonymous", PATH, '"abc"')
    assert await store.get("anonymous", PATH) is None


@pytest.mark.anyio
@needs_db
async def test_touch_moves_checked_at_not_fetched_at(store):
    await store.save("anonymous", PATH, '"abc"', {"tag_name": "v1.0.0"})
    async with await psycopg.AsyncConnection.connect(URL, autocommit=True) as conn:
        await conn.execute("UPDATE github_cache SET fetched_at = now() - interval '1 day', checked_at = now() - interval '1 day'")
        await store.touch("anonymous", PATH, '"abc"')
        cur = await conn.execute("SELECT now() - fetched_at > interval '1 hour', now() - checked_at < interval '1 hour' FROM github_cache")
        fetched_is_old, checked_is_new = await cur.fetchone()
    assert fetched_is_old and checked_is_new


@pytest.mark.anyio
@needs_db
async def test_two_store_objects_see_the_same_rows(store):
    # two copies of the server = two Store objects on the same database
    other = Store(URL)
    await store.save("anonymous", PATH, '"abc"', {"tag_name": "v1.0.0"})
    assert (await other.get("anonymous", PATH)).etag == '"abc"'
