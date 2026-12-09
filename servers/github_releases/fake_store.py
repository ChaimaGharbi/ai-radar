"""
A store kept in a dict, for tests only: same methods as Store, no database.
The server never uses it on its own (that would be option A of ADR-0003).
"""
from store import Cached


class MemoryStore:
    def __init__(self):
        self.rows: dict[tuple[str, str], Cached] = {}

    async def setup(self) -> None:
        pass

    async def get(self, identity: str, path: str) -> Cached | None:
        return self.rows.get((identity, path))

    async def save(self, identity: str, path: str, etag: str | None, body: dict | list) -> None:
        self.rows[(identity, path)] = Cached(etag, body)

    async def touch(self, identity: str, path: str, etag: str | None) -> None:
        if (identity, path) in self.rows:
            self.rows[(identity, path)].etag = etag
