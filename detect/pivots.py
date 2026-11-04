"""Swing highs and lows. Pure functions over adjusted price arrays."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
from numpy.lib.stride_tricks import sliding_window_view

DEFAULT_K = 5


@dataclass(frozen=True)
class Pivot:
    kind: str  # "high" | "low"
    index: int
    price: float
    confirmed_at: int  # index + k: the first bar on which this pivot is knowable


def find_pivots(high: np.ndarray, low: np.ndarray, as_of: int, k: int = DEFAULT_K) -> list[Pivot]:
    """Pivots confirmed by `as_of`, in index order, reading nothing after it.

    high[i] is a swing high if it is the maximum over [i-k, i+k]; lows mirror that. On a
    flat top or bottom only the first bar counts, so one turn gives one pivot.
    """
    high = high[: as_of + 1]
    low = low[: as_of + 1]
    width = 2 * k + 1
    if len(high) < width:
        return []
    pivots = []
    for kind, windows, best in (
        ("high", sliding_window_view(high, width), lambda w: w.argmax(axis=1)),
        ("low", sliding_window_view(low, width), lambda w: w.argmin(axis=1)),
    ):
        for offset in np.flatnonzero(best(windows) == k):
            index = int(offset) + k
            price = high[index] if kind == "high" else low[index]
            pivots.append(Pivot(kind, index, float(price), index + k))
    return sorted(pivots, key=lambda p: (p.index, p.kind))
