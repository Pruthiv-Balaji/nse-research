"""Range breakout: after a compressed 20-day range, buy a close above the 20-day high.

Source: volatility contraction followed by breakout, as fixed in CLAUDE.md Phase 5. Exit by
a 2 ATR trailing stop or after 30 sessions.
"""

from __future__ import annotations

from harness.engine import Context, Order
from strategies.exits import TrailingStopExit

RANGE_BARS = 20
MEDIAN_BARS = 120
ATR_MULTIPLE = 2.0
MAX_SESSIONS = 30


class RangeBreakout:
    def __init__(self):
        self._exit = TrailingStopExit(ATR_MULTIPLE, MAX_SESSIONS)

    def on_bar(self, ctx: Context) -> list[Order]:
        orders = []
        for symbol in sorted(ctx.eligible | ctx.held):
            bars = ctx.bars(symbol)
            if bars.empty or bars.index[-1] != ctx.date:
                continue
            if symbol in ctx.held:
                if not self._exit.tracks(symbol):
                    self._exit.opened(symbol, ctx.date)
                if self._exit.should_exit(bars, symbol):
                    self._exit.closed(symbol)
                    orders.append(Order(symbol, "sell"))
            elif symbol in ctx.eligible and self._breaks_out(bars):
                orders.append(Order(symbol, "buy"))
        return orders

    @staticmethod
    def _breaks_out(bars) -> bool:
        if len(bars) < RANGE_BARS + MEDIAN_BARS + 1:
            return False
        tail = bars.iloc[-(RANGE_BARS + MEDIAN_BARS + 1) :]
        before_today = tail.iloc[:-1]
        ranges = (
            before_today["adj_high"].rolling(RANGE_BARS).max() - before_today["adj_low"].rolling(RANGE_BARS).min()
        ).dropna()
        high_20 = before_today["adj_high"].iloc[-RANGE_BARS:].max()
        return bool(ranges.iloc[-1] < ranges.iloc[-MEDIAN_BARS:].median() and tail["adj_close"].iloc[-1] > high_20)
