"""
Writes the weekly digest from the radar's store. No model, no network.

    python digest/weekly.py              # the last 7 days
    python digest/weekly.py --days 14
"""
import asyncio
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "common")]

from items import PaperStore, day_bounds   # noqa: E402

TOP_PAPERS = 10
TOP_REPOS = 10


async def releases(conn, first: date, last: date) -> list[dict]:
    start, end = day_bounds(first, last)
    cur = await conn.execute(
        """SELECT split_part(external_id, '@', 1) AS repo,
                  raw->>'tag_name' AS tag,
                  title, url, published_at::date
           FROM items
           WHERE source = 'github_release'
             AND first_seen_at >= %s AND first_seen_at < %s
           ORDER BY published_at DESC, repo""",
        (start, end),
    )
    return [{"repo": r[0], "tag": r[1], "title": r[2], "url": r[3], "published": r[4]}
            for r in await cur.fetchall()]


async def counts(conn, first: date, last: date) -> dict:
    start, end = day_bounds(first, last)
    cur = await conn.execute(
        """SELECT source, count(*) FILTER (WHERE first_seen_at >= %(start)s AND first_seen_at < %(end)s),
                  count(*)
           FROM items GROUP BY source ORDER BY source""",
        {"start": start, "end": end},
    )
    rows = await cur.fetchall()
    cur = await conn.execute(
        "SELECT count(*) FROM edges WHERE first_seen_at >= %s AND first_seen_at < %s", (start, end))
    (new_edges,) = await cur.fetchone()
    cur = await conn.execute("SELECT count(*) FROM edges")
    (all_edges,) = await cur.fetchone()
    return {"items": rows, "new_edges": new_edges, "all_edges": all_edges}


def markdown(first: date, last: date, rels: list[dict], papers: list[dict],
             repos: list[tuple[str, int]], c: dict) -> str:
    year, week, _ = last.isocalendar()
    out = [f"# AI radar, week {week} of {year}",
           f"\n{first:%-d %B} to {last:%-d %B %Y}. Collected by ai-radar, nothing written by a model.\n"]

    out.append(f"## Releases ({len(rels)})\n")
    if rels:
        out.append("| Repository | Release | Published |")
        out.append("|---|---|---|")
        for r in rels:
            name = r["tag"] or r["title"]
            out.append(f"| [{r['repo']}]({r['url']}) | {name} | {r['published']} |")
    else:
        out.append("Nothing new from the watched repositories.")

    out.append(f"\n## Papers that come with code ({len(papers)} of the newest)\n")
    for p in papers:
        links = ", ".join(f"[{repo}](https://github.com/{repo})" for repo in p["repos"])
        out.append(f"- [{p['title']}]({p['url']}) · {links}")

    out.append("\n## Repositories the research points at\n")
    if repos:
        out.append("| Repository | Papers |")
        out.append("|---|---|")
        for repo, n in repos:
            out.append(f"| [{repo}](https://github.com/{repo}) | {n} |")

    out.append("\n## This week in numbers\n")
    out.append("| Source | New this week | In the store |")
    out.append("|---|---|---|")
    for source, new, total in c["items"]:
        out.append(f"| {source} | {new} | {total} |")
    out.append(f"| links between them | {c['new_edges']} | {c['all_edges']} |")
    return "\n".join(out) + "\n"


async def build(url: str, days: int, now: datetime | None = None) -> tuple[Path, str]:
    now = now or datetime.now(timezone.utc)
    last = now.date()
    first = last - timedelta(days=days - 1)
    store = PaperStore(url)
    async with await psycopg.AsyncConnection.connect(url, autocommit=True) as conn:
        rels = await releases(conn, first, last)
        c = await counts(conn, first, last)
    papers = await store.papers_with_code(first, last, None, TOP_PAPERS)
    repos = await store.top_repos(first, last, TOP_REPOS)

    text = markdown(first, last, rels, papers, repos, c)
    year, week, _ = last.isocalendar()
    path = ROOT / "digests" / f"{year}-W{week:02d}.md"
    path.parent.mkdir(exist_ok=True)
    path.write_text(text)
    return path, text


async def main() -> Path:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set")
    days = 7
    if "--days" in sys.argv:
        days = int(sys.argv[sys.argv.index("--days") + 1])
    path, _ = await build(url, days)
    print(f"wrote {path.relative_to(ROOT)}")
    return path


if __name__ == "__main__":
    asyncio.run(main())
