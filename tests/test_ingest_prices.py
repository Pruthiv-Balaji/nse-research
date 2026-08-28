"""Tests for data/ingest_prices.py.

Parsing/idempotency/non-trading-day logic is tested with an injected `fetch`
stub (no network). ingest_bhavcopy_for_date commits internally on success (see
its docstring for why -- each date must be a durable, independent unit of work
for a multi-day backfill), so unlike tests/test_adjust.py this can't rely on
rollback-only cleanup for the "inserted" path; those tests delete their own
rows afterward.
"""

from datetime import date

import pytest

from data.db import get_connection
from data.ingest_prices import ingest_bhavcopy_for_date

# Fixture dates are SUNDAYS, deliberately: NSE never trades them, backfill()
# skips weekends outright, and a direct call for one gets a date-mismatched
# file and bails. So these dates can never hold real rows, and these tests
# cannot collide with ingested data no matter what has been backfilled.
# Each is also on the correct side of the 2024-07-08 format cutover.
_OLD_ERA_DATE = date(2020, 1, 5)  # Sunday, before the cutover
_NEW_ERA_DATE = date(2024, 8, 4)  # Sunday, after the cutover

_OLD_FORMAT_TEXT = (
    "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
    "ZTESTOLD,EQ,100.0,105.0,95.0,102.5,102.0,99.0,1000,102500.0,05-JAN-2020,50,INE000Z00000,\n"
    "ZTESTGS,GS,104.0,104.5,103.5,104.0,104.0,104.0,10,1040.0,05-JAN-2020,2,IN0000000000,\n"
)

_NEW_FORMAT_TEXT = (
    "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE,"
    " CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
    "ZTESTNEW, EQ, 04-Aug-2024, 200.00, 201.00, 206.00, 199.00, 204.00, 204.50, 203.00, 2000, 40.70, 80, 900, 45.00\n"
    "ZTESTBE, BE, 04-Aug-2024, 50.00, 51.00, 52.00, 49.00, 50.50, 50.50, 50.50, 300, 1.50, 10, 100, 33.33\n"
)


@pytest.fixture
def db_conn():
    conn = get_connection()
    try:
        yield conn
    finally:
        conn.rollback()
        conn.close()


def _committed_cleanup(symbols, dt):
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "DELETE FROM prices_raw WHERE date = %s AND symbol = ANY(%s)",
                (dt, list(symbols)),
            )
        conn.commit()
    finally:
        conn.close()


def test_old_format_parses_and_filters_to_eq(db_conn):
    result = ingest_bhavcopy_for_date(
        _OLD_ERA_DATE, conn=db_conn, fetch=lambda dt: _OLD_FORMAT_TEXT
    )
    try:
        assert result.status == "inserted"
        assert result.rows == 1  # ZTESTGS (series GS) must be filtered out

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT symbol, open, high, low, close, volume FROM prices_raw WHERE date = %s",
                (_OLD_ERA_DATE,),
            )
            rows = cur.fetchall()
        assert rows == [("ZTESTOLD", 100.0, 105.0, 95.0, 102.5, 1000)]
    finally:
        _committed_cleanup(["ZTESTOLD", "ZTESTGS"], _OLD_ERA_DATE)


def test_new_format_parses_and_filters_to_eq(db_conn):
    result = ingest_bhavcopy_for_date(
        _NEW_ERA_DATE, conn=db_conn, fetch=lambda dt: _NEW_FORMAT_TEXT
    )
    try:
        assert result.status == "inserted"
        assert result.rows == 1  # ZTESTBE (series BE) must be filtered out

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT symbol, open, high, low, close, volume FROM prices_raw WHERE date = %s",
                (_NEW_ERA_DATE,),
            )
            rows = [(s, float(o), float(h), float(l), float(c), v) for s, o, h, l, c, v in cur.fetchall()]
        # CLOSE_PRICE (204.50) is the field we adjust on, not LAST_PRICE (204.00)
        assert rows == [("ZTESTNEW", 201.0, 206.0, 199.0, 204.5, 2000)]
    finally:
        _committed_cleanup(["ZTESTNEW", "ZTESTBE"], _NEW_ERA_DATE)


def test_non_trading_day_returns_status_without_error(db_conn):
    result = ingest_bhavcopy_for_date(
        date(2099, 1, 3), conn=db_conn, fetch=lambda dt: None  # a Saturday
    )
    assert result.status == "non_trading_day"
    assert result.rows == 0


def test_holiday_serving_prior_days_file_is_rejected(db_conn):
    # Regression: NSE returns HTTP 200 for a holiday date, serving the previous
    # trading day's file (confirmed live -- requesting 2024-08-15 returns a file
    # whose DATE1 reads 14-Aug-2024). Trusting the 200 fabricated a phantom
    # trading day duplicating the prior session. The file's internal date wins.
    holiday = date(2024, 8, 11)  # Sunday; fixture file claims 04-Aug-2024
    result = ingest_bhavcopy_for_date(
        holiday, conn=db_conn, fetch=lambda dt: _NEW_FORMAT_TEXT
    )
    assert result.status == "non_trading_day"
    assert result.rows == 0

    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM prices_raw WHERE date = %s", (holiday,))
        assert cur.fetchone()[0] == 0


def test_old_format_also_validates_internal_date(db_conn):
    result = ingest_bhavcopy_for_date(
        date(2020, 1, 12), conn=db_conn, fetch=lambda dt: _OLD_FORMAT_TEXT  # Sunday; file claims 05-JAN-2020
    )
    assert result.status == "non_trading_day"
    assert result.rows == 0


def test_two_digit_year_in_file_date_is_accepted(db_conn):
    # NSE renders the old-format date inconsistently: 2020-07-13's file has
    # '13-Jul-20' in every row where other days use '06-JAN-2020'. A parser
    # accepting only four-digit years drops that trading day entirely.
    text = _OLD_FORMAT_TEXT.replace("05-JAN-2020", "05-Jan-20")
    result = ingest_bhavcopy_for_date(_OLD_ERA_DATE, conn=db_conn, fetch=lambda dt: text)
    try:
        assert result.status == "inserted"
        assert result.rows == 1
    finally:
        _committed_cleanup(["ZTESTOLD", "ZTESTGS"], _OLD_ERA_DATE)


def test_unparseable_file_date_raises(db_conn):
    text = _OLD_FORMAT_TEXT.replace("05-JAN-2020", "not-a-date")
    with pytest.raises(ValueError, match="unrecognised bhavcopy date"):
        ingest_bhavcopy_for_date(_OLD_ERA_DATE, conn=db_conn, fetch=lambda dt: text)


def test_already_present_skips_fetch_entirely(db_conn):
    dt = date(2099, 1, 5)

    def fetch_raises(dt):
        raise AssertionError("fetch should not be called when a row already exists for this date")

    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO prices_raw (symbol, date, open, high, low, close, volume) "
            "VALUES ('ZTESTEXIST', %s, 1, 1, 1, 1, 1)",
            (dt,),
        )

    result = ingest_bhavcopy_for_date(dt, conn=db_conn, fetch=fetch_raises)
    assert result.status == "already_present"
