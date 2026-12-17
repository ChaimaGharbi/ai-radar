"""
The shared store for GitHub answers: the last ETag and the last body, per (identity, path).
Every copy of the server reads and writes it, and the nightly collector will too (ADR-0003).
Knows nothing about MCP, like conditional.py.
"""
import hashlib
from dataclasses import dataclass

import psycopg
from psycopg.types.json import Jsonb



def identity_of(token: str | None) -> str:
    """The token itself is never stored: only a fingerprint that can't be turned back into it."""
    if not token:
        return "anonymous"
    return "sha256:" + hashlib.sha256(token.encode()).hexdigest()


@dataclass
class Cached:
    etag: str | None
    body: dict | list


class Store:
    def __init__(self, url: str):
        self.url = url

    async def _connect(self) -> psycopg.AsyncConnection:
        # One short connection per operation: simple, and fine at a few calls a minute.
        # A connection pool comes when the collector makes hundreds of calls a night.
        return await psycopg.AsyncConnection.connect(self.url, autocommit=True)

    async def setup(self) -> None:
        """The schema comes from sql/migrations, applied by common/migrate.py, not from here."""
        async with await self._connect() as conn:
            await conn.execute("SELECT 1")

    async def get(self, identity: str, path: str) -> Cached | None:
        async with await self._connect() as conn:
            cur = await conn.execute(
                "SELECT etag, body FROM github_cache WHERE identity = %s AND path = %s",
                (identity, path),
            )
            row = await cur.fetchone()
        if row is None:
            return None
        return Cached(etag=row[0], body=row[1])

    async def save(self, identity: str, path: str, etag: str | None, body: dict | list) -> None:
        """After a 200: insert the row, or replace the ETag and the body if it exists."""
        async with await self._connect() as conn:
            await conn.execute(
                """
                INSERT INTO github_cache (identity, path, etag, body)
                VALUES (%s, %s, %s, %s)
                ON CONFLICT (identity, path) DO UPDATE
                SET etag = EXCLUDED.etag, body = EXCLUDED.body,
                    fetched_at = now(), checked_at = now()
                """,
                (identity, path, etag, Jsonb(body)),
            )

    async def touch(self, identity: str, path: str, etag: str | None) -> None:
        """After a 304: the body is still right. Keep GitHub's current ETag, note when it was checked."""
        async with await self._connect() as conn:
            await conn.execute(
                "UPDATE github_cache SET etag = %s, checked_at = now() WHERE identity = %s AND path = %s",
                (etag, identity, path),
            )
