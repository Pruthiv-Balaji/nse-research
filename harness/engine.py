"""Daily event loop. Strategies see adjusted bars up to today; rupees use raw prices."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from typing import Protocol

import numpy as np
import pandas as pd

from harness.costs import CostModel
from harness.market_data import HOLDOUT_START, HoldoutError, MarketData

STARTING_CAPITAL = 500_000
MAX_POSITIONS = 10

_STRATEGY_COLUMNS = ["adj_open", "adj_high", "adj_low", "adj_close", "adj_volume"]


class LookAheadError(RuntimeError):
    """A strategy asked for a bar after the current one."""


@dataclass(frozen=True)
class Order:
    symbol: str
    side: str  # "buy" | "sell"


class Strategy(Protocol):
    def on_bar(self, ctx: "Context") -> list[Order]: ...


class Context:
    """What a strategy can see on one session. bars() is cut at today and is a copy."""

    def __init__(self, data: MarketData, today: date, eligible: frozenset[str], held: frozenset[str]):
        self._data = data
        self.date = today
        self.eligible = eligible
        self.held = held

    def bars(self, symbol: str) -> pd.DataFrame:
        frame = self._data.bars[symbol]
        end = frame.index.searchsorted(self.date, side="right")
        return frame.iloc[:end][_STRATEGY_COLUMNS].copy()

    def bar_at(self, symbol: str, when: date) -> pd.Series:
        if when > self.date:
            raise LookAheadError(f"{symbol} {when} is after the current bar {self.date}")
        return self.bars(symbol).loc[when]


@dataclass
class Position:
    symbol: str
    quantity: float
    entry_date: date
    entry_price: float
    entry_value: float
    entry_charges: float
    entry_slippage: float
    last_factor: float
    last_close: float


@dataclass(frozen=True)
class Trade:
    symbol: str
    quantity: float  # at exit, after any share-count change while held
    entry_date: date
    entry_price: float
    entry_value: float
    exit_date: date
    exit_price: float
    exit_value: float
    charges: float
    slippage: float
    gross_pnl: float
    net_pnl: float
    forced_exit: bool


@dataclass
class BacktestResult:
    equity: pd.DataFrame  # net, gross, invested per session
    trades: list[Trade] = field(default_factory=list)
    unfilled_buys: list[tuple[str, date]] = field(default_factory=list)
    ineligible_buys: list[tuple[str, date]] = field(default_factory=list)
    skipped_buys: list[tuple[str, date, str]] = field(default_factory=list)


def run_backtest(
    strategy: Strategy,
    data: MarketData,
    start: date,
    end: date,
    capital: float = STARTING_CAPITAL,
    max_positions: int = MAX_POSITIONS,
    costs: CostModel | None = None,
) -> BacktestResult:
    """Run `strategy` over the sessions in [start, end].

    An order made on one session fills at the next session's open: in raw rupees, worse
    by the slippage, in whole shares sized at equity / max_positions. A buy with no bar on
    its fill session is dropped; a sell waits for the symbol's next bar. Share-count and
    price-factor changes while held scale the quantity by the change in adj_factor, so a
    position keeps its value across an ex-date. Positions still open at the end are sold
    at the last close, with costs. Gross equity is net equity plus all charges and
    slippage paid, on the same trades.
    """
    if not isinstance(data, MarketData):
        raise TypeError("backtests only run on data from load_market_data()")
    if end >= HOLDOUT_START and not data.holdout_unlocked:
        raise HoldoutError(f"{end} is in the final holdout, which starts {HOLDOUT_START}")
    if end > data.end:
        raise ValueError(f"backtest to {end} but data is only loaded to {data.end}")
    costs = costs or CostModel.from_yaml()

    sessions = data.sessions[(data.sessions >= start) & (data.sessions <= end)]
    if len(sessions) == 0:
        raise ValueError(f"no sessions between {start} and {end}")

    result = BacktestResult(equity=pd.DataFrame())
    positions: dict[str, Position] = {}
    pending: list[Order] = []
    cash = float(capital)
    friction = 0.0
    equity_before_open = float(capital)
    rows = []

    for today in sessions:
        for symbol, position in positions.items():
            frame = data.bars[symbol]
            if today in frame.index:
                factor = frame.at[today, "adj_factor"]
                position.quantity *= factor / position.last_factor
                position.last_factor = factor

        still_pending: list[Order] = []
        for order in sorted(pending, key=lambda o: o.side != "sell"):  # sells free the cash first
            frame = data.bars[order.symbol]
            if today not in frame.index:
                if order.side == "sell":
                    still_pending.append(order)
                else:
                    result.unfilled_buys.append((order.symbol, today))
                continue
            open_price = frame.at[today, "open"]
            if order.side == "sell":
                position = positions.pop(order.symbol)
                cash, paid = _close(position, today, open_price, costs, cash, result, forced=False)
                friction += paid
            else:
                cash, paid = _open(
                    order.symbol, today, open_price, frame.at[today, "adj_factor"], frame.at[today, "close"],
                    equity_before_open, max_positions, positions, cash, costs, result,
                )
                friction += paid
        pending = still_pending

        invested = 0.0
        for symbol, position in positions.items():
            frame = data.bars[symbol]
            if today in frame.index:
                position.last_close = frame.at[today, "close"]
            invested += position.quantity * position.last_close
        equity_before_open = cash + invested
        rows.append((today, equity_before_open, equity_before_open + friction, invested))

        eligible = frozenset(s for s, mask in data.eligible.items() if mask.at[today])
        context = Context(data, today, eligible, frozenset(positions))
        for order in strategy.on_bar(context):
            if order.side == "sell" and order.symbol not in positions:
                raise ValueError(f"{today}: sell order for {order.symbol}, which the portfolio does not hold")
            if order.side == "buy" and order.symbol not in eligible:
                result.ineligible_buys.append((order.symbol, today))
                continue
            pending.append(order)

    last = sessions[-1]
    for position in list(positions.values()):
        cash, paid = _close(position, last, position.last_close, costs, cash, result, forced=True)
        friction += paid
    rows[-1] = (last, cash, cash + friction, rows[-1][3])

    result.equity = pd.DataFrame(rows, columns=["date", "net", "gross", "invested"]).set_index("date")
    return result


def _open(symbol, today, open_price, factor, close, equity, max_positions, positions, cash, costs, result):
    if symbol in positions:
        result.skipped_buys.append((symbol, today, "already held"))
        return cash, 0.0
    if len(positions) >= max_positions:
        result.skipped_buys.append((symbol, today, "no free position"))
        return cash, 0.0
    fill = costs.buy_fill_price(open_price)
    quantity = int(np.floor(min(equity / max_positions, cash) / fill))
    while quantity > 0:
        value = round(quantity * fill, 2)
        charges = float(costs.buy_costs(value).total)
        if value + charges <= cash:
            break
        quantity -= 1
    if quantity == 0:
        result.skipped_buys.append((symbol, today, "cannot afford one share"))
        return cash, 0.0
    slippage = quantity * (fill - open_price)
    positions[symbol] = Position(symbol, float(quantity), today, fill, value, charges, slippage, factor, close)
    return cash - value - charges, charges + slippage


def _close(position, today, price, costs, cash, result, forced):
    fill = costs.sell_fill_price(price)
    value = round(position.quantity * fill, 2)
    charges = float(costs.sell_costs(value).total)
    slippage = position.quantity * (price - fill)
    total_charges = position.entry_charges + charges
    total_slippage = position.entry_slippage + slippage
    result.trades.append(
        Trade(
            symbol=position.symbol,
            quantity=position.quantity,
            entry_date=position.entry_date,
            entry_price=position.entry_price,
            entry_value=position.entry_value,
            exit_date=today,
            exit_price=fill,
            exit_value=value,
            charges=total_charges,
            slippage=total_slippage,
            gross_pnl=value - position.entry_value + total_slippage,
            net_pnl=value - position.entry_value - total_charges,
            forced_exit=forced,
        )
    )
    return cash + value - charges, charges + slippage
