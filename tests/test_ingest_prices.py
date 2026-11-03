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
from data.ingest_prices import SeriesCollisionError, ingest_bhavcopy_for_date

# Fixture dates are SUNDAYS, deliberately: NSE almost never trades them (the
# few special weekend sessions are known and none falls on these dates), and a
# live request for one gets a date-mismatched file and bails. So these dates
# hold no real rows, and these tests cannot collide with ingested data.
# Each is also on the correct side of the 2024-07-08 format cutover.
_OLD_ERA_DATE = date(2020, 1, 5)  # Sunday, before the cutover
_NEW_ERA_DATE = date(2024, 8, 4)  # Sunday, after the cutover

_OLD_FORMAT_TEXT = (
    "SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,\n"
    "ZTESTOLD,EQ,100.0,105.0,95.0,102.5,102.0,99.0,1000,102500.0,05-JAN-2020,50,INE000Z00000,\n"
    "ZTESTOLDBZ,BZ,10.0,10.5,9.5,10.0,10.0,10.0,5,50.0,05-JAN-2020,2,INE000Z00009,\n"
    "ZTESTGS,GS,104.0,104.5,103.5,104.0,104.0,104.0,10,1040.0,05-JAN-2020,2,IN0000000000,\n"
)

_NEW_FORMAT_TEXT = (
    "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE,"
    " CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"
    "ZTESTNEW, EQ, 04-Aug-2024, 200.00, 201.00, 206.00, 199.00, 204.00, 204.50, 203.00, 2000, 40.70, 80, 900, 45.00\n"
    "ZTESTBE, BE, 04-Aug-2024, 50.00, 51.00, 52.00, 49.00, 50.50, 50.50, 50.50, 300, 1.50, 10, 100, 33.33\n"
    "ZTESTSM, SM, 04-Aug-2024, 20.00, 21.00, 22.00, 19.00, 20.50, 20.50, 20.50, 100, 0.20, 5, 50, 50.00\n"
    "ZTESTBLANK, , 04-Aug-2024, 20.00, 21.00, 22.00, 19.00, 20.50, 20.50, 20.50, 100, 0.20, 5, 50, 50.00\n"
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


_ALL_TEST_SYMBOLS = [
    "ZTESTOLD", "ZTESTOLDBZ", "ZTESTGS", "ZTESTNEW", "ZTESTBE", "ZTESTSM", "ZTESTBLANK", "ZTESTDUP",
]


def test_old_format_keeps_eq_be_bz_and_records_series(db_conn):
    result = ingest_bhavcopy_for_date(
        _OLD_ERA_DATE, conn=db_conn, fetch=lambda dt: _OLD_FORMAT_TEXT
    )
    try:
        assert result.status == "inserted"
        assert result.rows == 2  # EQ + BZ kept; ZTESTGS (series GS) filtered out

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT symbol, open, high, low, close, volume, series FROM prices_raw"
                " WHERE date = %s ORDER BY symbol",
                (_OLD_ERA_DATE,),
            )
            rows = cur.fetchall()
        assert rows == [
            ("ZTESTOLD", 100.0, 105.0, 95.0, 102.5, 1000, "EQ"),
            ("ZTESTOLDBZ", 10.0, 10.5, 9.5, 10.0, 5, "BZ"),
        ]
    finally:
        _committed_cleanup(_ALL_TEST_SYMBOLS, _OLD_ERA_DATE)


def test_new_format_keeps_eq_be_bz_drops_sm_and_blank_series(db_conn):
    result = ingest_bhavcopy_for_date(
        _NEW_ERA_DATE, conn=db_conn, fetch=lambda dt: _NEW_FORMAT_TEXT
    )
    try:
        assert result.status == "inserted"
        assert result.rows == 2  # EQ + BE kept; SM and the blank-series row dropped

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT symbol, open, high, low, close, volume, series FROM prices_raw"
                " WHERE date = %s ORDER BY symbol",
                (_NEW_ERA_DATE,),
            )
            rows = [(s, float(o), float(h), float(l), float(c), v, ser) for s, o, h, l, c, v, ser in cur.fetchall()]
        # CLOSE_PRICE (204.50) is the field we adjust on, not LAST_PRICE (204.00)
        assert rows == [
            ("ZTESTBE", 51.0, 52.0, 49.0, 50.5, 300, "BE"),
            ("ZTESTNEW", 201.0, 206.0, 199.0, 204.5, 2000, "EQ"),
        ]
    finally:
        _committed_cleanup(_ALL_TEST_SYMBOLS, _NEW_ERA_DATE)


def test_symbol_in_two_series_on_one_date_rejects_the_date(db_conn):
    # (symbol, date) is the primary key, so a collision would otherwise be
    # dropped silently by ON CONFLICT DO NOTHING. It must fail loudly instead.
    text = _NEW_FORMAT_TEXT + (
        "ZTESTDUP, EQ, 04-Aug-2024, 9.00, 9.00, 9.00, 9.00, 9.00, 9.00, 9.00, 1, 0.01, 1, 1, 1.00\n"
        "ZTESTDUP, BE, 04-Aug-2024, 9.00, 9.00, 9.00, 9.00, 9.00, 9.00, 9.00, 1, 0.01, 1, 1, 1.00\n"
    )
    with pytest.raises(SeriesCollisionError, match="ZTESTDUP"):
        ingest_bhavcopy_for_date(_NEW_ERA_DATE, conn=db_conn, fetch=lambda dt: text)

    with db_conn.cursor() as cur:  # nothing from that file was written
        cur.execute("SELECT count(*) FROM prices_raw WHERE date = %s", (_NEW_ERA_DATE,))
        assert cur.fetchone()[0] == 0


def test_eq_only_date_is_refetched_and_gains_be_without_touching_eq(db_conn):
    # A legacy date (ingested before BE/BZ were kept) holds EQ rows only. It
    # must be re-fetched, must gain the BE row, and the existing EQ row must
    # come through byte-identical -- prices_raw is append-only.
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)"
            " VALUES ('ZTESTNEW', %s, 999, 999, 999, 999, 999, 'EQ')",
            (_NEW_ERA_DATE,),
        )
    calls = []

    def fetch(dt):
        calls.append(dt)
        return _NEW_FORMAT_TEXT

    try:
        result = ingest_bhavcopy_for_date(_NEW_ERA_DATE, conn=db_conn, fetch=fetch)
        assert calls == [_NEW_ERA_DATE]
        assert result.status == "inserted"
        assert result.rows == 1  # only ZTESTBE is new; the EQ row already existed

        with db_conn.cursor() as cur:
            cur.execute(
                "SELECT symbol, close, series FROM prices_raw WHERE date = %s ORDER BY symbol",
                (_NEW_ERA_DATE,),
            )
            rows = [(s, float(c), ser) for s, c, ser in cur.fetchall()]
        assert rows == [("ZTESTBE", 50.5, "BE"), ("ZTESTNEW", 999.0, "EQ")]
    finally:
        _committed_cleanup(_ALL_TEST_SYMBOLS, _NEW_ERA_DATE)


def test_rerun_after_series_ingest_fetches_nothing(db_conn):
    try:
        ingest_bhavcopy_for_date(_NEW_ERA_DATE, conn=db_conn, fetch=lambda dt: _NEW_FORMAT_TEXT)

        def fetch_raises(dt):
            raise AssertionError("fetch must not be called for a fully ingested date")

        again = ingest_bhavcopy_for_date(_NEW_ERA_DATE, conn=db_conn, fetch=fetch_raises)
        assert again.status == "already_present"
    finally:
        _committed_cleanup(_ALL_TEST_SYMBOLS, _NEW_ERA_DATE)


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
        assert result.rows == 2
    finally:
        _committed_cleanup(_ALL_TEST_SYMBOLS, _OLD_ERA_DATE)


def test_unparseable_file_date_raises(db_conn):
    text = _OLD_FORMAT_TEXT.replace("05-JAN-2020", "not-a-date")
    with pytest.raises(ValueError, match="unrecognised bhavcopy date"):
        ingest_bhavcopy_for_date(_OLD_ERA_DATE, conn=db_conn, fetch=lambda dt: text)


def test_already_present_skips_fetch_entirely(db_conn):
    dt = date(2099, 1, 5)

    def fetch_raises(dt):
        raise AssertionError("fetch should not be called when this date already holds BE/BZ rows")

    # A BE/BZ row marks the date as ingested under the all-series rule; an
    # EQ-only date does not (see test_eq_only_date_is_refetched...).
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series) "
            "VALUES ('ZTESTEXIST', %s, 1, 1, 1, 1, 1, 'BE')",
            (dt,),
        )

    result = ingest_bhavcopy_for_date(dt, conn=db_conn, fetch=fetch_raises)
    assert result.status == "already_present"
