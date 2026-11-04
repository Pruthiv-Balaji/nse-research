"""Point-in-time eligibility. Traded value is in rupees, so it uses the raw as-traded
close and volume, never the adjusted columns (see the price-basis rule in CLAUDE.md).
"""

from __future__ import annotations

import pandas as pd

LIQUIDITY_LOOKBACK_SESSIONS = 60
MIN_TRADED_FRACTION = 0.90
MIN_MEDIAN_TRADED_VALUE_RUPEES = 50_000_000  # Rs 5 crore


def liquidity_eligible(bars: pd.DataFrame, sessions: pd.Index, as_of) -> bool:
    """Whether a symbol passes the liquidity filter on `as_of`.

    `bars` is the symbol's date-indexed frame with raw `close` and `volume`;
    `sessions` is the sorted index of all trading dates. Only the
    LIQUIDITY_LOOKBACK_SESSIONS sessions strictly before `as_of` are read. A session
    with no bar means the stock did not trade, so it counts as zero traded value
    in the median and is never filled from a neighbouring bar. Fewer sessions of
    history than the lookback means not eligible.
    """
    prior = sessions[sessions < as_of][-LIQUIDITY_LOOKBACK_SESSIONS:]
    if len(prior) < LIQUIDITY_LOOKBACK_SESSIONS:
        return False
    traded = bars.loc[bars.index.intersection(prior)]
    if len(traded) < MIN_TRADED_FRACTION * LIQUIDITY_LOOKBACK_SESSIONS:
        return False
    value = traded["close"].astype(float) * traded["volume"].astype(float)
    return float(value.reindex(prior, fill_value=0.0).median()) >= MIN_MEDIAN_TRADED_VALUE_RUPEES
