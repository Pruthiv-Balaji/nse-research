"""Random-walk series for the Phase 4 gate, and nothing else.

These stay in memory: nothing here touches the database, and the backtest engine refuses
anything not built by load_market_data().
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np


@dataclass(frozen=True)
class SyntheticSeries:
    open: np.ndarray
    high: np.ndarray
    low: np.ndarray
    close: np.ndarray
    volume: np.ndarray


def _build(open_, high, low, close, volume, log_returns, shape_days) -> SyntheticSeries:
    """A path from `close[0]` along `log_returns`. Bar i takes the open, high and low as
    multiples of close, and the volume, from real bar shape_days[i]."""
    path = close[0] * np.exp(np.r_[0.0, np.cumsum(log_returns)])
    return SyntheticSeries(
        open=path * (open_ / close)[shape_days],
        high=path * (high / close)[shape_days],
        low=path * (low / close)[shape_days],
        close=path,
        volume=volume[shape_days],
    )


def bootstrap_series(open_, high, low, close, volume, rng: np.random.Generator) -> SyntheticSeries:
    """Real daily log returns drawn with replacement, each with its own day's bar shape and
    volume. This keeps the distribution of returns and destroys their order."""
    real = np.diff(np.log(close))
    days = rng.integers(0, len(real), len(real))
    shape_days = np.r_[0, days + 1]  # return j happened on bar j + 1
    return _build(open_, high, low, close, volume, real[days], shape_days)


def gbm_series(open_, high, low, close, volume, rng: np.random.Generator) -> SyntheticSeries:
    """Normal log returns with the real series' mean and standard deviation. Bar shapes and
    volumes are drawn from real days, independently of the returns."""
    real = np.diff(np.log(close))
    log_returns = rng.normal(real.mean(), real.std(ddof=1), len(real))
    shape_days = rng.integers(0, len(close), len(close))
    return _build(open_, high, low, close, volume, log_returns, shape_days)
