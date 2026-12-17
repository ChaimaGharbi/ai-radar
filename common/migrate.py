"""
Applies the SQL files in sql/migrations in order, once each.

    python common/migrate.py            uses DATABASE_URL
    python common/migrate.py --list     shows which have been applied

A migration is one numbered file describing one change to the database. The database itself
records which ones have run, in schema_migrations, so none is applied twice and a fresh machine
can be built up to the same state in the same order. Nothing else in this project creates tables.
"""
import os
import sys
from pathlib import Path

import psycopg

MIGRATIONS = Path(__file__).resolve().parent.parent / "sql/migrations"

LEDGER = """
CREATE TABLE IF NOT EXISTS schema_migrations (
    version    text        PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);
"""


def files() -> list[Path]:
    found = sorted(MIGRATIONS.glob("*.sql"))
    versions = [f.name.split("_")[0] for f in found]
    if len(set(versions)) != len(versions):
        raise RuntimeError(f"two migrations share a number: {sorted(versions)}")
    return found


def pending(applied: set[str]) -> list[Path]:
    return [f for f in files() if f.name not in applied]


def apply(url: str) -> list[str]:
    """Each file runs in its own transaction: a failure leaves the ones before it applied."""
    done = []
    with psycopg.connect(url) as conn:
        conn.execute(LEDGER)
        conn.commit()
        applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        for path in pending(applied):
            conn.execute(path.read_text())
            conn.execute("INSERT INTO schema_migrations (version) VALUES (%s)", (path.name,))
            conn.commit()
            done.append(path.name)
    return done


def main() -> None:
    url = os.environ.get("DATABASE_URL")
    if not url:
        raise SystemExit("DATABASE_URL is not set")
    if "--list" in sys.argv:
        with psycopg.connect(url) as conn:
            conn.execute(LEDGER)
            applied = {r[0] for r in conn.execute("SELECT version FROM schema_migrations").fetchall()}
        for path in files():
            print(f"{'applied' if path.name in applied else 'pending':>8}  {path.name}")
        return
    done = apply(url)
    print(f"applied {len(done)}: {', '.join(done)}" if done else "nothing to apply")


if __name__ == "__main__":
    main()
