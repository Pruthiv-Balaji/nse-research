"""Strategy rules, regime and the walk-forward runner, on hand-built bars."""

from datetime import date, timedelta

import numpy as np
import pandas as pd
import pytest

from harness.indicators import sma
from harness.regime import adx_series, market_regime
from strategies.exits import TrailingStopExit
from strategies.ma_crossover import MovingAverageCrossover
from strategies.random_entry import RandomEntry
from strategies.range_breakout import RangeBreakout
from strategies.rsi_reversion import RsiReversion

_START = date(2020, 1, 1)


def _dates(n):
    return [_START + timedelta(days=i) for i in range(n)]


def _frame(closes, highs=None, lows=None, volume=1000.0):
    closes = np.asarray(closes, dtype=float)
    highs = closes + 0.5 if highs is None else np.asarray(highs, dtype=float)
    lows = closes - 0.5 if lows is None else np.asarray(lows, dtype=float)
    return pd.DataFrame(
        {"adj_open": closes, "adj_high": highs, "adj_low": lows, "adj_close": closes, "adj_volume": volume},
        index=_dates(len(closes)),
    )


class _Ctx:
    """A stand-in Context: bars cut at the session a test asks about."""

    def __init__(self, frames, i, eligible=None, held=()):
        self._frames = frames
        self.date = _dates(10_000)[i]
        self.eligible = frozenset(frames if eligible is None else eligible)
        self.held = frozenset(held)

    def bars(self, symbol):
        return self._frames[symbol].loc[: self.date]


def _sides(orders):
    return sorted((o.symbol, o.side) for o in orders)


# --- moving average crossover ---------------------------------------------------------

def _cross_series():
    """Falls for 200 bars then rises, so SMA50 crosses above SMA200 at a bar found by hand below."""
    return np.r_[np.linspace(200, 100, 200), np.linspace(100, 300, 200)]


def test_sma_by_hand():
    s = pd.Series([1.0, 2.0, 3.0, 4.0], index=_dates(4))
    assert sma(s, 3, _dates(4)[3]) == pytest.approx(3.0)  # (2 + 3 + 4) / 3
    assert sma(s, 3, _dates(4)[2]) == pytest.approx(2.0)  # cut at as_of: (1 + 2 + 3) / 3
    with pytest.raises(ValueError, match="needs 3 bars, have 2"):
        sma(s, 3, _dates(4)[1])


def test_crossover_buys_only_on_the_day_of_the_cross():
    closes = _cross_series()
    s = pd.Series(closes)
    fifty, two_hundred = s.rolling(50).mean(), s.rolling(200).mean()
    cross = [i for i in range(200, len(s)) if fifty[i] > two_hundred[i] and fifty[i - 1] <= two_hundred[i - 1]]
    assert len(cross) == 1
    frames = {"A": _frame(closes)}
    strategy = MovingAverageCrossover()
    assert strategy.on_bar(_Ctx(frames, cross[0] - 1)) == []
    assert _sides(strategy.on_bar(_Ctx(frames, cross[0]))) == [("A", "buy")]


def test_crossover_needs_200_bars():
    assert MovingAverageCrossover().on_bar(_Ctx({"A": _frame(np.arange(100.0, 300.0))}, 198)) == []


def test_crossover_sells_on_the_cross_back_down_and_holds_otherwise():
    # Rising then falling: SMA50 is above SMA200 until the fall drags it under.
    closes = np.r_[np.linspace(100, 300, 300), np.linspace(300, 100, 200)]
    s = pd.Series(closes)
    fifty, two_hundred = s.rolling(50).mean(), s.rolling(200).mean()
    down = [i for i in range(201, len(s)) if fifty[i] < two_hundred[i] and fifty[i - 1] >= two_hundred[i - 1]]
    assert len(down) == 1
    frames = {"A": _frame(closes)}
    strategy = MovingAverageCrossover()
    assert strategy.on_bar(_Ctx(frames, down[0] - 1, held=["A"])) == []
    assert _sides(strategy.on_bar(_Ctx(frames, down[0], held=["A"]))) == [("A", "sell")]


# --- trailing stop and session limit --------------------------------------------------

def test_trailing_stop_exits_on_a_close_below_the_highest_close_less_two_atr():
    # Flat range of 1.0 (high - low) gives ATR(14) = 1. Entry on bar 20 at close 100.
    # Highest close since entry 110 at bar 22; stop 110 - 2 x ATR. ATR stays near 1, with the
    # true ranges of the moving bars lifting it: by hand it stays below 2.5, so a close of 104
    # (6 under the high) is well through the stop and a close of 109.5 is not.
    closes = np.r_[np.full(21, 100.0), 105.0, 110.0, 109.5, 104.0]
    frames = {"A": _frame(closes)}
    exits = TrailingStopExit(atr_multiple=2.0, max_sessions=40)
    exits.opened("A", _dates(30)[20])
    assert exits.should_exit(frames["A"].iloc[:24], "A") is False  # close 109.5
    assert exits.should_exit(frames["A"].iloc[:25], "A") is True  # close 104


def test_session_limit_counts_bars_since_entry_including_the_entry_bar():
    frames = {"A": _frame(np.full(60, 100.0))}
    exits = TrailingStopExit(atr_multiple=2.0, max_sessions=30)
    exits.opened("A", _dates(60)[20])
    # Entry bar 20 is session 1, so bar 48 is session 29 and bar 49 is session 30.
    assert exits.should_exit(frames["A"].iloc[:49], "A") is False
    assert exits.should_exit(frames["A"].iloc[:50], "A") is True


# --- range breakout -------------------------------------------------------------------

def _range_series():
    """Wide ranges for 130 bars, then 25 narrow bars at 100, so the 20-day range is well below
    its 120-day median. Bar 155 closes above the narrow range's high."""
    wide = 100 + 20 * np.sin(np.arange(130) / 3.0)
    narrow = np.full(25, 100.0)
    return np.r_[wide, narrow, 105.0]


def test_range_breakout_buys_a_close_above_the_20_day_high_after_compression():
    frames = {"A": _frame(_range_series())}
    strategy = RangeBreakout()
    assert strategy.on_bar(_Ctx(frames, 154)) == []  # compressed, no breakout yet
    assert _sides(strategy.on_bar(_Ctx(frames, 155))) == [("A", "buy")]


def test_range_breakout_ignores_a_breakout_without_compression():
    # All wide swings: the last 20-day range is not below its median, so a new high is no signal.
    closes = np.r_[100 + 20 * np.sin(np.arange(155) / 3.0), 150.0]
    assert RangeBreakout().on_bar(_Ctx({"A": _frame(closes)}, 155)) == []


def test_range_breakout_exits_at_the_session_limit():
    frames = {"A": _frame(np.r_[_range_series(), np.full(40, 105.0)])}
    strategy = RangeBreakout()
    # Filled at bar 156, session 1. Flat afterwards so no stop. Session 30 is bar 185.
    assert _sides(strategy.on_bar(_Ctx(frames, 155))) == [("A", "buy")]
    assert strategy.on_bar(_Ctx(frames, 156, held=["A"])) == []
    assert strategy.on_bar(_Ctx(frames, 184, held=["A"])) == []
    assert _sides(strategy.on_bar(_Ctx(frames, 185, held=["A"]))) == [("A", "sell")]


# --- RSI mean reversion ---------------------------------------------------------------

def _rsi_series():
    """200 bars rising 0.5 a bar from 100 to 199.5, then four falls of 2 and a run of falls of
    1. RSI is low after the falls but close stays above its 200-day average."""
    return np.r_[100 + 0.5 * np.arange(200), 199.5 - 3 * np.arange(1, 16)]


def test_rsi_reversion_buys_when_oversold_above_the_200_day_average():
    closes = _rsi_series()
    frames = {"A": _frame(closes)}
    strategy = RsiReversion()
    # After 200 gains of 0.5, the Wilder averages decay. First find the signal by hand-checked RSI.
    from harness.indicators import rsi

    series = pd.Series(closes, index=_dates(len(closes)))
    first = next(i for i in range(200, len(closes)) if rsi(series, _dates(len(closes))[i]) < 30)
    assert closes[first] > closes[first - 199 : first + 1].mean()
    assert strategy.on_bar(_Ctx(frames, first - 1)) == []
    assert _sides(strategy.on_bar(_Ctx(frames, first))) == [("A", "buy")]


def test_rsi_reversion_ignores_oversold_below_the_200_day_average():
    closes = np.linspace(300, 100, 260)  # falling: RSI is 0, but close is under its average
    assert RsiReversion().on_bar(_Ctx({"A": _frame(closes)}, 259)) == []


def test_rsi_reversion_exits_above_50_or_after_ten_sessions():
    closes = np.r_[_rsi_series(), np.full(5, 154.5)]
    frames = {"A": _frame(closes)}
    strategy = RsiReversion()
    strategy.on_bar(_Ctx(frames, 205))
    # Held from bar 206, no recovery in RSI on flat closes: the 10-session limit is bar 215.
    assert strategy.on_bar(_Ctx(frames, 206, held=["A"])) == []
    assert strategy.on_bar(_Ctx(frames, 214, held=["A"])) == []
    assert _sides(strategy.on_bar(_Ctx(frames, 215, held=["A"]))) == [("A", "sell")]


def test_rsi_reversion_exits_when_rsi_recovers():
    # Falls then a sharp rise: RSI goes above 50 quickly, before 10 sessions.
    closes = np.r_[_rsi_series()[:206], 160.0, 190.0, 220.0]
    frames = {"A": _frame(closes)}
    strategy = RsiReversion()
    strategy.on_bar(_Ctx(frames, 205))
    strategy.on_bar(_Ctx(frames, 206, held=["A"]))
    orders = strategy.on_bar(_Ctx(frames, 208, held=["A"]))
    assert _sides(orders) == [("A", "sell")]


# --- random entry ---------------------------------------------------------------------

def test_random_entry_follows_its_schedule_and_is_reproducible():
    frames = {s: _frame(np.full(10, 100.0)) for s in ("A", "B", "C")}
    schedule = {_dates(10)[2]: [3], _dates(10)[5]: [2]}

    def run(seed):
        strategy = RandomEntry(schedule, np.random.default_rng(seed))
        out = []
        held = []
        for i in range(10):
            orders = strategy.on_bar(_Ctx(frames, i, held=held))
            for o in orders:
                out.append((i, o.symbol, o.side))
                if o.side == "sell":
                    held.remove(o.symbol)
            held += [o.symbol for o in orders if o.side == "buy"]
        return out

    a = run(1)
    assert a == run(1)
    buys = [x for x in a if x[2] == "buy"]
    sells = [x for x in a if x[2] == "sell"]
    assert [b[0] for b in buys] == [2, 5]
    # A 3-session hold signalled at 2 fills at 3 (session 1) and sells at bar 5 (session 3).
    # A 2-session hold signalled at 5 fills at 6 and sells at bar 7.
    assert [s[0] for s in sells] == [5, 7]


def test_random_entry_only_picks_eligible_symbols():
    frames = {s: _frame(np.full(5, 100.0)) for s in ("A", "B")}
    strategy = RandomEntry({_dates(5)[1]: [1]}, np.random.default_rng(1))
    assert _sides(strategy.on_bar(_Ctx(frames, 1, eligible=["B"]))) == [("B", "buy")]


# --- regime ---------------------------------------------------------------------------

def test_adx_matches_wilder_by_hand():
    # Period 2. Bars: high 10, 12, 14, 13; low 8, 10, 11, 10; close 9, 11, 13, 12.
    # +DM: 2, 2, 0. -DM: 0, 0, 1. TR: max(2, 3, 1) = 3; max(3, 3, 0) = 3; max(3, 0, 3) = 3.
    # Smoothed over 2: TR 6, +DM 4, -DM 0 at bar 2; DX = |4 - 0| / (4 + 0) x 100 = 100.
    # Bar 3: TR 6 - 3 + 3 = 6; +DM 4 - 2 + 0 = 2; -DM 0 - 0 + 1 = 1.
    # +DI 33.33, -DI 16.67, DX = 16.67 / 50 x 100 = 33.33. ADX (first at bar 3) = (100 + 33.33) / 2 = 66.67
    high = np.array([10.0, 12, 14, 13])
    low = np.array([8.0, 10, 11, 10])
    close = np.array([9.0, 11, 13, 12])
    adx = adx_series(high, low, close, period=2)
    assert np.isnan(adx[2])
    assert adx[3] == pytest.approx(200 / 3, abs=1e-6)


def _market_frames(n, step):
    frames = {}
    for s in ("A", "B"):
        close = 100 * (1 + step) ** np.arange(n)
        frames[s] = pd.DataFrame(
            {"open": close, "high": close * 1.01, "low": close * 0.99, "close": close, "adj_open": close,
             "adj_high": close * 1.01, "adj_low": close * 0.99, "adj_close": close},
            index=_dates(n),
        )
    return frames


def test_a_steady_trend_is_labelled_trending_and_labels_lag_a_session():
    frames = _market_frames(80, 0.02)
    sessions = pd.Index(_dates(80))
    eligible = {s: pd.Series(True, index=sessions) for s in frames}
    regime = market_regime(frames, sessions, eligible)
    assert regime.iloc[-1] == "trending"
    # Too early for an ADX: there is no label, rather than a guess.
    assert regime.iloc[5] is None or pd.isna(regime.iloc[5])


def test_a_flat_market_is_labelled_sideways():
    # Alternating +1% and -1% days have no direction.
    n = 80
    close = 100 * np.cumprod(np.where(np.arange(n) % 2 == 0, 1.01, 1 / 1.01))
    frame = pd.DataFrame(
        {"open": close, "high": close * 1.002, "low": close * 0.998, "close": close, "adj_open": close,
         "adj_high": close * 1.002, "adj_low": close * 0.998, "adj_close": close},
        index=_dates(n),
    )
    sessions = pd.Index(_dates(n))
    assert market_regime({"A": frame}, sessions, {"A": pd.Series(True, index=sessions)}).iloc[-1] == "sideways"
