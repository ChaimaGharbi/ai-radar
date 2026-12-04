# ai-radar

A multi-agent system that watches AI engineering news (GitHub releases, papers, models, blogs),
answers questions with citations and publishes digests. Built to learn MCP, A2A and agentic
design patterns hands-on.

Status: **Sprint 1, v0.1.0.** One MCP server: GitHub releases.

## Demo: Sprint 1 (v0.1.0)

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

## Run it

    python -m venv .venv && source .venv/bin/activate
    pip install -r requirements.txt
    python -m pytest -q
    npx @modelcontextprotocol/inspector@2.16.0

In the Inspector, add a stdio server: command `<repo>/.venv/bin/python`,
argument `servers/github_releases/server.py`, working directory `<repo>`,
then **Settings → Protocol Era → modern**.

Optional: set `GITHUB_TOKEN` in the server's environment to raise GitHub's limit
from 60 to 5,000 requests an hour.

## Pinned versions

MCP spec `2026-07-28` · `mcp==2.3.0` · MCP Inspector `2.16.0`

## License

MIT