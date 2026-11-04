"""The fixed test universe and point-in-time eligibility.

Traded value is in rupees, so it uses the raw as-traded close and volume, never the
adjusted columns (see the price-basis rule in CLAUDE.md).
"""

from __future__ import annotations

import pandas as pd

# Current Nifty 50 constituents with verified corporate actions, as of 2026-11-04. This is
# a test universe, not a survivorship-free one. Every report must say so.
UNIVERSE = (
    "ADANIPORTS", "APOLLOHOSP", "ASIANPAINT", "AXISBANK", "BAJAJ-AUTO", "BAJAJFINSV", "BAJFINANCE", "BEL",
    "BSE", "CIPLA", "COALINDIA", "DRREDDY", "EICHERMOT", "ETERNAL", "GRASIM", "HCLTECH", "HDFCBANK", "HDFCLIFE",
    "HINDALCO", "HINDUNILVR", "ICICIBANK", "INDIGO", "INFY", "ITC", "JIOFIN", "JSWSTEEL", "KOTAKBANK", "LT",
    "M&M", "MARUTI", "MAXHEALTH", "NESTLEIND", "NTPC", "ONGC", "POWERGRID", "RELIANCE", "SBILIFE", "SBIN",
    "SHRIRAMFIN", "SUNPHARMA", "TATACONSUM", "TATASTEEL", "TCS", "TECHM", "TITAN", "TRENT", "ULTRACEMCO",
)

LIQUIDITY_LOOKBACK_SESSIONS = 60
MIN_TRADED_FRACTION = 0.90
MIN_MEDIAN_TRADED_VALUE_RUPEES = 50_000_000  # Rs 5 crore


def liquidity_mask(bars: pd.DataFrame, sessions: pd.Index) -> pd.Series:
    """Per session, whether a symbol passes the liquidity filter on that date.

    `bars` is the symbol's date-indexed frame with raw `close` and `volume`; `sessions`
    is the sorted index of all trading dates. Each date reads only the
    LIQUIDITY_LOOKBACK_SESSIONS sessions strictly before it. A session with no bar means
    the stock did not trade, so it counts as zero traded value in the median and is never
    filled from a neighbouring bar. Fewer sessions of history than the lookback means
    not eligible.
    """
    value = (bars["close"].astype(float) * bars["volume"].astype(float)).reindex(sessions)
    traded = value.notna().rolling(LIQUIDITY_LOOKBACK_SESSIONS).sum().shift(1)
    median_value = value.fillna(0.0).rolling(LIQUIDITY_LOOKBACK_SESSIONS).median().shift(1)
    return (traded >= MIN_TRADED_FRACTION * LIQUIDITY_LOOKBACK_SESSIONS) & (
        median_value >= MIN_MEDIAN_TRADED_VALUE_RUPEES
    )
