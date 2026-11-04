"""Unit tests for data/adjust.py using synthetic, hand-verified fixtures.

These check the adjustment arithmetic itself, not real NSE data. Phase 1's
done-condition ("verified by hand against public records") is a separate
manual check to run once the bhavcopy + corporate-actions ingest (Tasks 5/6)
have populated real symbols -- it can't be satisfied with fabricated
"real-looking" numbers here.
"""

from datetime import date

import pytest

from data.adjust import get_adjusted


def _insert_prices(conn, symbol, rows, series="EQ"):
    with conn.cursor() as cur:
        for d, o, h, l, c, v in rows:
            cur.execute(
                """
                INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (symbol, d, o, h, l, c, v, series),
            )


def _insert_action(conn, symbol, ex_date, action_type, ratio_from=None, ratio_to=None, dividend_amount=None):
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO corporate_actions
                (symbol, ex_date, action_type, ratio_from, ratio_to, dividend_amount)
            VALUES (%s, %s, %s, %s, %s, %s)
            """,
            (symbol, ex_date, action_type, ratio_from, ratio_to, dividend_amount),
        )


def _insert_symbol(conn, symbol, corporate_actions_checked_at=None):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO symbols (symbol, corporate_actions_checked_at) VALUES (%s, %s)",
            (symbol, corporate_actions_checked_at),
        )


def test_adjusted_bars_carry_their_series(db_conn):
    # A stock can move EQ -> BE over time; the harness filters on series, so
    # get_adjusted must expose it per bar.
    _insert_prices(db_conn, "TESTSERIES", [(date(2024, 1, 5), 10, 11, 9, 10, 100)], series="EQ")
    _insert_prices(db_conn, "TESTSERIES", [(date(2024, 1, 8), 10, 11, 9, 10, 100)], series="BE")
    out = get_adjusted("TESTSERIES", date(2024, 1, 1), date(2024, 1, 31), conn=db_conn)
    assert list(out["series"]) == ["EQ", "BE"]


def test_bonus_halves_pre_ex_date_prices(db_conn):
    symbol = "TESTBONUS"
    _insert_prices(
        db_conn,
        symbol,
        [
            (date(2024, 1, 5), 200, 205, 195, 200, 1000),
            (date(2024, 1, 15), 100, 105, 95, 100, 2000),
        ],
    )
    # 1:1 bonus: 1 old share -> 2 shares total
    _insert_action(db_conn, symbol, date(2024, 1, 10), "bonus", ratio_from=1, ratio_to=2)

    df = get_adjusted(symbol, date(2024, 1, 1), date(2024, 1, 31), conn=db_conn)
    before = df[df["date"] == date(2024, 1, 5)].iloc[0]
    after = df[df["date"] == date(2024, 1, 15)].iloc[0]

    assert before["adj_factor"] == pytest.approx(0.5)
    assert before["adj_close"] == pytest.approx(100.0)
    assert after["adj_factor"] == pytest.approx(1.0)
    assert after["adj_close"] == pytest.approx(100.0)


def test_split_scales_volume_opposite_to_price(db_conn):
    symbol = "TESTVOL"
    _insert_prices(
        db_conn,
        symbol,
        [
            (date(2024, 1, 5), 1000, 1000, 1000, 1000, 600),
            (date(2024, 1, 15), 100, 100, 100, 100, 7000),
        ],
    )
    _insert_action(db_conn, symbol, date(2024, 1, 10), "split", ratio_from=1, ratio_to=10)

    df = get_adjusted(symbol, date(2024, 1, 1), date(2024, 1, 31), conn=db_conn)
    # By hand: pre-split 600 shares / (1/10) = 6000 post-split-equivalent shares;
    # the ex-date bar's 7000 is untouched, and raw volume stays as traded.
    assert list(df["adj_volume"]) == [pytest.approx(6000.0), pytest.approx(7000.0)]
    assert list(df["volume"]) == [600, 7000]
    # Rupee value is the same either way: 1000 x 600 = 100 x 6000 = 600,000.
    assert float(df.loc[0, "close"]) * df.loc[0, "volume"] == pytest.approx(600000.0)
    assert df.loc[0, "adj_close"] * df.loc[0, "adj_volume"] == pytest.approx(600000.0)


def test_dividend_changes_the_price_scale_but_not_volume(db_conn):
    symbol = "TESTDIVVOL"
    _insert_prices(
        db_conn,
        symbol,
        [
            (date(2024, 3, 1), 100, 100, 100, 100, 400),
            (date(2024, 3, 4), 95, 95, 95, 95, 500),
        ],
    )
    _insert_action(db_conn, symbol, date(2024, 3, 4), "dividend", dividend_amount=5)

    df = get_adjusted(symbol, date(2024, 3, 1), date(2024, 3, 4), conn=db_conn)
    assert df.loc[0, "adj_close"] == pytest.approx(95.0)  # (100 - 5) / 100 x 100
    assert list(df["adj_volume"]) == [400.0, 500.0]


def test_consolidation_scales_pre_ex_date_prices_up(db_conn):
    symbol = "TESTCONSOL"
    _insert_prices(
        db_conn,
        symbol,
        [
            (date(2024, 2, 5), 20, 21, 19, 20, 500),
            (date(2024, 2, 15), 100, 105, 95, 100, 300),
        ],
    )
    # 5:1 consolidation: 5 old shares -> 1 new share
    _insert_action(db_conn, symbol, date(2024, 2, 10), "consolidation", ratio_from=5, ratio_to=1)

    df = get_adjusted(symbol, date(2024, 2, 1), date(2024, 2, 28), conn=db_conn)
    before = df[df["date"] == date(2024, 2, 5)].iloc[0]
    after = df[df["date"] == date(2024, 2, 15)].iloc[0]

    assert before["adj_factor"] == pytest.approx(5.0)
    assert before["adj_close"] == pytest.approx(100.0)
    assert after["adj_factor"] == pytest.approx(1.0)


def test_dividend_applies_total_return_factor(db_conn):
    symbol = "TESTDIV"
    _insert_prices(
        db_conn,
        symbol,
        [
            (date(2024, 3, 1), 100, 101, 99, 100, 400),
            (date(2024, 3, 2), 95, 96, 94, 95, 400),
        ],
    )
    _insert_action(db_conn, symbol, date(2024, 3, 2), "dividend", dividend_amount=5)

    df = get_adjusted(symbol, date(2024, 3, 1), date(2024, 3, 2), conn=db_conn)
    before = df[df["date"] == date(2024, 3, 1)].iloc[0]
    on_ex_date = df[df["date"] == date(2024, 3, 2)].iloc[0]

    # factor = (prev_close - dividend) / prev_close = (100 - 5) / 100 = 0.95
    assert before["adj_factor"] == pytest.approx(0.95)
    assert before["adj_close"] == pytest.approx(95.0)
    assert on_ex_date["adj_factor"] == pytest.approx(1.0)


def test_dividend_not_below_the_previous_close_raises(db_conn):
    _insert_prices(db_conn, "TESTBIGDIV", [(date(2024, 3, 1), 4, 4, 4, 4, 400), (date(2024, 3, 4), 4, 4, 4, 4, 400)])
    _insert_action(db_conn, "TESTBIGDIV", date(2024, 3, 4), "dividend", dividend_amount=5)
    with pytest.raises(ValueError, match="dividend 5 is not below the previous close 4.0"):
        get_adjusted("TESTBIGDIV", date(2024, 3, 1), date(2024, 3, 4), conn=db_conn)


def test_dividend_with_no_earlier_close_raises(db_conn):
    _insert_prices(db_conn, "TESTNOPRIOR", [(date(2024, 3, 4), 4, 4, 4, 4, 400)])
    _insert_action(db_conn, "TESTNOPRIOR", date(2024, 3, 4), "dividend", dividend_amount=1)
    with pytest.raises(ValueError, match="no earlier close"):
        get_adjusted("TESTNOPRIOR", date(2024, 3, 4), date(2024, 3, 4), conn=db_conn)


def test_multiple_actions_compound_correctly(db_conn):
    symbol = "TESTMULTI"
    _insert_prices(
        db_conn,
        symbol,
        [
            (date(2024, 3, 1), 1000, 1010, 990, 1000, 100),   # before both actions
            (date(2024, 3, 15), 500, 505, 495, 500, 200),     # after A, before B
            (date(2024, 4, 15), 100, 105, 95, 100, 300),      # after both
        ],
    )
    _insert_action(db_conn, symbol, date(2024, 3, 10), "bonus", ratio_from=1, ratio_to=2)      # factor 0.5
    _insert_action(db_conn, symbol, date(2024, 4, 10), "split", ratio_from=1, ratio_to=5)      # factor 0.2

    df = get_adjusted(symbol, date(2024, 3, 1), date(2024, 4, 30), conn=db_conn)
    d1 = df[df["date"] == date(2024, 3, 1)].iloc[0]
    d2 = df[df["date"] == date(2024, 3, 15)].iloc[0]
    d3 = df[df["date"] == date(2024, 4, 15)].iloc[0]

    assert d1["adj_factor"] == pytest.approx(0.5 * 0.2)
    assert d2["adj_factor"] == pytest.approx(0.2)
    assert d3["adj_factor"] == pytest.approx(1.0)


def test_no_actions_returns_factor_one(db_conn):
    symbol = "TESTPLAIN"
    _insert_prices(db_conn, symbol, [(date(2024, 5, 1), 50, 51, 49, 50, 10)])

    df = get_adjusted(symbol, date(2024, 5, 1), date(2024, 5, 1), conn=db_conn)
    row = df.iloc[0]

    assert row["adj_factor"] == pytest.approx(1.0)
    assert row["adj_close"] == pytest.approx(50.0)
    assert row["adj_volume"] == pytest.approx(10.0)


def test_empty_range_returns_empty_frame_with_expected_columns(db_conn):
    df = get_adjusted("NOSUCHSYMBOL", date(2024, 1, 1), date(2024, 1, 31), conn=db_conn)
    assert df.empty
    for col in (
        "adj_factor",
        "adj_open",
        "adj_high",
        "adj_low",
        "adj_close",
        "adj_volume",
        "corporate_actions_checked_at",
        "corporate_actions_coverage_verified",
    ):
        assert col in df.columns


def test_coverage_defaults_to_unverified_with_no_symbols_row(db_conn):
    # An empty corporate_actions table must not read as "confirmed no actions" --
    # with no symbols row at all (bulk ingest hasn't touched this symbol yet),
    # coverage must come back unverified.
    symbol = "TESTNOSYMROW"
    _insert_prices(db_conn, symbol, [(date(2024, 5, 1), 50, 51, 49, 50, 10)])

    df = get_adjusted(symbol, date(2024, 5, 1), date(2024, 5, 1), conn=db_conn)
    row = df.iloc[0]

    assert row["corporate_actions_checked_at"] is None
    assert row["corporate_actions_coverage_verified"] == False  # noqa: E712


def test_coverage_defaults_to_unverified_with_symbols_row_present(db_conn):
    # Same as above but with a symbols row that just hasn't been checked yet
    # (corporate_actions_checked_at left NULL) -- still must read as unverified.
    symbol = "TESTUNCHECKED"
    _insert_symbol(db_conn, symbol, corporate_actions_checked_at=None)
    _insert_prices(db_conn, symbol, [(date(2024, 5, 1), 50, 51, 49, 50, 10)])

    df = get_adjusted(symbol, date(2024, 5, 1), date(2024, 5, 1), conn=db_conn)
    row = df.iloc[0]

    assert row["corporate_actions_checked_at"] is None
    assert row["corporate_actions_coverage_verified"] == False  # noqa: E712


def test_coverage_verified_when_symbol_has_been_checked(db_conn):
    symbol = "TESTCHECKED"
    checked_at = date(2024, 6, 1)
    _insert_symbol(db_conn, symbol, corporate_actions_checked_at=checked_at)
    _insert_prices(db_conn, symbol, [(date(2024, 5, 1), 50, 51, 49, 50, 10)])

    df = get_adjusted(symbol, date(2024, 5, 1), date(2024, 5, 1), conn=db_conn)
    row = df.iloc[0]

    assert row["corporate_actions_checked_at"] == checked_at
    assert row["corporate_actions_coverage_verified"] == True  # noqa: E712
