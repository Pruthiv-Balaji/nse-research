"""Moving average crossover: buy when the 50-day crosses above the 200-day, sell on the cross back.

Source: the classic "golden cross" and "death cross", as fixed in CLAUDE.md Phase 5.
"""

from __future__ import annotations

from harness.engine import Context, Order

FAST = 50
SLOW = 200


class MovingAverageCrossover:
    def on_bar(self, ctx: Context) -> list[Order]:
        orders = []
        for symbol in sorted(ctx.eligible | ctx.held):
            bars = ctx.bars(symbol)
            if len(bars) < SLOW + 1 or bars.index[-1] != ctx.date:
                continue
            closes = bars["adj_close"].iloc[-(SLOW + 1) :]
            fast_now, fast_before = closes.iloc[-FAST:].mean(), closes.iloc[-FAST - 1 : -1].mean()
            slow_now, slow_before = closes.iloc[-SLOW:].mean(), closes.iloc[:-1].mean()
            if symbol in ctx.held:
                if fast_now < slow_now and fast_before >= slow_before:
                    orders.append(Order(symbol, "sell"))
            elif symbol in ctx.eligible and fast_now > slow_now and fast_before <= slow_before:
                orders.append(Order(symbol, "buy"))
        return orders
