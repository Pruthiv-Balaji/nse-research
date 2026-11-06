"""Random-entry baseline: a strategy's trade dates and holding periods, on random symbols.

Source: the baseline in CLAUDE.md Phase 5. If a rule beats this, its symbol and timing
choices added something beyond how long it held.
"""

from __future__ import annotations

import numpy as np

from harness.engine import Context, Order


class RandomEntry:
    def __init__(self, schedule: dict, rng: np.random.Generator):
        """`schedule` maps a session to the holding periods, in sessions, to start on it."""
        self._schedule = schedule
        self._rng = rng
        self._queued: list[tuple[str, int]] = []
        self._held: dict[str, tuple[object, int]] = {}

    def on_bar(self, ctx: Context) -> list[Order]:
        orders = []
        for symbol, sessions in self._queued:
            if symbol in ctx.held:
                self._held[symbol] = (ctx.date, sessions)
        self._queued = []

        for symbol in sorted(ctx.held):
            if symbol not in self._held:
                continue
            bars = ctx.bars(symbol)
            if bars.index[-1] != ctx.date:
                continue
            entry, sessions = self._held[symbol]
            if len(bars.loc[entry:]) >= sessions:
                del self._held[symbol]
                orders.append(Order(symbol, "sell"))

        for sessions in self._schedule.get(ctx.date, []):
            free = sorted(s for s in ctx.eligible - ctx.held if s not in {q[0] for q in self._queued})
            if not free:
                continue
            symbol = str(self._rng.choice(free))
            self._queued.append((symbol, int(sessions)))
            orders.append(Order(symbol, "buy"))
        return orders
