"""Tests for data/ingest_symbols.py, using injected fetchers (no network).

ingest_symbols() commits only when it opens its own connection, so these
tests pass a connection and let the fixture roll everything back.
"""

from datetime import date

import pytest

from data.ingest_symbols import (
    _fetch_csv,
    _parse_equity_list,
    ingest_symbols,
)

_EQUITY_LIST = (
    "SYMBOL,NAME OF COMPANY, SERIES, DATE OF LISTING, PAID UP VALUE, MARKET LOT, ISIN NUMBER, FACE VALUE\n"
    "ZTESTBANK,Z Test Bank Limited,EQ,06-OCT-2008,5,1,INE000Z00001,5\n"
    "ZTESTAUTO,Z Test Auto Limited,EQ,03-MAY-1995,10,1,INE000Z00002,10\n"
    "ZTESTPLAIN,Z Test Unclassified Limited,EQ,19-SEP-2019,1,1,INE000Z00003,1\n"
)

_INDEX_CSV = {
    # ZTESTBANK is in both bank and finance; bank comes first in the fixed
    # order, so it must win.
    "bank": (
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "Z Test Bank Limited,Financial Services,ZTESTBANK,EQ,INE000Z00001\n"
    ),
    "finance": (
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "Z Test Bank Limited,Financial Services,ZTESTBANK,EQ,INE000Z00001\n"
    ),
    "auto": (
        "Company Name,Industry,Symbol,Series,ISIN Code\n"
        "Z Test Auto Limited,Automobile and Auto Components,ZTESTAUTO,EQ,INE000Z00002\n"
    ),
}


def _fetch_index(slug):
    return _INDEX_CSV.get(slug, "Company Name,Industry,Symbol,Series,ISIN Code\n")


def _run(conn, classified_at=date(2026, 8, 1)):
    return ingest_symbols(
        conn=conn,
        fetch_equity_list=lambda: _EQUITY_LIST,
        fetch_index=_fetch_index,
        classified_at=classified_at,
    )


def _row(conn, symbol):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT name, isin, listing_date, sector, industry, sector_source_index,"
            " sector_classified_at, corporate_actions_checked_at, is_active"
            " FROM symbols WHERE symbol = %s",
            (symbol,),
        )
        return cur.fetchone()


def test_listed_symbols_are_inserted_active(db_conn):
    _run(db_conn)
    name, isin, listing_date, _, _, _, _, _, is_active = _row(db_conn, "ZTESTBANK")
    assert name == "Z Test Bank Limited"
    assert isin == "INE000Z00001"
    assert listing_date == date(2008, 10, 6)
    assert is_active is True


def test_sector_applied_from_index_with_first_match_winning(db_conn):
    _run(db_conn)
    _, _, _, sector, industry, source_index, classified_at, _, _ = _row(db_conn, "ZTESTBANK")
    # present in both bank and finance; bank is earlier in _SECTORAL_INDICES
    assert sector == "Bank"
    assert source_index == "NIFTY BANK"
    assert industry == "Financial Services"
    assert classified_at == date(2026, 8, 1)


def test_symbol_outside_every_index_keeps_null_sector(db_conn):
    _run(db_conn)
    _, _, _, sector, industry, source_index, classified_at, _, is_active = _row(db_conn, "ZTESTPLAIN")
    # Partial coverage is by design; unclassified must stay visibly NULL.
    assert sector is None
    assert industry is None
    assert source_index is None
    assert classified_at is None
    assert is_active is True


def test_corporate_action_coverage_is_never_marked_verified(db_conn):
    _run(db_conn)
    for symbol in ("ZTESTBANK", "ZTESTAUTO", "ZTESTPLAIN"):
        assert _row(db_conn, symbol)[7] is None


def test_symbol_with_history_but_absent_from_equity_list_is_marked_delisted(db_conn):
    # Dropping delisted names is the survivorship-bias trap; they must persist
    # with is_active = false and keep their price history.
    _make_sessions(db_conn)  # later sessions, so the 2019 bar is not recent
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)"
            " VALUES ('ZTESTGONE', %s, 1, 1, 1, 1, 1, 'EQ')",
            (date(2019, 5, 1),),
        )

    _run(db_conn)

    assert _row(db_conn, "ZTESTGONE")[8] is False
    with db_conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM prices_raw WHERE symbol = 'ZTESTGONE'")
        assert cur.fetchone()[0] == 1


# Ten synthetic sessions, the only ones in the test database apart from the
# older bars individual tests add. The gaps are deliberately
# irregular: the activity window counts distinct session dates, not calendar
# days, and the 5-sessions-old date below is 19 calendar days before the last.
_SESSIONS = [
    date(2099, 1, 2), date(2099, 1, 3), date(2099, 1, 4), date(2099, 1, 15),
    date(2099, 1, 16), date(2099, 1, 17), date(2099, 1, 25), date(2099, 1, 28),
    date(2099, 1, 29), date(2099, 2, 4),
]


def _bar(conn, symbol, dt):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)"
            " VALUES (%s, %s, 1, 1, 1, 1, 1, 'EQ')",
            (symbol, dt),
        )


def _make_sessions(conn):
    for dt in _SESSIONS:
        _bar(conn, "ZTESTCAL", dt)


def test_off_list_symbol_trading_on_latest_session_is_active(db_conn):
    # ETFs trade in the EQ series but are absent from EQUITY_L.csv; they are
    # still trading and must not be labelled delisted.
    _make_sessions(db_conn)
    _bar(db_conn, "ZTESTETF", _SESSIONS[-1])
    _run(db_conn)
    assert _row(db_conn, "ZTESTETF")[8] is True


def test_bar_exactly_five_sessions_old_is_active(db_conn):
    _make_sessions(db_conn)
    _bar(db_conn, "ZTESTAGE5", _SESSIONS[-1 - 5])
    _run(db_conn)
    assert _row(db_conn, "ZTESTAGE5")[8] is True


def test_bar_six_sessions_old_is_inactive(db_conn):
    _make_sessions(db_conn)
    _bar(db_conn, "ZTESTAGE6", _SESSIONS[-1 - 6])
    _run(db_conn)
    assert _row(db_conn, "ZTESTAGE6")[8] is False


def test_symbol_that_stopped_trading_flips_from_active_to_inactive(db_conn):
    # A symbol active on an earlier run must go inactive once it is off the
    # equity list and has no recent bars; nothing else ever clears the flag.
    _make_sessions(db_conn)
    _bar(db_conn, "ZTESTSTALE", date(2019, 5, 1))
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO symbols (symbol, is_active) VALUES ('ZTESTSTALE', true)")
    _run(db_conn)
    assert _row(db_conn, "ZTESTSTALE")[8] is False


def test_listed_symbol_with_no_bars_stays_active(db_conn):
    _make_sessions(db_conn)
    _run(db_conn)
    assert _row(db_conn, "ZTESTPLAIN")[8] is True


def test_rerun_is_idempotent(db_conn):
    # The fixture lists 3 symbols, 2 of them in a sectoral index, all active.
    expected = {"listed": 3, "classified": 2, "unlisted_added": 0, "total": 3, "active": 3}
    assert _run(db_conn) == expected
    assert _run(db_conn) == expected


def test_rerun_preserves_corporate_actions_checked_at(db_conn):
    _run(db_conn)
    with db_conn.cursor() as cur:
        cur.execute(
            "UPDATE symbols SET corporate_actions_checked_at = %s WHERE symbol = 'ZTESTBANK'",
            (date(2026, 11, 4),),
        )
    _run(db_conn)
    assert _row(db_conn, "ZTESTBANK")[7] == date(2026, 11, 4)


def test_relisted_symbol_flips_back_to_active(db_conn):
    with db_conn.cursor() as cur:
        cur.execute(
            "INSERT INTO symbols (symbol, is_active) VALUES ('ZTESTBANK', false)"
        )
    _run(db_conn)
    assert _row(db_conn, "ZTESTBANK")[8] is True


def test_html_error_page_is_rejected_not_parsed(monkeypatch):
    # niftyindices.com answers a wrong path with HTTP 200 and an HTML page.
    # Parsing that as CSV would silently produce garbage sector rows.
    class FakeResponse:
        status_code = 200
        text = "<!DOCTYPE html>\n<html><head></head><body>Not found</body></html>"

        def raise_for_status(self):
            return None

    monkeypatch.setattr("data.ingest_symbols.requests.get", lambda *a, **k: FakeResponse())
    monkeypatch.setattr("data.ingest_symbols.time.sleep", lambda *a, **k: None)

    with pytest.raises(RuntimeError, match="failed to fetch"):
        _fetch_csv("https://example.invalid/whatever.csv", attempts=2)


def test_equity_list_parses_listing_date():
    df = _parse_equity_list(_EQUITY_LIST)
    assert len(df) == 3
    assert df.iloc[1]["listing_date"] == date(1995, 5, 3)
