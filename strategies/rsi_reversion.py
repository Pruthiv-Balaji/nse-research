"""RSI mean reversion: buy RSI(14) below 30 while the close is above its 200-day average.

Source: Wilder's RSI oversold reading, filtered by the long-term trend, as fixed in
CLAUDE.md Phase 5. Exit when RSI is above 50 or after 10 sessions.
"""

from __future__ import annotations

from harness.engine import Context, Order
from harness.indicators import rsi, sma

RSI_ENTRY = 30.0
RSI_EXIT = 50.0
TREND_BARS = 200
MAX_SESSIONS = 10


class RsiReversion:
    def __init__(self):
        self._entry: dict[str, object] = {}

    def on_bar(self, ctx: Context) -> list[Order]:
        orders = []
        for symbol in sorted(ctx.eligible | ctx.held):
            bars = ctx.bars(symbol)
            if len(bars) < TREND_BARS or bars.index[-1] != ctx.date:
                continue
            closes = bars["adj_close"]
            if symbol in ctx.held:
                entry = self._entry.setdefault(symbol, ctx.date)
                if len(closes.loc[entry:]) >= MAX_SESSIONS or rsi(closes, ctx.date) > RSI_EXIT:
                    del self._entry[symbol]
                    orders.append(Order(symbol, "sell"))
            elif symbol in ctx.eligible:
                if rsi(closes, ctx.date) < RSI_ENTRY and closes.iloc[-1] > sma(closes, TREND_BARS, ctx.date):
                    orders.append(Order(symbol, "buy"))
        return orders
