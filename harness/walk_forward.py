"""The walk-forward windows, fixed before any backtest runs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

import pandas as pd

from harness.engine import MAX_POSITIONS, STARTING_CAPITAL, BacktestResult, Trade, run_backtest
from harness.market_data import HOLDOUT_START, MarketData

_FIRST_YEAR = 2015
_TRAIN_YEARS = 3


@dataclass(frozen=True)
class Window:
    train_start: date
    train_end: date
    test_start: date
    test_end: date


def walk_forward_windows() -> list[Window]:
    """Train on 3 years, test on the next 1, step 1 year, starting 2015. Reported results
    come only from test windows. The last one stops the day before the holdout."""
    last_day = HOLDOUT_START - timedelta(days=1)
    windows = []
    year = _FIRST_YEAR
    while date(year + _TRAIN_YEARS, 1, 1) <= last_day:
        test_year = year + _TRAIN_YEARS
        windows.append(
            Window(
                train_start=date(year, 1, 1),
                train_end=date(test_year - 1, 12, 31),
                test_start=date(test_year, 1, 1),
                test_end=min(date(test_year, 12, 31), last_day),
            )
        )
        year += 1
    return windows


@dataclass
class WalkForwardResult:
    """Test-window results only: chained equity, every trade, and each window's turnover."""

    equity: pd.DataFrame
    trades: list[Trade]
    window_turnover: list[float]
    window_sessions: list[int]
    windows: list[BacktestResult]


def run_walk_forward(
    strategy_factory,
    data: MarketData,
    windows: list[Window] | None = None,
    capital: float = STARTING_CAPITAL,
    max_positions=MAX_POSITIONS,
    costs=None,
) -> WalkForwardResult:
    """Run a fresh strategy over each test window with fresh capital, and chain the returns.
    `max_positions` is a number, or a function of the window's first session."""
    windows = walk_forward_windows() if windows is None else windows
    parts, trades, turnover, sessions, results = [], [], [], [], []
    net_scale = gross_scale = 1.0
    for window in windows:
        slots = max_positions(window.test_start) if callable(max_positions) else max_positions
        result = run_backtest(
            strategy_factory(), data, window.test_start, window.test_end, capital=capital, max_positions=slots, costs=costs
        )
        results.append(result)
        equity = result.equity
        parts.append(
            pd.DataFrame(
                {
                    "net": equity["net"] / capital * net_scale,
                    "gross": equity["gross"] / capital * gross_scale,
                    "invested": equity["invested"],
                }
            )
        )
        net_scale = parts[-1]["net"].iloc[-1]
        gross_scale = parts[-1]["gross"].iloc[-1]
        trades += result.trades
        years = (equity.index[-1] - equity.index[0]).days / 365.25
        traded = sum(t.entry_value + t.exit_value for t in result.trades)
        turnover.append(traded / equity["net"].mean() / years)
        sessions.append(len(equity))
    chained = pd.concat(parts)
    chained["net"] *= capital
    chained["gross"] *= capital
    return WalkForwardResult(chained, trades, turnover, sessions, results)
