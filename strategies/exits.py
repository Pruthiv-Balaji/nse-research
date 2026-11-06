"""Trailing-stop and session-limit exit, shared by the breakout strategies."""

from __future__ import annotations

from detect.levels import atr_series


class TrailingStopExit:
    """Exit on a close below the highest close since entry less atr_multiple x today's ATR(14),
    or when the bars since entry, including the entry bar, reach max_sessions."""

    def __init__(self, atr_multiple: float, max_sessions: int):
        self.atr_multiple = atr_multiple
        self.max_sessions = max_sessions
        self._entry: dict[str, object] = {}

    def opened(self, symbol: str, entry_date) -> None:
        self._entry[symbol] = entry_date

    def closed(self, symbol: str) -> None:
        self._entry.pop(symbol, None)

    def tracks(self, symbol: str) -> bool:
        return symbol in self._entry

    def should_exit(self, bars, symbol: str) -> bool:
        """`bars` are the symbol's adjusted bars up to today, today included."""
        since_entry = bars.loc[self._entry[symbol] :]
        if len(since_entry) >= self.max_sessions:
            return True
        atr = atr_series(bars["adj_high"].to_numpy(), bars["adj_low"].to_numpy(), bars["adj_close"].to_numpy())[-1]
        return bool(since_entry["adj_close"].iloc[-1] < since_entry["adj_close"].max() - self.atr_multiple * atr)
