"""Backtest engine. Bars are fixtures in rolled-back transactions on the test database.

Every symbol gets 60 flat warm-up sessions at Rs 100 and 1,000,000 shares (Rs 10 crore a
day), so it passes the liquidity filter from the first session after them.
"""

from datetime import date, timedelta

import pandas as pd
import pytest

from harness.costs import CostModel
from harness.engine import LookAheadError, Order, run_backtest
from harness.market_data import HOLDOUT_START, HoldoutError, MarketData, load_market_data
from strategies.buy_and_hold import BuyAndHold

_WARMUP = 60
_START = date(2020, 1, 1)
_CHECKED = date(2020, 1, 1)


def _day(i):
    return _START + timedelta(days=i)


def _insert(conn, symbol, closes, opens=None, skip=(), volume=1_000_000, checked=True):
    """Warm-up bars, then one bar per entry in `closes` except indexes in `skip`."""
    opens = opens or closes
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO symbols (symbol, corporate_actions_checked_at) VALUES (%s, %s)",
            (symbol, _CHECKED if checked else None),
        )
        rows = [(_day(i), 100, 100, 1_000_000) for i in range(_WARMUP)]
        rows += [
            (_day(_WARMUP + i), o, c, volume) for i, (o, c) in enumerate(zip(opens, closes)) if i not in skip
        ]
        for d, o, c, v in rows:
            cur.execute(
                """INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                   VALUES (%s, %s, %s, %s, %s, %s, %s, 'EQ')""",
                (symbol, d, o, max(o, c), min(o, c), c, v),
            )


def _action(conn, symbol, index, action_type, ratio_from, ratio_to):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO corporate_actions (symbol, ex_date, action_type, ratio_from, ratio_to) VALUES (%s, %s, %s, %s, %s)",
            (symbol, _day(_WARMUP + index), action_type, ratio_from, ratio_to),
        )


def _load(conn, symbols, n):
    return load_market_data(symbols, _day(_WARMUP + n - 1), conn=conn)


def _run(strategy, data, n, **kw):
    return run_backtest(strategy, data, _day(_WARMUP), _day(_WARMUP + n - 1), **kw)


class _BuyOnce:
    """Buy each symbol on its listed session index, sell on its listed index."""

    def __init__(self, buys, sells=None):
        self.buys, self.sells, self.i = buys, sells or {}, -1

    def on_bar(self, ctx):
        self.i += 1
        orders = [Order(s, "buy") for s, i in self.buys.items() if i == self.i]
        return orders + [Order(s, "sell") for s, i in self.sells.items() if i == self.i]


# --- look-ahead -----------------------------------------------------------------------

def test_a_strategy_reading_tomorrows_bar_raises(db_conn):
    _insert(db_conn, "ZTESTA", [100, 101, 102])
    seen = []

    class Peek:
        def on_bar(self, ctx):
            bars = ctx.bars("ZTESTA")
            seen.append(bars.index[-1])
            assert ctx.bar_at("ZTESTA", ctx.date)["adj_close"] == bars["adj_close"].iloc[-1]
            with pytest.raises(LookAheadError, match="after the current bar"):
                ctx.bar_at("ZTESTA", ctx.date + timedelta(days=1))
            with pytest.raises(KeyError):
                bars.loc[ctx.date + timedelta(days=1)]
            return []

    _run(Peek(), _load(db_conn, ["ZTESTA"], 3), 3)
    assert seen == [_day(_WARMUP), _day(_WARMUP + 1), _day(_WARMUP + 2)]


def test_changing_what_a_strategy_was_given_cannot_change_the_data(db_conn):
    _insert(db_conn, "ZTESTA", [100, 101, 102])
    closes = []

    class Vandal:
        def on_bar(self, ctx):
            bars = ctx.bars("ZTESTA")
            closes.append(float(bars["adj_close"].iloc[_WARMUP - 1]))
            bars["adj_close"] = -1.0
            return []

    _run(Vandal(), _load(db_conn, ["ZTESTA"], 3), 3)
    assert closes == [100.0, 100.0, 100.0]


def test_strategies_see_adjusted_columns_only(db_conn):
    _insert(db_conn, "ZTESTA", [100, 50])
    _action(db_conn, "ZTESTA", 1, "split", 1, 2)
    columns = []

    class Look:
        def on_bar(self, ctx):
            columns.append(list(ctx.bars("ZTESTA").columns))
            return []

    _run(Look(), _load(db_conn, ["ZTESTA"], 2), 2)
    assert columns[0] == ["adj_open", "adj_high", "adj_low", "adj_close", "adj_volume"]


# --- fills ----------------------------------------------------------------------------

def test_an_order_fills_at_the_next_bars_raw_open_with_slippage(db_conn):
    _insert(db_conn, "ZTESTA", [100, 110, 120], opens=[100, 105, 115])
    result = _run(_BuyOnce({"ZTESTA": 0}), _load(db_conn, ["ZTESTA"], 3), 3, max_positions=1)
    (trade,) = result.trades
    assert trade.entry_date == _day(_WARMUP + 1)
    assert trade.entry_price == pytest.approx(105 * 1.001, abs=1e-9)


def test_no_fill_on_a_no_bar_day(db_conn):
    # ZTESTB has no bar at index 1. Its buy, signalled at index 0, is dropped rather than
    # filled at a made-up price or carried to a later, staler price.
    _insert(db_conn, "ZTESTA", [100, 100, 100, 100])
    _insert(db_conn, "ZTESTB", [100, 100, 100, 100], skip={1})
    result = _run(_BuyOnce({"ZTESTB": 0}), _load(db_conn, ["ZTESTA", "ZTESTB"], 4), 4)
    assert result.trades == []
    assert result.unfilled_buys == [("ZTESTB", _day(_WARMUP + 1))]


def test_a_sell_on_a_no_bar_day_waits_for_the_next_bar(db_conn):
    _insert(db_conn, "ZTESTA", [100, 100, 100, 100, 100])
    _insert(db_conn, "ZTESTB", [100, 100, 100, 100, 130], opens=[100, 100, 100, 100, 120], skip={3})
    result = _run(_BuyOnce({"ZTESTB": 0}, {"ZTESTB": 2}), _load(db_conn, ["ZTESTA", "ZTESTB"], 5), 5)
    (trade,) = result.trades
    assert trade.exit_date == _day(_WARMUP + 4)  # index 3 has no bar, so the fill is index 4's open
    assert trade.exit_price == pytest.approx(120 * 0.999, abs=1e-9)


def test_buy_is_refused_for_a_symbol_failing_the_liquidity_filter(db_conn):
    # Value in the warm-up is Rs 1 crore a day for this symbol, below the Rs 5 crore floor.
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO symbols (symbol, corporate_actions_checked_at) VALUES ('ZTESTA', %s)", (_CHECKED,))
        for i in range(_WARMUP + 3):
            cur.execute(
                """INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                   VALUES ('ZTESTA', %s, 100, 100, 100, 100, 100000, 'EQ')""",
                (_day(i),),
            )
    seen = []

    class Try(_BuyOnce):
        def on_bar(self, ctx):
            seen.append(ctx.eligible)
            return super().on_bar(ctx)

    result = _run(Try({"ZTESTA": 0}), _load(db_conn, ["ZTESTA"], 3), 3)
    assert seen[0] == frozenset()
    assert result.trades == []
    assert result.ineligible_buys == [("ZTESTA", _day(_WARMUP))]


# --- hand-computed results ------------------------------------------------------------

def test_buy_and_hold_of_one_symbol_matches_a_hand_computed_return(db_conn):
    # Rs 5,00,000, one position. Signal at index 0; fill at index 1's open of 100.
    #   fill 100 x 1.001 = 100.10. 4989 shares is the most that leaves cash for charges.
    #   value 499,398.90. STT 499.40, exchange 15.33, SEBI 0.50, stamp 74.91, GST 2.85 = 592.99
    #   cash left 500000 - 499398.90 - 592.99 = 8.11
    # Forced out at the last close of 120: 120 x 0.999 = 119.88.
    #   value 598,081.32. STT 598.08, exchange 18.36, SEBI 0.60, GST 3.41, DP 15.34 = 635.79
    #   final 8.11 + 598081.32 - 635.79 = 597,453.64, a net return of 19.4907%
    # Gross: 500000 + 4989 x (120 - 100) = 599,780.00, a gross return of 19.9560%
    _insert(db_conn, "ZTESTA", [100, 100, 110, 120])
    result = _run(_BuyOnce({"ZTESTA": 0}), _load(db_conn, ["ZTESTA"], 4), 4, max_positions=1)
    (trade,) = result.trades
    assert trade.quantity == 4989
    assert trade.forced_exit is True
    assert result.equity["net"].iloc[-1] == pytest.approx(597453.64, abs=0.005)
    assert result.equity["gross"].iloc[-1] == pytest.approx(599780.00, abs=0.005)
    assert trade.net_pnl == pytest.approx(97453.64, abs=0.005)
    assert trade.gross_pnl == pytest.approx(99780.00, abs=0.005)


def test_buy_and_hold_buys_each_symbol_once_when_it_first_becomes_eligible(db_conn):
    # ZTESTA is eligible from index 0. ZTESTB's warm-up has one fewer than 54 traded sessions
    # until it trades more, so it stays out for the 2 sessions shown. Two slots at Rs 1,00,000.
    _insert(db_conn, "ZTESTA", [100, 100, 100, 100])
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO symbols (symbol, corporate_actions_checked_at) VALUES ('ZTESTB', %s)", (_CHECKED,))
        for i in list(range(_WARMUP - 53, _WARMUP + 4)):  # 53 of the first 60 sessions traded
            cur.execute(
                """INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                   VALUES ('ZTESTB', %s, 100, 100, 100, 100, 1000000, 'EQ')""",
                (_day(i),),
            )
    result = _run(BuyAndHold(), _load(db_conn, ["ZTESTA", "ZTESTB"], 4), 4, max_positions=2, capital=100000)
    # Prior 60 traded: index 0 has 53, index 1 has 54. So ZTESTB is signalled at 1, filled at 2.
    assert sorted((t.symbol, t.entry_date) for t in result.trades) == [
        ("ZTESTA", _day(_WARMUP + 1)), ("ZTESTB", _day(_WARMUP + 2)),
    ]
    assert result.ineligible_buys == []


def test_holding_through_a_split_multiplies_the_quantity_and_uses_raw_prices(db_conn):
    # Index 2 is a 1:2 split: raw 200 -> 100, so 10 held become 20. No market move, so the
    # only loss is friction. Capital 2,040 buys 10 shares at 200.20 (value 2002.00).
    #   Buy charges: STT 2.00, exchange 0.06, SEBI 0.00, stamp 0.30, GST 0.01 = 2.37
    #   Cash left 2040 - 2002.00 - 2.37 = 35.63
    # Forced out of 20 shares at 100 x 0.999 = 99.90; value 1998.00.
    #   Sell charges: STT 2.00, exchange 0.06, SEBI 0.00, GST 0.01, DP 15.34 = 17.41
    #   Final 35.63 + 1998.00 - 17.41 = 2016.22
    _insert(db_conn, "ZTESTA", [200, 200, 100, 100], opens=[200, 200, 100, 100])
    _action(db_conn, "ZTESTA", 2, "split", 1, 2)
    result = _run(_BuyOnce({"ZTESTA": 0}), _load(db_conn, ["ZTESTA"], 4), 4, max_positions=1, capital=2040)
    (trade,) = result.trades
    assert trade.quantity == 20
    assert result.equity["net"].iloc[-1] == pytest.approx(2016.22, abs=0.005)
    # Gross is flat, because the split is not a loss: 2040 + 10 x (200 - 200) = 2040.
    assert result.equity["gross"].iloc[-1] == pytest.approx(2040.0, abs=0.005)


def test_a_demerger_preserves_value_at_the_factor(db_conn):
    # Factor 9/10 at index 2. 10 shares become 10 / 0.9 = 11.11 share-equivalents, so an
    # unchanged adjusted price (raw 100 -> 90) leaves gross equity flat rather than -10%.
    _insert(db_conn, "ZTESTA", [100, 100, 90, 90], opens=[100, 100, 90, 90])
    _action(db_conn, "ZTESTA", 2, "demerger", 9, 10)
    result = _run(_BuyOnce({"ZTESTA": 0}), _load(db_conn, ["ZTESTA"], 4), 4, max_positions=1, capital=1100)
    assert result.equity["gross"].iloc[-1] == pytest.approx(1100.0, abs=0.01)


def test_equal_weight_sizing_and_the_position_limit(db_conn):
    # Two slots, Rs 1,00,000: each buy targets equity / 2 = 50,000 at a fill of 100.10.
    # ZTESTA: 50000 / 100.10 = 499.5, so 499 shares: value 49,949.90, charges 59.24, total
    # 50,009.14, leaving 49,990.86. ZTESTB: 499 shares would cost the same 50,009.14, more
    # than the cash left, so 498. The third buy finds no free slot.
    for s in ("ZTESTA", "ZTESTB", "ZTESTC"):
        _insert(db_conn, s, [100, 100, 100])
    result = _run(
        _BuyOnce({"ZTESTA": 0, "ZTESTB": 0, "ZTESTC": 0}),
        _load(db_conn, ["ZTESTA", "ZTESTB", "ZTESTC"], 3), 3, max_positions=2, capital=100000,
    )
    assert sorted((t.symbol, t.quantity) for t in result.trades) == [("ZTESTA", 499), ("ZTESTB", 498)]
    assert result.skipped_buys == [("ZTESTC", _day(_WARMUP + 1), "no free position")]


def test_selling_what_is_not_held_is_an_error(db_conn):
    _insert(db_conn, "ZTESTA", [100, 100, 100])
    with pytest.raises(ValueError, match="does not hold"):
        _run(_BuyOnce({}, {"ZTESTA": 0}), _load(db_conn, ["ZTESTA"], 3), 3)


# --- data must come from the database, and the holdout stays shut ---------------------

def test_the_engine_refuses_a_series_not_loaded_from_the_database():
    frame = pd.DataFrame({"close": [100.0]}, index=[date(2020, 1, 1)])
    with pytest.raises(TypeError, match="load_market_data"):
        run_backtest(_BuyOnce({}), {"ZTESTA": frame}, date(2020, 1, 1), date(2020, 1, 2))


def test_market_data_cannot_be_built_by_hand():
    with pytest.raises(TypeError, match="load_market_data"):
        MarketData({}, pd.Index([]), date(2020, 1, 1), False, token=object())


def test_loading_into_the_holdout_is_refused(db_conn):
    assert HOLDOUT_START == date(2025, 11, 1)
    with pytest.raises(HoldoutError, match="2025-11-01"):
        load_market_data(["ZTESTA"], date(2025, 11, 1), conn=db_conn)


def test_a_backtest_cannot_run_past_what_was_loaded(db_conn):
    _insert(db_conn, "ZTESTA", [100, 100, 100])
    data = _load(db_conn, ["ZTESTA"], 2)
    with pytest.raises(ValueError, match="only loaded to"):
        _run(_BuyOnce({}), data, 3)


def test_holdout_bars_are_not_loaded_even_if_stored(db_conn):
    # Bars on both sides of the boundary. Loading to the last day before it returns neither
    # a holdout bar nor a holdout session.
    with db_conn.cursor() as cur:
        cur.execute("INSERT INTO symbols (symbol, corporate_actions_checked_at) VALUES ('ZTESTA', %s)", (_CHECKED,))
        for d in (date(2025, 10, 31), date(2025, 11, 3)):
            cur.execute(
                """INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                   VALUES ('ZTESTA', %s, 100, 100, 100, 100, 1000, 'EQ')""",
                (d,),
            )
    data = load_market_data(["ZTESTA"], date(2025, 10, 31), conn=db_conn)
    assert list(data.sessions) == [date(2025, 10, 31)]
    assert list(data.bars["ZTESTA"].index) == [date(2025, 10, 31)]


def test_a_symbol_without_verified_coverage_is_refused(db_conn):
    _insert(db_conn, "ZTESTA", [100], checked=False)
    with pytest.raises(ValueError, match="ZTESTA.*not verified"):
        _load(db_conn, ["ZTESTA"], 1)


def test_a_symbol_with_no_bars_is_refused(db_conn):
    with pytest.raises(ValueError, match="ZTESTNONE.*no bars"):
        load_market_data(["ZTESTNONE"], date(2020, 1, 1), conn=db_conn)


def test_short_sessions_are_dropped_but_full_special_sessions_stay(db_conn):
    # Muhurat and DR-drill sessions are too short to trade or to feed indicators. Budget,
    # outage and full DR sessions are full-length days.
    _insert(db_conn, "ZTESTA", [100, 101, 102, 103, 104])
    with db_conn.cursor() as cur:
        for i, reason in enumerate(("muhurat", "dr_drill", "budget", "outage")):
            cur.execute(
                "INSERT INTO special_sessions (date, reason) VALUES (%s, %s)", (_day(_WARMUP + i), reason)
            )
    data = _load(db_conn, ["ZTESTA"], 5)
    kept = [d for d in data.sessions if d >= _day(_WARMUP)]
    assert kept == [_day(_WARMUP + 2), _day(_WARMUP + 3), _day(_WARMUP + 4)]
    assert _day(_WARMUP) not in data.bars["ZTESTA"].index


def test_costs_come_from_the_yaml_by_default(db_conn):
    _insert(db_conn, "ZTESTA", [100, 100, 100])
    result = _run(_BuyOnce({"ZTESTA": 0}), _load(db_conn, ["ZTESTA"], 3), 3, max_positions=1)
    (trade,) = result.trades
    buy = CostModel.from_yaml().buy_costs(trade.entry_value)
    sell = CostModel.from_yaml().sell_costs(trade.exit_value)
    assert trade.charges == pytest.approx(float(buy.total + sell.total), abs=1e-9)
