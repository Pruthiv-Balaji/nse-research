"""Support and resistance levels, by two independent methods. Tolerances are ATR-relative."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from detect.pivots import DEFAULT_K, find_pivots

ATR_PERIOD = 14
LOOKBACK = 252
CLUSTER_TOLERANCE_ATR = 0.5
MIN_TOUCHES = 2
RECENCY_HALF_LIFE = 126
BUCKET_WIDTH_ATR = 0.5
NODE_VOLUME_MULTIPLE = 1.5


@dataclass(frozen=True)
class Level:
    price: float
    touches: int  # pivots in the cluster; bars whose range includes it, for a volume node
    score: float


def atr_series(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = ATR_PERIOD) -> np.ndarray:
    """Wilder's ATR, NaN until `period` true ranges exist. Each value reads only earlier bars."""
    previous = np.r_[close[0], close[:-1]]
    true_range = np.maximum.reduce([high - low, np.abs(high - previous), np.abs(low - previous)])
    atr = np.full(len(close), np.nan)
    if len(close) < period:
        return atr
    atr[period - 1] = true_range[:period].mean()
    for i in range(period, len(close)):
        atr[i] = (atr[i - 1] * (period - 1) + true_range[i]) / period
    return atr


def level_score(volumes: np.ndarray, ages: np.ndarray, median_volume: float) -> float:
    """Sum over a level's pivots of relative volume x 0.5 ^ (sessions since confirmation / half life)."""
    return float(np.sum(volumes / median_volume * 0.5 ** (ages / RECENCY_HALF_LIFE)))


def pivot_cluster_levels(
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    as_of: int,
    lookback: int = LOOKBACK,
    k: int = DEFAULT_K,
) -> list[Level]:
    """Clusters of pivots confirmed in the last `lookback` sessions, within
    CLUSTER_TOLERANCE_ATR x ATR of a neighbour. A cluster of fewer than MIN_TOUCHES pivots
    is not a level. Reads nothing after `as_of`."""
    high, low, close, volume = (a[: as_of + 1] for a in (high, low, close, volume))
    atr = atr_series(high, low, close)[as_of]
    if np.isnan(atr):
        return []
    pivots = [p for p in find_pivots(high, low, as_of, k) if p.confirmed_at > as_of - lookback]
    median_volume = float(np.median(volume[max(0, as_of + 1 - lookback):]))
    tolerance = CLUSTER_TOLERANCE_ATR * atr

    levels = []
    cluster: list = []
    for pivot in sorted(pivots, key=lambda p: p.price) + [None]:
        if pivot is not None and (not cluster or pivot.price - cluster[-1].price <= tolerance):
            cluster.append(pivot)
            continue
        if len(cluster) >= MIN_TOUCHES:
            levels.append(
                Level(
                    price=float(np.mean([p.price for p in cluster])),
                    touches=len(cluster),
                    score=level_score(
                        volume[[p.index for p in cluster]],
                        np.array([as_of - p.confirmed_at for p in cluster]),
                        median_volume,
                    ),
                )
            )
        cluster = [pivot]
    return levels


def volume_profile_levels(
    high: np.ndarray,
    low: np.ndarray,
    close: np.ndarray,
    volume: np.ndarray,
    as_of: int,
    lookback: int = LOOKBACK,
) -> list[Level]:
    """High-volume price buckets over the last `lookback` sessions: buckets BUCKET_WIDTH_ATR x
    ATR wide, each bar's volume in the bucket of its typical price. A node is a local maximum
    above NODE_VOLUME_MULTIPLE x the mean traded bucket. Reads nothing after `as_of`."""
    high, low, close, volume = (a[: as_of + 1] for a in (high, low, close, volume))
    atr = atr_series(high, low, close)[as_of]
    if np.isnan(atr):
        return []
    start = max(0, as_of + 1 - lookback)
    h, l, v = high[start:], low[start:], volume[start:]
    typical = (h + l + close[start:]) / 3
    width = BUCKET_WIDTH_ATR * atr
    bucket = np.floor((typical - typical.min()) / width).astype(int)
    totals = np.bincount(bucket, weights=v)
    floor = NODE_VOLUME_MULTIPLE * totals[totals > 0].mean()

    levels = []
    for b, total in enumerate(totals):
        left = totals[b - 1] if b > 0 else 0.0
        right = totals[b + 1] if b + 1 < len(totals) else 0.0
        if total > floor and total >= left and total >= right:
            price = float(typical.min() + (b + 0.5) * width)
            touches = int(np.sum((l <= price) & (h >= price)))
            levels.append(Level(price=price, touches=touches, score=float(total / totals[totals > 0].mean())))
    return levels
