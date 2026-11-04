"""Tests for data/discontinuities.py -- read-only, run inside rolled-back transactions."""

from datetime import date

import pytest

from data.discontinuities import find_discontinuities, nearest_clean_fraction, write_candidates
from data.ingest_corporate_actions import read_candidates

_SYM = "ZTESTDISC"
_ASOF = date(2099, 12, 31)


def _bars(conn, rows, symbol=_SYM, series="EQ"):
    with conn.cursor() as cur:
        for d, close, volume in rows:
            cur.execute(
                """
                INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (symbol, d, close, close, close, close, volume, series),
            )


def _flat_then(conn, last_date, last_close, last_volume=1000, symbol=_SYM):
    """Six flat sessions at 100 (volume 100 each), then one more bar."""
    rows = [(date(2099, 1, d), 100, 100) for d in range(5, 11)]  # Jan 5..10
    rows.append((last_date, last_close, last_volume))
    _bars(conn, rows, symbol)


def test_bonus_sized_drop_is_found_with_clean_fraction_and_volume(db_conn):
    _flat_then(db_conn, date(2099, 1, 11), 50, last_volume=300)
    df = find_discontinuities(_ASOF, symbols=[_SYM], conn=db_conn)
    assert len(df) == 1
    row = df.iloc[0]
    assert row["date"] == date(2099, 1, 11) and row["prior_close"] == 100 and row["close"] == 50
    assert row["ratio"] == pytest.approx(0.5)
    assert row["nearest_clean_fraction"] == "1/2"
    assert row["volume_vs_5_session_median"] == pytest.approx(3.0)  # 300 / median(100)


def test_consolidation_sized_rise_is_found(db_conn):
    _flat_then(db_conn, date(2099, 1, 11), 500)
    df = find_discontinuities(_ASOF, symbols=[_SYM], conn=db_conn)
    assert df.iloc[0]["nearest_clean_fraction"] == "5/1"


def test_moves_inside_the_band_are_not_found(db_conn):
    # -20% and +25% are exactly the band edges: circuit-limit moves, not actions
    _bars(db_conn, [(date(2099, 1, 5), 100, 10), (date(2099, 1, 6), 80, 10), (date(2099, 1, 7), 100, 10)])
    assert find_discontinuities(_ASOF, symbols=[_SYM], conn=db_conn).empty


def test_prior_close_is_the_last_traded_session_not_the_previous_calendar_one(db_conn):
    # no bars between Jan 6 and Jan 20 (illiquid): the prior close is Jan 6's
    _bars(db_conn, [(date(2099, 1, 5), 100, 10), (date(2099, 1, 6), 90, 10), (date(2099, 1, 20), 40, 10)])
    row = find_discontinuities(_ASOF, symbols=[_SYM], conn=db_conn).iloc[0]
    assert row["prior_close"] == 90 and row["prior_date"] == date(2099, 1, 6)


def test_bars_after_as_of_are_not_read(db_conn):
    _flat_then(db_conn, date(2099, 1, 11), 50)
    assert find_discontinuities(date(2099, 1, 10), symbols=[_SYM], conn=db_conn).empty
    assert list(find_discontinuities(date(2099, 1, 11), symbols=[_SYM], conn=db_conn)["date"]) == [date(2099, 1, 11)]


def test_first_bar_has_no_prior_and_is_not_a_discontinuity(db_conn):
    _bars(db_conn, [(date(2099, 1, 5), 100, 10)])
    assert find_discontinuities(_ASOF, symbols=[_SYM], conn=db_conn).empty


def test_series_change_does_not_hide_the_prior_close(db_conn):
    _bars(db_conn, [(date(2099, 1, 5), 100, 10)], series="BE")
    _bars(db_conn, [(date(2099, 1, 6), 50, 10)], series="EQ")
    df = find_discontinuities(_ASOF, symbols=[_SYM], conn=db_conn)
    assert len(df) == 1
    row = df.iloc[0]
    assert row["prior_date"] == date(2099, 1, 5) and row["prior_close"] == 100
    assert row["close"] == 50 and row["ratio"] == pytest.approx(0.5)


def test_tighter_thresholds_catch_a_small_bonus_the_defaults_miss(db_conn):
    # A 1:10 bonus: 110 -> 100 is a ratio of 10/11 = 0.909, inside the default 0.8 band.
    _bars(db_conn, [(date(2099, 1, 5), 110, 10), (date(2099, 1, 6), 100, 10)])
    assert find_discontinuities(_ASOF, symbols=[_SYM], conn=db_conn).empty
    df = find_discontinuities(_ASOF, symbols=[_SYM], low=0.95, high=1.10, conn=db_conn)
    assert list(df["date"]) == [date(2099, 1, 6)]
    assert df.iloc[0]["ratio"] == pytest.approx(10 / 11, abs=1e-9)


def test_candidate_file_round_trips_into_the_corporate_actions_reader(db_conn, tmp_path):
    _flat_then(db_conn, date(2099, 1, 11), 50, last_volume=300)
    path = tmp_path / "candidates.csv"
    write_candidates(find_discontinuities(_ASOF, symbols=[_SYM], conn=db_conn), path)

    (row,) = read_candidates(path)
    assert (row["symbol"], row["date"], row["prior_date"]) == (_SYM, "2099-01-11", "2099-01-10")
    assert (row["prior_close"], row["close"], row["ratio"]) == ("100.0000", "50.0000", "0.5000")
    assert row["volume_vs_5_session_median"] == "3.0000"  # 300 / median(100)
    for empty in ("action_type", "ratio_from", "ratio_to", "source_url", "confirmed", "note"):
        assert row[empty] == ""


def test_nearest_clean_fraction():
    assert nearest_clean_fraction(0.497) == "1/2"
    assert nearest_clean_fraction(0.221) == "2/9"
    assert nearest_clean_fraction(0.2) == "1/5"
    assert nearest_clean_fraction(3.0) == "3/1"
