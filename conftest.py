"""
Loaded by pytest before any test file. Tests never touch the real data: if DATABASE_URL
points to 'radar', tests use 'radar_test' instead, created here the first time, with the
same migrations as the real database so tests and production share one schema.
"""
import os
import sys
from pathlib import Path

import psycopg

sys.path.insert(0, str(Path(__file__).parent / "common"))
import migrate  # noqa: E402

url = os.environ.get("DATABASE_URL")
if url:
    base, _, name = url.rpartition("/")
    test_name = name if name.endswith("_test") else f"{name}_test"
    with psycopg.connect(url, autocommit=True) as conn:
        if conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (test_name,)).fetchone() is None:
            conn.execute(f'CREATE DATABASE "{test_name}"')
    os.environ["DATABASE_URL"] = f"{base}/{test_name}"
    migrate.apply(os.environ["DATABASE_URL"])
