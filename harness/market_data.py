"""The only way market data reaches the engine: loaded from the database, once per run."""

from __future__ import annotations

from datetime import date

import pandas as pd

from data.adjust import get_adjusted
from data.db import get_connection
from harness.universe import liquidity_mask

# Untouched until Phase 5's final run.
HOLDOUT_START = date(2025, 11, 1)

# Too short to trade or to feed indicators. Budget, outage and full DR sessions are
# full-length days and stay.
_SHORT_SESSION_REASONS = ("muhurat", "dr_drill")

_LOADER_TOKEN = object()


class HoldoutError(ValueError):
    """Something tried to read the final holdout before it was unlocked."""


class MarketData:
    """Loaded bars, one date-indexed frame per symbol. Build with load_market_data()."""

    def __init__(self, bars: dict[str, pd.DataFrame], sessions: pd.Index, end: date, holdout_unlocked: bool, token):
        if token is not _LOADER_TOKEN:
            raise TypeError("market data must come from load_market_data()")
        self.bars = bars
        self.sessions = sessions
        self.end = end
        self.holdout_unlocked = holdout_unlocked
        self.eligible = {symbol: liquidity_mask(frame, sessions) for symbol, frame in bars.items()}


def load_market_data(symbols, end: date, conn=None, unlock_holdout: bool = False) -> MarketData:
    """Load `symbols` up to and including `end`.

    Raises on a date in the holdout unless `unlock_holdout` is passed, on a symbol
    with no bars, and on a symbol whose corporate-action coverage is unverified.
    """
    if end >= HOLDOUT_START and not unlock_holdout:
        raise HoldoutError(f"{end} is in the final holdout, which starts {HOLDOUT_START}")
    owns_conn = conn is None
    conn = conn or get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT DISTINCT date FROM prices_raw
                WHERE date <= %s
                  AND date NOT IN (SELECT date FROM special_sessions WHERE reason = ANY(%s))
                ORDER BY date
                """,
                (end, list(_SHORT_SESSION_REASONS)),
            )
            sessions = pd.Index([r[0] for r in cur.fetchall()])
        bars = {symbol: _load_symbol(symbol, end, sessions, conn) for symbol in symbols}
    finally:
        if owns_conn:
            conn.close()
    return MarketData(bars, sessions, end, unlock_holdout, _LOADER_TOKEN)


def _load_symbol(symbol: str, end: date, sessions: pd.Index, conn) -> pd.DataFrame:
    frame = get_adjusted(symbol, date.min, end, conn=conn)
    if frame.empty:
        raise ValueError(f"{symbol} has no bars up to {end}")
    if not frame["corporate_actions_coverage_verified"].iloc[0]:
        raise ValueError(f"{symbol}: corporate-action coverage is not verified")
    frame = frame.set_index("date")
    frame = frame[frame.index.isin(sessions)]
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = frame[col].astype(float)
    return frame[
        ["open", "high", "low", "close", "volume", "adj_factor", "adj_open", "adj_high", "adj_low", "adj_close", "adj_volume"]
    ]
