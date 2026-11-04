"""The price-basis rule: adjusted series for scale-invariant work, raw for rupees."""

from datetime import date, timedelta

import pandas as pd
import pytest

from data.adjust import get_adjusted
from harness.indicators import n_session_return, rsi
from harness.universe import liquidity_mask

_START = date(2099, 1, 1)


def liquidity_eligible(bars, sessions, as_of):
    return bool(liquidity_mask(bars, sessions).loc[as_of])


def _dates(n):
    return [_START + timedelta(days=i) for i in range(n)]


def _load(conn, symbol, closes, volumes=None, split_at=None, split_ratio=2):
    """Store `closes` as if the stock split at index `split_at`: bars before it are
    stored at split_ratio x the price, as they really traded."""
    dates = _dates(len(closes))
    volumes = volumes or [1000] * len(closes)
    with conn.cursor() as cur:
        for i, (d, c, v) in enumerate(zip(dates, closes, volumes)):
            raw = c * split_ratio if split_at is not None and i < split_at else c
            cur.execute(
                """INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, 'EQ')""",
                (symbol, d, raw, raw, raw, raw, v),
            )
        if split_at is not None:
            cur.execute(
                """INSERT INTO corporate_actions (symbol, ex_date, action_type, ratio_from, ratio_to)
                   VALUES (%s, %s, 'split', 1, %s)""",
                (symbol, dates[split_at], split_ratio),
            )
    return get_adjusted(symbol, dates[0], dates[-1], conn=conn).set_index("date")


def test_split_inside_the_window_does_not_change_a_20_day_return(db_conn):
    path = [100 + i for i in range(25)]  # 100, 101, ... 124
    plain = _load(db_conn, "ZTESTPLAIN", path)
    split = _load(db_conn, "ZTESTSPLIT", path, split_at=10)  # 1:2 split at index 10
    as_of = _dates(25)[-1]

    # By hand: 20 sessions back from index 24 is index 4: 124 / 104 - 1 = 0.192307...
    expected = 124 / 104 - 1
    assert n_session_return(plain["adj_close"], 20, as_of) == pytest.approx(expected, abs=1e-12)
    assert n_session_return(split["adj_close"], 20, as_of) == pytest.approx(expected, abs=1e-12)
    # On raw prices the split looks like a crash: 124 / (2 x 104) - 1 = -0.403846...
    assert n_session_return(split["close"].astype(float), 20, as_of) == pytest.approx(124 / 208 - 1, abs=1e-12)


_RSI_PATH = [100, 102, 101, 103, 102, 104, 103, 105, 104, 106, 105, 107, 106, 108, 107]


def test_split_inside_the_window_does_not_change_rsi(db_conn):
    plain = _load(db_conn, "ZTESTPLAIN", _RSI_PATH)
    split = _load(db_conn, "ZTESTSPLIT", _RSI_PATH, split_at=8)
    as_of = _dates(15)[-1]

    # By hand: 14 changes alternate +2, -1. Gains 7 x 2 = 14, losses 7 x 1 = 7.
    # RSI = 100 x 14 / (14 + 7) = 66.6667
    assert rsi(plain["adj_close"], as_of) == pytest.approx(200 / 3, abs=1e-9)
    assert rsi(split["adj_close"], as_of) == pytest.approx(200 / 3, abs=1e-9)
    # On raw prices the first 7 changes double and the split day is 104 - 210 = -106.
    # Gains 4+4+4+4+2+2+2 = 22, losses 2+2+2+106+1+1+1 = 115. RSI = 100 x 22 / 137 = 16.0584
    assert rsi(split["close"].astype(float), as_of) == pytest.approx(2200 / 137, abs=1e-9)


def test_rsi_uses_wilder_smoothing_after_the_seed():
    s = pd.Series(_RSI_PATH + [109], index=_dates(16), dtype=float)
    # By hand: seed avg gain 14/14 = 1, avg loss 7/14 = 0.5. The next change is +2:
    # avg gain (1 x 13 + 2) / 14 = 15/14; avg loss (0.5 x 13 + 0) / 14 = 6.5/14.
    # RSI = 100 x 15 / (15 + 6.5) = 69.7674
    assert rsi(s, _dates(16)[-1]) == pytest.approx(1500 / 21.5, abs=1e-9)


def test_indicators_do_not_read_past_as_of():
    dates = _dates(16)
    s = pd.Series(_RSI_PATH + [100000], index=dates, dtype=float)
    assert rsi(s, dates[14]) == pytest.approx(200 / 3, abs=1e-9)
    assert n_session_return(s, 1, dates[14]) == pytest.approx(107 / 108 - 1, abs=1e-12)


def test_indicators_refuse_too_little_history():
    s = pd.Series([100.0, 101.0], index=_dates(2))
    with pytest.raises(ValueError, match="needs 3 bars, have 2"):
        n_session_return(s, 2, _dates(2)[-1])
    with pytest.raises(ValueError, match="needs 15 bars, have 2"):
        rsi(s, _dates(2)[-1])


def test_rsi_of_a_flat_window_raises():
    s = pd.Series([100.0] * 15, index=_dates(15))
    with pytest.raises(ValueError, match="no price change"):
        rsi(s, _dates(15)[-1])


# --- liquidity filter ----------------------------------------------------------------

_SESSIONS = pd.Index(_dates(61))
_AS_OF = _SESSIONS[60]  # the 60 prior sessions are indexes 0..59


def _frame(closes, volumes, dates=None):
    return pd.DataFrame({"close": closes, "volume": volumes}, index=dates if dates is not None else _SESSIONS[:60])


def test_liquidity_filter_uses_raw_traded_value_across_a_split(db_conn):
    # A 1:10 split at index 45. As traded: Rs 1000 x 60,000 = Rs 6 crore a day before,
    # Rs 100 x 600,000 = Rs 6 crore a day after. So the median is Rs 6 crore: eligible.
    # Adjusted close x raw volume would give Rs 100 x 60,000 = Rs 0.6 crore on 45 of
    # the 60 sessions, a median of Rs 0.6 crore: wrongly ineligible.
    closes = [100] * 60
    volumes = [60_000] * 45 + [600_000] * 15
    df = _load(db_conn, "ZTESTSPLIT", closes, volumes=volumes, split_at=45, split_ratio=10)

    assert liquidity_eligible(df, _SESSIONS, _AS_OF) is True

    wrong = (df["adj_close"] * df["volume"].astype(float)).median()
    assert wrong == pytest.approx(6_000_000.0)  # below the Rs 5 crore (50,000,000) floor


def test_liquidity_filter_threshold_is_five_crore_of_raw_value():
    assert liquidity_eligible(_frame([100.0] * 60, [500_000] * 60), _SESSIONS, _AS_OF) is True  # exactly Rs 5 crore
    assert liquidity_eligible(_frame([100.0] * 60, [499_999] * 60), _SESSIONS, _AS_OF) is False


def test_liquidity_filter_needs_90_percent_of_the_prior_sessions():
    big = 10_000_000
    traded_54 = _frame([100.0] * 54, [big] * 54, dates=_SESSIONS[:54])  # 54 / 60 = 90%
    traded_53 = _frame([100.0] * 53, [big] * 53, dates=_SESSIONS[:53])  # 53 / 60 = 88.3%
    assert liquidity_eligible(traded_54, _SESSIONS, _AS_OF) is True
    assert liquidity_eligible(traded_53, _SESSIONS, _AS_OF) is False


def test_liquidity_filter_counts_a_missing_session_as_zero_value():
    # 55 sessions traded: 28 at Rs 6 crore and 27 at Rs 1 crore, 5 no-trade. Sorted
    # with the zeros: 5 x 0, 27 x 1 cr, 28 x 6 cr. The median of 60 is the mean of the
    # 30th and 31st values, both Rs 1 crore: ineligible. Ignoring the zeros, the median
    # of 55 would be the 28th value, the first at Rs 6 crore: wrongly eligible.
    dates = _SESSIONS[:55]
    volumes = [600_000] * 28 + [100_000] * 27
    assert liquidity_eligible(_frame([100.0] * 55, volumes, dates=dates), _SESSIONS, _AS_OF) is False


def test_liquidity_filter_ignores_the_as_of_session_and_later():
    dates = _SESSIONS[:61]
    volumes = [1_000] * 60 + [10_000_000_000]  # a huge bar on as_of itself
    assert liquidity_eligible(_frame([100.0] * 61, volumes, dates=dates), _SESSIONS, _AS_OF) is False


def test_liquidity_filter_needs_a_full_lookback():
    assert liquidity_eligible(_frame([100.0] * 30, [10_000_000] * 30, dates=_SESSIONS[:30]), _SESSIONS, _SESSIONS[30]) is False
