"""The walk-forward windows, fixed before any backtest runs."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta

from harness.market_data import HOLDOUT_START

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
