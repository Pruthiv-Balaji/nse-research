"""Trendlines from the convex hull of a price window.

The lower hull's vertices are exactly the points a support line can pass through without
any bar in the window breaking it; the upper hull gives resistance. Deterministic, with no
pair selection.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

WINDOW = 252
LOG_SCALE_ABOVE_SESSIONS = 252
MIN_SPAN = 40
MAX_SLOPE = 0.02  # relative price change per session
TOUCH_TOLERANCE = 0.005  # a run of bars within 0.5% of the line is one touch
_COLLINEAR_TOLERANCE = 1e-9  # so rounding cannot split a straight line into segments


@dataclass(frozen=True)
class Trendline:
    kind: str  # "support" | "resistance"
    start: int
    end: int
    start_price: float
    end_price: float
    log_scale: bool
    touches: int

    @property
    def slope(self) -> float:
        """Per session: in log price on a log scale, in rupees of adjusted price otherwise."""
        a, b = self._ends()
        return (b - a) / (self.end - self.start)

    def _ends(self) -> tuple[float, float]:
        if self.log_scale:
            return float(np.log(self.start_price)), float(np.log(self.end_price))
        return self.start_price, self.end_price

    def value_at(self, index: int) -> float:
        """The line's price at `index`, which may lie beyond its end."""
        a, _ = self._ends()
        y = a + self.slope * (index - self.start)
        return float(np.exp(y)) if self.log_scale else float(y)


def _hull(x: np.ndarray, y: np.ndarray, upper: bool) -> list[int]:
    """Monotone chain over points already sorted by x. Collinear middle points are dropped."""
    sign = 1 if upper else -1
    x, y = x.tolist(), y.tolist()  # plain floats: this loop runs once per bar per call
    chain: list[int] = []
    for i in range(len(x)):
        while len(chain) >= 2:
            a, b = chain[-2], chain[-1]
            cross = (x[b] - x[a]) * (y[i] - y[a]) - (y[b] - y[a]) * (x[i] - x[a])
            if sign * cross >= -_COLLINEAR_TOLERANCE:
                chain.pop()
            else:
                break
        chain.append(i)
    return chain


def find_trendlines(
    high: np.ndarray,
    low: np.ndarray,
    as_of: int,
    window: int = WINDOW,
    min_span: int = MIN_SPAN,
    max_slope: float = MAX_SLOPE,
) -> list[Trendline]:
    """Hull segments of the last `window` bars ending at `as_of`, at least `min_span` sessions
    long and no steeper than `max_slope`. Fits on log prices when the window is over a year.
    Reads nothing after `as_of`."""
    high = high[: as_of + 1]
    low = low[: as_of + 1]
    start = max(0, as_of + 1 - window)
    x = np.arange(start, as_of + 1, dtype=float)
    log_scale = len(x) > LOG_SCALE_ABOVE_SESSIONS

    lines = []
    for kind, prices, upper in (("resistance", high[start:], True), ("support", low[start:], False)):
        y = np.log(prices) if log_scale else prices
        vertices = _hull(x, y, upper)
        for a, b in zip(vertices, vertices[1:]):
            span = int(x[b] - x[a])
            if span < min_span:
                continue
            slope = (y[b] - y[a]) / span
            relative = abs(slope) if log_scale else abs(slope) / ((prices[a] + prices[b]) / 2)
            if relative > max_slope:
                continue
            on_line = y[a] + slope * (x[a:b + 1] - x[a])
            fitted = np.exp(on_line) if log_scale else on_line
            near = np.abs(prices[a:b + 1] / fitted - 1) <= TOUCH_TOLERANCE
            touches = int(near[0]) + int(np.sum(near[1:] & ~near[:-1]))  # a run of nearby bars is one touch
            lines.append(
                Trendline(kind, int(x[a]), int(x[b]), float(prices[a]), float(prices[b]), log_scale, touches)
            )
    return lines
