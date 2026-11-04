"""Metrics and walk-forward windows, against values worked out by hand."""

from datetime import date
from types import SimpleNamespace

import pandas as pd
import pytest

from harness.metrics import compute_metrics
from harness.walk_forward import walk_forward_windows


def _result():
    # Net equity 100, 110, 99, 121 over four dates spanning exactly one 365.25-day year.
    # Gross adds friction of 0, 1, 1, 2.
    dates = [date(2021, 1, 1), date(2021, 5, 1), date(2021, 9, 1), date(2022, 1, 1)]
    equity = pd.DataFrame(
        {"net": [100.0, 110.0, 99.0, 121.0], "gross": [100.0, 111.0, 100.0, 123.0], "invested": [0.0, 50.0, 0.0, 60.0]},
        index=dates,
    )
    trades = [
        SimpleNamespace(net_pnl=30.0, entry_value=100.0, exit_value=130.0),
        SimpleNamespace(net_pnl=-10.0, entry_value=100.0, exit_value=90.0),
        SimpleNamespace(net_pnl=20.0, entry_value=100.0, exit_value=120.0),
    ]
    return SimpleNamespace(equity=equity, trades=trades)


def test_metrics_match_a_hand_computation():
    m = compute_metrics(_result())
    assert m["trades"] == 3
    assert m["win_rate"] == pytest.approx(2 / 3, abs=1e-12)
    assert m["average_win"] == pytest.approx(25.0)  # (30 + 20) / 2
    assert m["average_loss"] == pytest.approx(-10.0)
    assert m["net_return"] == pytest.approx(0.21, abs=1e-12)  # 121 / 100 - 1
    assert m["gross_return"] == pytest.approx(0.23, abs=1e-12)  # 123 / 100 - 1
    # 2021-01-01 to 2022-01-01 is 365 days. CAGR = 1.21 ^ (365.25 / 365) - 1 = 0.210159
    assert m["net_cagr"] == pytest.approx(0.210159, abs=1e-5)
    # Peak 110, trough 99: 99 / 110 - 1 = -10%. Later peak 121 sets no deeper drop.
    assert m["max_drawdown"] == pytest.approx(-0.10, abs=1e-12)
    # Two of the four sessions hold a position.
    assert m["exposure"] == pytest.approx(0.5)
    # Traded value (100+130 + 100+90 + 100+120) = 640; average net equity 107.5; 365/365.25 years.
    assert m["turnover"] == pytest.approx(640 / 107.5 / (365 / 365.25), abs=1e-9)
    # Daily returns +10%, -10%, +22.2222%: mean 0.074074. Deviations 0.025926, -0.174074,
    # 0.148148; squares sum to 0.052922; / 2 = 0.026461; sample std 0.162669. x sqrt(252)
    assert m["net_sharpe"] == pytest.approx(0.074074 / 0.162669 * 252**0.5, abs=0.001)


def test_metrics_with_no_trades_report_zero_trades_and_no_win_rate():
    r = _result()
    r.trades = []
    m = compute_metrics(r)
    assert m["trades"] == 0
    assert m["win_rate"] is None and m["average_win"] is None and m["average_loss"] is None


def test_walk_forward_windows_are_the_fixed_three_plus_one_years():
    windows = walk_forward_windows()
    assert len(windows) == 8
    first = windows[0]
    assert (first.train_start, first.train_end) == (date(2015, 1, 1), date(2017, 12, 31))
    assert (first.test_start, first.test_end) == (date(2018, 1, 1), date(2018, 12, 31))
    assert (windows[1].train_start, windows[1].test_start) == (date(2016, 1, 1), date(2019, 1, 1))
    # The last test window stops the day before the holdout starts.
    assert (windows[-1].test_start, windows[-1].test_end) == (date(2025, 1, 1), date(2025, 10, 31))
    for a, b in zip(windows, windows[1:]):
        assert a.test_end < b.test_start  # test windows never overlap
