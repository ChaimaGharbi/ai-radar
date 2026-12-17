"""
Decides which of the repos named by papers deserve a place on the watch list.

    python collector/triage_repos.py --limit 500     ask GitHub about candidates, a chunk at a time
    python collector/triage_repos.py --promote       print the ones that pass the rule

The rule (C-06): a repo joins the watch list when it has published at least one release,
was pushed to in the last 90 days, and was named by at least two papers that share no author.
Two papers from the same group are one group's opinion, not independent evidence.
"""
import asyncio
import os
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "common")]

SCHEMA = """
CREATE TABLE IF NOT EXISTS repo_candidates (
    repo                 text PRIMARY KEY,
    papers               integer NOT NULL,
    independent_papers   integer NOT NULL,
    stars                integer,
    pushed_at            timestamptz,
    has_release          boolean,
    archived             boolean,
    is_fork              boolean,
    missing              boolean NOT NULL DEFAULT false,
    checked_at           timestamptz
);
"""

PUSHED_WITHIN_DAYS = 90
MIN_INDEPENDENT_PAPERS = 2
http_transport = None


def normalize_author(name: str) -> str:
    stripped = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return " ".join(stripped.lower().split())


def independent_count(author_lists: list[list[str]]) -> int:
    """How many of these papers can be chosen so that no two share an author."""
    chosen: list[set[str]] = []
    for authors in sorted(author_lists, key=len):
        names = {normalize_author(a) for a in authors}
        if all(not names & taken for taken in chosen):
            chosen.append(names)
    return len(chosen)


async def candidates(conn, watched: set[str]) -> dict[str, tuple[int, int]]:
    cur = await conn.execute(
        """SELECT e.to_id, array_agg(i.raw->'authors')
           FROM edges e
           JOIN items i ON e.from_source = i.source AND e.from_id = i.external_id
           WHERE e.to_source = 'github_repo' AND e.kind = 'mentions_code'
           GROUP BY e.to_id""")
    out = {}
    for repo, author_lists in await cur.fetchall():
        if repo in watched:
            continue
        lists = [list(a or []) for a in author_lists]
        out[repo] = (len(lists), independent_count(lists))
    return out


def client() -> httpx.AsyncClient:
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "c-radar"}
    if os.environ.get("RADAR_GITHUB_TOKEN"):
        headers["Authorization"] = f"Bearer {os.environ['RADAR_GITHUB_TOKEN']}"
    return httpx.AsyncClient(base_url="https://api.github.com", headers=headers,
                             timeout=15.0, follow_redirects=True, transport=http_transport)


async def wait_if_low(response: httpx.Response) -> None:
    remaining = response.headers.get("x-ratelimit-remaining")
    reset = response.headers.get("x-ratelimit-reset")
    if remaining is not None and int(remaining) <= 2 and reset:
        seconds = max(0, int(reset) - int(datetime.now(timezone.utc).timestamp())) + 5
        print(f"  rate limit reached, waiting {seconds}s", flush=True)
        await asyncio.sleep(seconds)


async def ask_github(http: httpx.AsyncClient, repo: str) -> dict:
    details = await http.get(f"/repos/{repo}")
    await wait_if_low(details)
    if details.status_code == 404:
        return {"missing": True}
    if details.status_code != 200:
        raise RuntimeError(f"GitHub answered {details.status_code} for {repo}")
    data = details.json()
    releases = await http.get(f"/repos/{repo}/releases", params={"per_page": 1})
    await wait_if_low(releases)
    return {
        "missing": False,
        "stars": data.get("stargazers_count"),
        "pushed_at": data.get("pushed_at"),
        "archived": data.get("archived"),
        "is_fork": data.get("fork"),
        "has_release": bool(releases.status_code == 200 and releases.json()),
    }


def passes(row: dict, now: datetime) -> bool:
    if row["missing"] or row["archived"] or row["is_fork"] or not row["has_release"]:
        return False
    if row["independent_papers"] < MIN_INDEPENDENT_PAPERS:
        return False
    pushed = row["pushed_at"]
    return pushed is not None and pushed > now - timedelta(days=PUSHED_WITHIN_DAYS)


def watch_list() -> set[str]:
    lines = (ROOT / "collector/github_repos.txt").read_text().splitlines()
    return {line.split("#")[0].strip().lower() for line in lines if line.split("#")[0].strip()}


async def check(url: str, limit: int) -> dict:
    watched = watch_list()
    counts = {"checked": 0, "missing": 0, "skipped": 0}
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await conn.execute(SCHEMA)
        found = await candidates(conn, watched)
        for repo, (papers, independent) in found.items():
            await conn.execute(
                """INSERT INTO repo_candidates (repo, papers, independent_papers)
                   VALUES (%s, %s, %s)
                   ON CONFLICT (repo) DO UPDATE SET papers = EXCLUDED.papers,
                                                    independent_papers = EXCLUDED.independent_papers""",
                (repo, papers, independent))
        cur = await conn.execute(
            """SELECT repo FROM repo_candidates
               WHERE checked_at IS NULL AND independent_papers >= %s
               ORDER BY independent_papers DESC, papers DESC, repo LIMIT %s""",
            (MIN_INDEPENDENT_PAPERS, limit))
        todo = [r[0] for r in await cur.fetchall()]
        counts["skipped"] = len(found) - len(todo)

        async with client() as http:
            for repo in todo:
                row = await ask_github(http, repo)
                counts["checked"] += 1
                counts["missing"] += bool(row["missing"])
                await conn.execute(
                    """UPDATE repo_candidates
                       SET missing = %(missing)s, stars = %(stars)s, pushed_at = %(pushed_at)s,
                           has_release = %(has_release)s, archived = %(archived)s, is_fork = %(is_fork)s,
                           checked_at = now()
                       WHERE repo = %(repo)s""",
                    {"repo": repo, **{k: row.get(k) for k in
                                      ("missing", "stars", "pushed_at", "has_release", "archived", "is_fork")}})
    return counts


async def promote(url: str) -> list[dict]:
    now = datetime.now(timezone.utc)
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        await conn.execute(SCHEMA)
        cur = await conn.execute(
            """SELECT repo, papers, independent_papers, stars, pushed_at, has_release, archived, is_fork, missing
               FROM repo_candidates WHERE checked_at IS NOT NULL
               ORDER BY independent_papers DESC, stars DESC NULLS LAST, repo""")
        rows = [dict(zip([c.name for c in cur.description], r)) for r in await cur.fetchall()]
    return [r for r in rows if passes(r, now)]


async def main() -> None:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set")
    if "--promote" in sys.argv:
        winners = await promote(url)
        for row in winners:
            print(f"{row['repo']}  {row['independent_papers']} independent papers, "
                  f"{row['stars']} stars, pushed {row['pushed_at']:%Y-%m-%d}")
        print(f"{len(winners)} repos pass the rule")
        return
    limit = int(sys.argv[sys.argv.index("--limit") + 1]) if "--limit" in sys.argv else 200
    counts = await check(url, limit)
    print(f"checked {counts['checked']} repos, {counts['missing']} gone, "
          f"{counts['skipped']} named by too few independent papers to be worth asking")


if __name__ == "__main__":
    asyncio.run(main())
