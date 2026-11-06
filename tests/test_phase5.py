"""The walk-forward runner, regime split, baselines and the one-shot holdout."""

from datetime import date, timedelta
from decimal import Decimal
from types import SimpleNamespace

import numpy as np
import pandas as pd
import pytest

from harness.costs import CostModel
from harness.engine import Order
from harness.market_data import load_market_data
from harness.metrics import compute_metrics
from harness.phase5 import holding_schedule, refuse_if_holdout_was_run, regime_split, verdict
from harness.walk_forward import Window, run_walk_forward

_START = date(2020, 1, 1)


def _day(i):
    return _START + timedelta(days=i)


_FREE = CostModel({k: Decimal(0) for k in (
    "brokerage_rate", "stt_rate", "exchange_rate", "sebi_rate", "stamp_rate_buy", "gst_rate",
    "dp_charge_per_sale", "slippage_per_side",
)})


def _bars(conn, symbol, closes):
    with conn.cursor() as cur:
        cur.execute("INSERT INTO symbols (symbol, corporate_actions_checked_at) VALUES (%s, %s)", (symbol, _START))
        for i, c in enumerate(closes):
            cur.execute(
                """INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                   VALUES (%s, %s, %s, %s, %s, %s, 1000000, 'EQ')""",
                (symbol, _day(i), c, c, c, c),
            )


class _BuyFirst:
    def __init__(self):
        self.done = False

    def on_bar(self, ctx):
        if self.done or not ctx.eligible:
            return []
        self.done = True
        return [Order(sorted(ctx.eligible)[0], "buy")]


def test_walk_forward_starts_each_window_fresh_and_chains_the_returns(db_conn):
    # 60 warm-up sessions at 100, then two 3-session windows, no costs, one position, Rs 1,000.
    # Window 1, closes 100, 100, 110: fill 100, 10 shares, exit at 110: 1100, +10%.
    # Window 2, closes 110, 110, 121: fill 110, 9 shares with 10 left, exit at 121: 1099, +9.9%.
    # Chained: 1000 x 1.10 x 1.099 = 1208.90.
    _bars(db_conn, "ZTESTA", [100] * 60 + [100, 100, 110] + [110, 110, 121])
    data = load_market_data(["ZTESTA"], _day(65), conn=db_conn)
    windows = [
        Window(_day(0), _day(59), _day(60), _day(62)),
        Window(_day(3), _day(62), _day(63), _day(65)),
    ]
    result = run_walk_forward(_BuyFirst, data, windows=windows, capital=1000, max_positions=1, costs=_FREE)
    assert result.equity["net"].iloc[-1] == pytest.approx(1208.90, abs=1e-6)
    assert [t.quantity for t in result.trades] == [10, 9]
    assert list(result.equity.index) == [_day(i) for i in range(60, 66)]
    # Turnover in window 1 by hand: traded 1000 + 1100 = 2100, mean equity (1000 + 1000 + 1100) / 3,
    # 2 days long / 365.25. The result must hold a turnover built per window, not from the chain.
    window_1 = 2100 / ((1000 + 1000 + 1100) / 3) / (2 / 365.25)
    assert result.window_turnover[0] == pytest.approx(window_1, rel=1e-9)


def test_metrics_of_a_chained_run_use_the_window_turnover(db_conn):
    _bars(db_conn, "ZTESTA", [100] * 60 + [100, 100, 110] + [110, 110, 121])
    data = load_market_data(["ZTESTA"], _day(65), conn=db_conn)
    windows = [Window(_day(0), _day(59), _day(60), _day(62)), Window(_day(3), _day(62), _day(63), _day(65))]
    result = run_walk_forward(_BuyFirst, data, windows=windows, capital=1000, max_positions=1, costs=_FREE)
    # Each window has 3 sessions, so the session-weighted mean is the simple mean.
    assert compute_metrics(result)["turnover"] == pytest.approx(np.mean(result.window_turnover), rel=1e-9)
    assert compute_metrics(result)["net_return"] == pytest.approx(0.2089, abs=1e-9)  # 1208.90 / 1000 - 1


def test_holding_schedule_keeps_the_count_and_the_holding_periods(db_conn):
    _bars(db_conn, "ZTESTA", [100] * 20)
    data = load_market_data(["ZTESTA"], _day(19), conn=db_conn)
    trades = [
        # Filled at 5, sold at 8's open after a signal at 7: held on bars 5, 6, 7 = 3 sessions.
        SimpleNamespace(symbol="ZTESTA", entry_date=_day(5), exit_date=_day(8), forced_exit=False),
        # Filled at 10, force-closed at the close of 12: held on bars 10, 11, 12 = 3 sessions.
        SimpleNamespace(symbol="ZTESTA", entry_date=_day(10), exit_date=_day(12), forced_exit=True),
    ]
    schedule = holding_schedule(trades, data, _day(0), _day(19), np.random.default_rng(1))
    assert sorted(h for holds in schedule.values() for h in holds) == [3, 3]
    assert all(_day(0) <= d < _day(19) for d in schedule)  # never the last session: no fill would follow


def test_regime_split_uses_the_previous_sessions_label_and_annualises():
    dates = [_day(i) for i in range(5)]
    equity = pd.DataFrame({"net": [100.0, 110.0, 110.0, 99.0, 99.0]}, index=dates)
    regime = pd.Series(["trending", "trending", "sideways", "sideways", None], index=dates, dtype=object)
    trades = [
        # Filled on session 1, so signalled on session 0: trending.
        SimpleNamespace(entry_date=dates[1], net_pnl=10.0),
        # Filled on session 3, so signalled on session 2: sideways.
        SimpleNamespace(entry_date=dates[3], net_pnl=-11.0),
    ]
    split = regime_split(equity, trades, regime)
    # Returns: session 1 +10% (label of session 0: trending), session 2 0% (trending),
    # session 3 -10% (sideways), session 4 0% (sideways).
    assert split["trending"]["sessions"] == 2 and split["sideways"]["sessions"] == 2
    # Annualised: 1.10 ^ (252 / 2) - 1 and 0.90 ^ (252 / 2) - 1.
    assert split["trending"]["annualised_net"] == pytest.approx(1.10 ** 126 - 1, rel=1e-9)
    assert split["sideways"]["annualised_net"] == pytest.approx(0.90 ** 126 - 1, rel=1e-9)
    assert split["trending"]["trades"] == 1 and split["trending"]["mean_net_pnl"] == 10.0
    assert split["sideways"]["trades"] == 1 and split["sideways"]["mean_net_pnl"] == -11.0


@pytest.mark.parametrize(
    "strategy_cagr, bh, rnd, holdout, holdout_bh, holdout_rnd, regimes, expected",
    [
        (0.20, 0.15, 0.10, 0.05, 0.04, 0.03, ("no", "no"), "passes"),
        (0.20, 0.15, 0.10, 0.04, 0.05, 0.03, ("no", "no"), "passes"),  # beats one holdout baseline: no contradiction
        (0.20, 0.15, 0.10, 0.01, 0.05, 0.03, ("no", "no"), "fails"),  # below both in the holdout: contradicted
        (0.14, 0.15, 0.10, 0.09, 0.05, 0.03, ("no", "no"), "fails"),  # loses to one baseline
        (0.14, 0.15, 0.10, 0.09, 0.05, 0.03, ("yes", "no"), "works only in one regime"),
        (0.14, 0.15, 0.10, 0.09, 0.05, 0.03, ("yes", "yes"), "fails"),  # both regimes: not "one regime"
    ],
)
def test_verdict_follows_the_fixed_rule(strategy_cagr, bh, rnd, holdout, holdout_bh, holdout_rnd, regimes, expected):
    beats = {"trending": regimes[0] == "yes", "sideways": regimes[1] == "yes"}
    assert verdict(strategy_cagr, bh, rnd, holdout, holdout_bh, holdout_rnd, beats) == expected


def test_the_holdout_refuses_to_run_twice(tmp_path):
    path = tmp_path / "holdout.json"
    refuse_if_holdout_was_run(path)  # no file yet: allowed
    path.write_text("{}", encoding="utf-8")
    with pytest.raises(RuntimeError, match="already run"):
        refuse_if_holdout_was_run(path)
