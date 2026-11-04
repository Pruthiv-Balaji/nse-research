"""The test database is isolated from real data, and prices_raw is append-only."""

import psycopg
import pytest

from conftest import TEST_DATABASE, assert_test_database
from data.db import get_connection


class _FakeCursor:
    def __init__(self, name):
        self.name = name

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, sql):
        assert sql == "SELECT current_database()"

    def fetchone(self):
        return (self.name,)


class _FakeConn:
    def __init__(self, name):
        self.name = name

    def cursor(self):
        return _FakeCursor(self.name)


@pytest.mark.parametrize("name", ["nse_research", "postgres", "nse_research_test2"])
def test_guard_fails_on_anything_but_the_test_database(name):
    with pytest.raises(pytest.fail.Exception, match=f"this connection is to {name}"):
        assert_test_database(_FakeConn(name))


def test_guard_accepts_the_test_database():
    assert assert_test_database(_FakeConn(TEST_DATABASE)) is None


def test_get_connection_lands_on_the_test_database():
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT current_database()")
        assert cur.fetchone()[0] == "nse_research_test"


@pytest.mark.parametrize(
    "statement",
    ["UPDATE prices_raw SET close = 1", "DELETE FROM prices_raw", "TRUNCATE prices_raw"],
)
def test_prices_raw_refuses_rewrites(db_conn, statement):
    with db_conn.cursor() as cur, pytest.raises(psycopg.errors.InsufficientPrivilege):
        cur.execute(statement)


def test_prices_raw_still_accepts_inserts(db_conn):
    with db_conn.cursor() as cur:
        cur.execute(
            """INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
               VALUES ('ZTESTINS', '2099-01-05', 1, 1, 1, 1, 1, 'EQ')"""
        )
        assert cur.rowcount == 1
