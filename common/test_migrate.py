import sys
from pathlib import Path

import psycopg
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent / "common"))
import migrate  # noqa: E402


def test_every_migration_has_its_own_number():
    migrate.files()   # raises if two share a number


def test_they_are_applied_in_order():
    assert [f.name for f in migrate.files()] == sorted(f.name for f in migrate.files())


def test_nothing_is_applied_twice():
    import os
    url = os.environ["DATABASE_URL"]
    assert migrate.apply(url) == []            # conftest already applied them
    with psycopg.connect(url) as conn:
        rows = conn.execute("SELECT count(*) FROM schema_migrations").fetchone()[0]
    assert rows == len(migrate.files())


def test_a_fresh_database_gets_every_table(tmp_path):
    import os
    url = os.environ["DATABASE_URL"]
    base, _, name = url.rpartition("/")
    fresh = f"{name}_mig"
    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(f'DROP DATABASE IF EXISTS "{fresh}"')
        conn.execute(f'CREATE DATABASE "{fresh}"')
    try:
        applied = migrate.apply(f"{base}/{fresh}")
        assert len(applied) == len(migrate.files())
        with psycopg.connect(f"{base}/{fresh}") as conn:
            tables = {r[0] for r in conn.execute(
                "SELECT tablename FROM pg_tables WHERE schemaname = 'public'").fetchall()}
        assert {"items", "edges", "arxiv_coverage", "github_cache", "arxiv_cache",
                "rate_limits", "collector_runs", "repo_candidates"} <= tables
    finally:
        with psycopg.connect(url, autocommit=True) as conn:
            conn.execute(f'DROP DATABASE IF EXISTS "{fresh}"')
