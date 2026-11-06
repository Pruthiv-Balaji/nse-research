"""Market regime: Wilder ADX(14) of an equal-weight universe index. Fixed before any run."""

from __future__ import annotations

import numpy as np
import pandas as pd

ADX_PERIOD = 14
TRENDING_AT = 25.0


def adx_series(high: np.ndarray, low: np.ndarray, close: np.ndarray, period: int = ADX_PERIOD) -> np.ndarray:
    """Wilder's ADX. NaN until 2 x period - 1 bars of directional movement exist. Each value
    reads only earlier bars."""
    n = len(close)
    up = np.diff(high)
    down = -np.diff(low)
    plus = np.where((up > down) & (up > 0), up, 0.0)
    minus = np.where((down > up) & (down > 0), down, 0.0)
    true_range = np.maximum.reduce([high[1:] - low[1:], np.abs(high[1:] - close[:-1]), np.abs(low[1:] - close[:-1])])
    adx = np.full(n, np.nan)
    if n <= 2 * period - 1:
        return adx
    smooth_tr, smooth_plus, smooth_minus = true_range[:period].sum(), plus[:period].sum(), minus[:period].sum()
    dx = []
    for i in range(period - 1, n - 1):
        if i >= period:
            smooth_tr += true_range[i] - smooth_tr / period
            smooth_plus += plus[i] - smooth_plus / period
            smooth_minus += minus[i] - smooth_minus / period
        total = smooth_plus + smooth_minus
        dx.append(100 * abs(smooth_plus - smooth_minus) / total if total > 0 else 0.0)
        if len(dx) == period:
            adx[i + 1] = float(np.mean(dx))
        elif len(dx) > period:
            adx[i + 1] = (adx[i] * (period - 1) + dx[-1]) / period
    return adx


def market_regime(bars: dict[str, pd.DataFrame], sessions: pd.Index, eligible: dict[str, pd.Series]) -> pd.Series:
    """Per session, "trending" or "sideways", or None before an ADX exists. Known at that
    session's close, so a session's return takes the previous session's label."""
    relative = {"open": [], "high": [], "low": [], "close": []}
    for symbol, frame in bars.items():
        previous_close = frame["adj_close"].shift(1)
        mask = eligible[symbol].reindex(frame.index, fill_value=False)
        for column, values in relative.items():
            values.append((frame[f"adj_{column}"] / previous_close).where(mask).rename(symbol))
    mean = {c: pd.concat(v, axis=1).reindex(sessions).mean(axis=1, skipna=True).fillna(1.0) for c, v in relative.items()}
    close = mean["close"].cumprod().shift(1, fill_value=1.0) * mean["close"]
    base = close.shift(1, fill_value=1.0)
    adx = adx_series((base * mean["high"]).to_numpy(), (base * mean["low"]).to_numpy(), close.to_numpy())
    labels = np.where(np.isnan(adx), None, np.where(adx >= TRENDING_AT, "trending", "sideways"))
    return pd.Series(labels, index=sessions, dtype=object)
