"""Shared fixtures: a real Postgres test database, rolled back after every test."""

import os
from collections.abc import Iterator
from pathlib import Path

import psycopg
import pytest

SCHEMA_FILE = Path(__file__).parent.parent / "db" / "schema.sql"


@pytest.fixture(scope="session")
def test_db_url() -> str:
    """Return the test database URL from TEST_DATABASE_URL, or skip DB tests."""
    url = os.environ.get("TEST_DATABASE_URL")
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set, skipping database tests")
    return url


@pytest.fixture(scope="session")
def schema_loaded(test_db_url: str) -> None:
    """Wipe the test database and load db/schema.sql into it, once per session."""
    with psycopg.connect(test_db_url, autocommit=True) as conn:
        # The wipe below is destructive, so never let it near the real database.
        if not conn.info.dbname.endswith("_test"):
            raise RuntimeError(
                f"Refusing to wipe '{conn.info.dbname}': test database names must end in '_test'"
            )
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
        conn.execute(SCHEMA_FILE.read_text())


@pytest.fixture
def db(test_db_url: str, schema_loaded: None) -> Iterator[psycopg.Connection]:
    """Yield a connection whose changes are rolled back when the test ends."""
    conn = psycopg.connect(test_db_url)
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()
