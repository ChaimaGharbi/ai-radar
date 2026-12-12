# ai-radar

One place for AI news. ai-radar collects new releases, papers, models and blog posts
from many sources, links the ones that belong together, and answers questions about
them with sources. Built to learn MCP, A2A and agentic design patterns hands-on.

Status: **v0.4.0.** Two stateless MCP servers (GitHub releases, arXiv papers), a nightly
collector that stores every release and paper once in Postgres, and a first agent that
answers questions from that store with a link for every claim, traced in Langfuse.

Article: [MCP dropped sessions. My debugging tool didn't.](https://chaimagharbi.com/writing/stateless-mcp-server/)

## How it fits together

```mermaid
flowchart LR
    Q([question]) --> A[agent<br/>Groq model, 5-call budget]
    A -- MCP over HTTP --> G[GitHub releases server]
    A -- MCP over HTTP --> X[arXiv papers server]
    C[nightly collector] --> S[(Postgres<br/>items, caches, coverage)]
    G <--> S
    X <--> S
    G -. conditional requests .-> GH[GitHub API]
    X -. only when the store<br/>doesn't cover it .-> AX[arXiv API]
    C -.-> GH
    C -.-> AX
    A -. every call .-> L[Langfuse trace]
```

- **Collect once, answer many times.** The collector asks each source once a night and saves
  every release and paper once, with where and when it was seen. Agents answer from that store.
- **arXiv live only when needed.** The paper tool answers from the store when it covers the
  question (watched category, every day collected completely), and asks arXiv otherwise.
- **Nothing in a server's memory.** Any copy of a server answers any request; what must be
  remembered lives in Postgres.

## Numbers

| | |
|---|---|
| Unchanged day, GitHub (30 repos) | all 30 answered `304`: 617,686 bytes not downloaded |
| A `200` is not news | of 7 repos that answered `200` on a later run, only 2 had a new release |
| arXiv backfill | 75 category-days, every page, 10,585 papers in 6.3 minutes |
| Same question, live vs store | paper tool **35.8 s and failed** (arXiv 429) vs **0.05 s**; whole question 38.3 s vs **3.4 s** |
| Tests | 82, no network; database tests run in a separate `radar_test` database |

## Demo

**The agent answers from the store.** One question, three model calls, two tool calls, traced:

| Live from arXiv (35.8 s, failed) | From the store (0.05 s) |
|---|---|
| ![Live](docs/img/09-trace-live.png) | ![Store](docs/img/10-trace-store.png) |

**The nightly collector, two runs back to back.** The second run downloads nothing and finds nothing new:

![Collector two runs](docs/img/08-collector-two-runs.png)

**Shared store, conditional requests.** Copy A gets the full release (200); copy B asks for the
same release, GitHub answers 304 with no body, and copy B answers from the row copy A saved:

![Shared store](docs/img/07-shared-store.png)

**Stateless, proven with two copies.** With the new protocol every call works on either copy.
With the old protocol and sessions, copy B answers 404:

![Two copies](docs/img/05-two-copies.png)

<details>
<summary>More: the GitHub tool in the MCP Inspector</summary>

![Modern protocol](docs/img/01-modern-protocol.png)
![Latest release](docs/img/02-latest-release.png)
![Include prereleases](docs/img/03-include-prereleases.png)
![No such repo](docs/img/04-no-such-repo.png)
![HTTP headers](docs/img/06-http-headers.png)

</details>

## Run it

Python 3.15 (`.python-version`) and Docker.

    uv venv && source .venv/bin/activate
    uv pip install -r requirements.txt
    cp .env.example .env                  # fill in your keys, see Settings
    set -a; source .env; set +a
    docker compose up -d                  # Postgres 18, on 127.0.0.1 only
    pytest -q

### Collect

    python collector/collect.py --days 14    # once: fills the store with the last 14 days
    python collector/collect.py              # nightly: the last 3 days, plus every GitHub repo

The repos are listed in `collector/github_repos.txt`.

### Ask

    MCP_TRANSPORT=http MCP_PORT=8000 python servers/github_releases/server.py
    MCP_TRANSPORT=http MCP_PORT=8100 python servers/arxiv_papers/arxiv_server.py
    python agent/agent.py

### Inspect a server

    npx @modelcontextprotocol/inspector@2.16.0

Add a Streamable HTTP server (`http://127.0.0.1:8000/mcp`), then **Settings → Protocol Era → modern**.

### Two-copies demos

    bash demos/stateless/two_copies.sh           # any copy answers any request
    bash demos/shared_store/two_copies_cache.sh  # copy B gets a 304 for what copy A fetched

The servers and Postgres listen on `127.0.0.1` only. Don't expose them before there is authentication.

### Settings

All in `.env` (git-ignored); `.env.example` lists them.

| Variable | Meaning |
|---|---|
| `DATABASE_URL` | the store, e.g. `postgresql://radar:radar@127.0.0.1:5432/radar` (dev only). Tests use `<name>_test` |
| `RADAR_GITHUB_TOKEN` | read-only GitHub token: 5,000 requests an hour instead of 60, and 304 answers are free. Its own name, so `gh` and `git` never pick it up |
| `GROQ_API_KEY`, `GROQ_MODEL` | the agent's model, e.g. `openai/gpt-oss-120b`. Any OpenAI-compatible provider works |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` | where the agent's traces go |
| `MCP_TRANSPORT`, `MCP_HOST`, `MCP_PORT` | `stdio` (default) or `http`; `127.0.0.1`; `8000` for GitHub, `8100` for arXiv |

## Decisions

Every choice and its reason is written down as an architecture decision record in [`docs/adr`](docs/adr):

| | |
|---|---|
| [0001](docs/adr/ADR-0001.md) | pinned versions |
| [0002](docs/adr/ADR-0002.md) | transport: stdio and HTTP, no sessions |
| [0003](docs/adr/ADR-0003.md) | the last GitHub answer lives in a shared Postgres table |
| [0004](docs/adr/ADR-0004.md) | arXiv: a 6-hour cache and one 3-second wait shared by every copy |
| [0005](docs/adr/ADR-0005.md) | one `items` table for everything seen, with where and when |
| [0006](docs/adr/ADR-0006.md) | the model: Groq's free tier, few calls, every call traced |
| [0007](docs/adr/ADR-0007.md) | agents answer from the store, arXiv live only when it isn't covered |

## Pinned versions

Python `3.15` · MCP spec `2026-07-28` · `mcp==2.3.0` · MCP Inspector `2.16.0` · Postgres `18.7` ·
`psycopg[binary]==3.3.10` · `httpx==0.29.0` · `defusedxml==0.7.1` · `openai==3.66.0` · `langfuse==5.3.0` · `pytest==9.2.0`

## License

MIT
