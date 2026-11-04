"""Test configuration: every test runs against nse_research_test, never the real database.

DATABASE_URL is repointed before any test opens a connection (data.db reads it at
call time and load_dotenv never overrides a variable that is already set). The
guard below then checks where connections actually land, so a bad TEST_DATABASE_URL
fails every test rather than writing fixture rows into real data.
"""

import os
from pathlib import Path

import pytest
from dotenv import load_dotenv

from data.db import get_connection

load_dotenv()
os.environ["DATABASE_URL"] = os.environ["TEST_DATABASE_URL"]

TEST_DATABASE = "nse_research_test"


def assert_test_database(conn) -> None:
    with conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        name = cur.fetchone()[0]
    if name != TEST_DATABASE:
        pytest.fail(f"tests must run against {TEST_DATABASE}, but this connection is to {name}", pytrace=False)


@pytest.fixture(scope="session", autouse=True)
def _test_schema():
    """Apply the real schema, and refuse to start if an earlier run left rows behind."""
    conn = get_connection()
    try:
        assert_test_database(conn)
        with conn.cursor() as cur:
            cur.execute((Path(__file__).parent / "data" / "schema.sql").read_text(encoding="utf-8"))
            for table in ("prices_raw", "symbols", "corporate_actions", "special_sessions"):
                cur.execute(f"SELECT count(*) FROM {table}")
                leftover = cur.fetchone()[0]
                if leftover:
                    pytest.fail(f"{TEST_DATABASE}.{table} holds {leftover} committed rows", pytrace=False)
        conn.commit()
    finally:
        conn.close()


@pytest.fixture(autouse=True)
def _database_guard():
    conn = get_connection()
    try:
        assert_test_database(conn)
    finally:
        conn.close()


@pytest.fixture
def db_conn():
    """A connection whose writes are always rolled back."""
    conn = get_connection()
    try:
        assert_test_database(conn)
        yield conn
    finally:
        conn.rollback()
        conn.close()
