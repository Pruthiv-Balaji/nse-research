"""Buy every eligible symbol once and hold to the end.

Source: the Phase 2 trivial strategy in CLAUDE.md, and the buy-and-hold baseline in
Phase 5. There are no parameters. A symbol is bought on the first session it passes the
liquidity filter, and never sold or rebalanced.
"""

from __future__ import annotations

from harness.engine import Context, Order


class BuyAndHold:
    def __init__(self):
        self._ordered: set[str] = set()

    def on_bar(self, ctx: Context) -> list[Order]:
        new = sorted(ctx.eligible - self._ordered)
        self._ordered.update(new)
        return [Order(symbol, "buy") for symbol in new]
