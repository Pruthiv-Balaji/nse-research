"""Scale-invariant indicators. Callers pass adjusted series (see the price-basis
rule in CLAUDE.md). A date-indexed series is cut at `as_of` before anything reads it.
"""

from __future__ import annotations

import pandas as pd


def n_session_return(closes: pd.Series, n: int, as_of) -> float:
    """Return over the last `n` bars ending at `as_of`."""
    window = closes.loc[:as_of]
    if len(window) <= n:
        raise ValueError(f"{n}-session return as of {as_of} needs {n + 1} bars, have {len(window)}")
    return float(window.iloc[-1] / window.iloc[-1 - n] - 1)


def sma(closes: pd.Series, n: int, as_of) -> float:
    """Simple average of the last `n` closes ending at `as_of`."""
    window = closes.loc[:as_of]
    if len(window) < n:
        raise ValueError(f"{n}-session average as of {as_of} needs {n} bars, have {len(window)}")
    return float(window.iloc[-n:].mean())


def rsi(closes: pd.Series, as_of, period: int = 14) -> float:
    """Wilder's RSI at `as_of`: seeded with a simple mean of the first `period`
    changes, then avg = (avg x (period - 1) + latest) / period."""
    window = closes.loc[:as_of]
    if len(window) <= period:
        raise ValueError(f"RSI({period}) as of {as_of} needs {period + 1} bars, have {len(window)}")
    changes = window.diff().dropna().to_numpy(dtype=float)
    gains = changes.clip(min=0)
    losses = (-changes).clip(min=0)
    avg_gain = gains[:period].mean()
    avg_loss = losses[:period].mean()
    for gain, loss in zip(gains[period:], losses[period:]):
        avg_gain = (avg_gain * (period - 1) + gain) / period
        avg_loss = (avg_loss * (period - 1) + loss) / period
    if avg_gain + avg_loss == 0:
        raise ValueError(f"RSI({period}) as of {as_of} is undefined: no price change in the window")
    return float(100 * avg_gain / (avg_gain + avg_loss))
