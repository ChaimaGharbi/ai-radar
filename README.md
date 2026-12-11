# ai-radar

One place for AI news. ai-radar collects new releases, papers, models and blog posts
from many sources, links the ones that belong together, and answers questions about
them with sources. Built to learn MCP, A2A and agentic design patterns hands-on.

Status: **v0.3.0.** One stateless MCP server (GitHub releases), over stdio or HTTP,
with a shared Postgres store so no copy downloads an unchanged release twice.

Article: [MCP dropped sessions. My debugging tool didn't.](https://chaimagharbi.com/writing/stateless-mcp-server/)

## Demo

A stateless MCP server (spec `2026-07-28`) exposing one tool, `get_latest_release`,
which returns the latest release of any GitHub repository.

**Modern protocol, no handshake:** the client starts with `server/discover`, never `initialize`.

![Modern protocol](docs/img/01-modern-protocol.png)

**Latest stable release**, with structured output:

![Latest release](docs/img/02-latest-release.png)

**Including prereleases** (betas and release candidates):

![Include prereleases](docs/img/03-include-prereleases.png)

**A repository that does not exist** is reported as a tool error, not an empty result:

![No such repo](docs/img/04-no-such-repo.png)

**Stateless, proven with two copies.** Requests are split between two copies of the server.
With the new protocol every call works on either copy. With the old protocol and sessions,
copy B answers 404, because it never heard of the session copy A handed out.

![Two copies](docs/img/05-two-copies.png)

**Over HTTP**, every request carries its method, tool name and protocol version as headers,
and no session id:

![HTTP headers](docs/img/06-http-headers.png)

**Shared store, conditional requests.** The server keeps nothing between calls, so the last
answer from GitHub lives in one Postgres table that every copy reads and writes. Each call
sends the stored fingerprint of the answer (its ETag). Copy A gets the full release (200);
copy B asks for the same release, GitHub answers 304 "unchanged" with no body, and copy B
answers from the row copy A saved: `fetched_at` stays, `checked_at` moves.

![Shared store](docs/img/07-shared-store.png)

## Run it

    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    docker compose up -d                  # Postgres 18, on 127.0.0.1 only
    export DATABASE_URL=postgresql://radar:radar@127.0.0.1:5432/radar
    python -m pytest -q                   # store tests skip themselves without DATABASE_URL
    npx @modelcontextprotocol/inspector@2.16.0

### Over stdio

In the Inspector, add a stdio server: command `<repo>/.venv/bin/python`,
argument `servers/github_releases/server.py`, working directory `<repo>`,
then **Settings → Protocol Era → modern**.

### Over HTTP

    MCP_TRANSPORT=http MCP_PORT=8001 .venv/bin/python servers/github_releases/server.py

In the Inspector, add a Streamable HTTP server with the URL `http://127.0.0.1:8001/mcp`,
then **Settings → Protocol Era → modern**.

The server listens on `127.0.0.1` (this machine only). Don't expose it before it has authentication.

### Two-copies demos

    bash demos/stateless/two_copies.sh           # any copy answers any request
    bash demos/shared_store/two_copies_cache.sh  # copy B gets a 304 for what copy A fetched

### Settings

| Variable | Default | Meaning |
|---|---|---|
| `MCP_TRANSPORT` | `stdio` | `stdio` or `http` |
| `MCP_HOST` | `127.0.0.1` | address to listen on over HTTP |
| `MCP_PORT` | `8000` | port to listen on over HTTP |
| `RADAR_GITHUB_TOKEN` | none | raises GitHub's limit from 60 to 5,000 requests an hour, and makes 304 answers free |
| `DATABASE_URL` | none, required | the shared store, e.g. `postgresql://radar:radar@127.0.0.1:5432/radar` (dev only) |

## Pinned versions

MCP spec `2026-07-28` · `mcp==2.3.0` · MCP Inspector `2.16.0` · Postgres `18.7` · `psycopg[binary]==3.3.10`

## License

MIT
