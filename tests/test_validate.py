"""Synthetic series and the random-walk gate's measurements."""

from datetime import date

import numpy as np
import pytest

from harness.engine import run_backtest
from validate.null_test import ApproachCount, count_approaches, gate_passes, summarise_comparison
from validate.synthetic import bootstrap_series, gbm_series


def _real(n=2000, seed=7):
    rng = np.random.default_rng(seed)
    close = 100 * np.exp(np.cumsum(rng.normal(0.0005, 0.02, n)))
    high, low = close * 1.01, close * 0.98
    open_ = close * 1.002
    volume = rng.integers(1000, 5000, n).astype(float)
    return open_, high, low, close, volume


# --- generators -----------------------------------------------------------------------

def test_bootstrap_has_the_same_length_and_start_and_draws_only_real_returns():
    open_, high, low, close, volume = _real(300)
    s = bootstrap_series(open_, high, low, close, volume, np.random.default_rng(1))
    assert len(s.close) == 300 and s.close[0] == close[0]
    real = np.round(np.diff(np.log(close)), 10)
    synthetic = np.round(np.diff(np.log(s.close)), 10)
    assert set(synthetic) <= set(real)
    assert set(s.volume) <= set(volume)


def test_each_synthetic_bar_keeps_a_real_bars_shape():
    # Real high is exactly 1.01 x close, low 0.98 x close and open 1.002 x close on every bar.
    s = bootstrap_series(*_real(300), np.random.default_rng(1))
    assert np.allclose(s.high / s.close, 1.01)
    assert np.allclose(s.low / s.close, 0.98)
    assert np.allclose(s.open / s.close, 1.002)


def test_gbm_matches_the_real_mean_and_volatility():
    open_, high, low, close, volume = _real(2000)
    log_returns = np.diff(np.log(close))
    s = gbm_series(open_, high, low, close, volume, np.random.default_rng(1))
    out = np.diff(np.log(s.close))
    # With 1999 draws the standard error of the sample deviation is about sigma / sqrt(2n) = 1.6%
    # of sigma, and of the mean sigma / sqrt(n) = 0.00045. Three standard errors either way.
    assert out.std(ddof=1) == pytest.approx(log_returns.std(ddof=1), rel=0.05)
    assert out.mean() == pytest.approx(log_returns.mean(), abs=0.00135)
    assert len(s.close) == 2000 and s.close[0] == close[0]


def test_a_fixed_seed_reproduces_the_series_and_another_seed_does_not():
    real = _real(300)
    a = bootstrap_series(*real, np.random.default_rng(5))
    b = bootstrap_series(*real, np.random.default_rng(5))
    c = bootstrap_series(*real, np.random.default_rng(6))
    assert np.array_equal(a.close, b.close)
    assert not np.array_equal(a.close, c.close)


def test_the_engine_refuses_a_synthetic_series():
    s = bootstrap_series(*_real(300), np.random.default_rng(1))
    with pytest.raises(TypeError, match="load_market_data"):
        run_backtest(object(), s, date(2020, 1, 1), date(2020, 1, 2))


# --- counting reversals ---------------------------------------------------------------

def _bars(closes):
    close = np.array(closes, dtype=float)
    return close + 0.5, close - 0.5, close


def test_a_support_that_holds_counts_as_a_reversal():
    # Level 100, ATR 2, close 110 at as_of: support. Price falls to touch within 0.5 of 100 at
    # bar 3, then closes at 102 (level + 1 ATR): a reversal.
    high, low, close = _bars([110, 106, 103, 100.2, 101, 102])
    assert count_approaches(high, low, close, 100.0, atr=2.0, t=0) == "reversal"


def test_a_support_that_gives_way_counts_as_a_break():
    # Same approach, then a close at 98 (level - 1 ATR) first.
    high, low, close = _bars([110, 106, 103, 100.2, 99, 98])
    assert count_approaches(high, low, close, 100.0, atr=2.0, t=0) == "break"


def test_a_resistance_is_the_mirror_image():
    high, low, close = _bars([90, 95, 99.8, 99, 98])  # rejected at 100: reversal at 98
    assert count_approaches(high, low, close, 100.0, atr=2.0, t=0) == "reversal"
    high, low, close = _bars([90, 95, 99.8, 101, 102])  # through to 102: break
    assert count_approaches(high, low, close, 100.0, atr=2.0, t=0) == "break"


def test_a_level_never_approached_or_never_resolved_is_not_counted():
    high, low, close = _bars([110, 109, 108, 107])
    assert count_approaches(high, low, close, 100.0, atr=2.0, t=0) is None
    high, low, close = _bars([110, 106, 100.2, 100.5, 100.3, 100.8])  # touched, then neither
    assert count_approaches(high, low, close, 100.0, atr=2.0, t=0) is None


def test_the_approach_must_come_within_63_bars_and_resolve_within_20():
    late = [110.0] * 64 + [100.2, 102.0]  # the touch is at bar 64, past the 63-bar limit
    assert count_approaches(*_bars(late), 100.0, atr=2.0, t=0) is None
    slow = [110.0, 100.2] + [100.5] * 20 + [102.0]  # resolves on the 21st bar after the touch
    assert count_approaches(*_bars(slow), 100.0, atr=2.0, t=0) is None
    on_time = [110.0, 100.2] + [100.5] * 19 + [102.0]  # resolves on the 20th
    assert count_approaches(*_bars(on_time), 100.0, atr=2.0, t=0) == "reversal"


def test_a_counter_gives_a_hit_rate_and_refuses_to_when_empty():
    assert ApproachCount(reversals=3, breaks=1).hit_rate == pytest.approx(0.75)
    assert ApproachCount(reversals=0, breaks=0).hit_rate is None


# --- the comparison and the pass rule -------------------------------------------------

def test_summary_reports_a_paired_comparison_worked_by_hand():
    # Differences real - synthetic: +1, +2, +3, +4, +5 points, all positive. Wilcoxon's exact
    # two-sided p for five positive ranks is 2 x (1 / 2^5) = 0.0625. Median difference 3 points.
    real = [0.51, 0.52, 0.53, 0.54, 0.55]
    synthetic = [0.50] * 5
    s = summarise_comparison(real, synthetic)
    assert s["n"] == 5
    assert s["median_difference"] == pytest.approx(0.03, abs=1e-12)
    assert s["share_real_higher"] == pytest.approx(1.0)
    assert s["p_value"] == pytest.approx(0.0625, abs=1e-9)
    assert s["real_quartiles"] == pytest.approx((0.52, 0.53, 0.54))


def test_the_gate_needs_both_generators_two_points_and_p_below_one_percent():
    good = {"median_difference": 0.03, "p_value": 0.001}
    assert gate_passes(good, good) is True
    assert gate_passes(good, {"median_difference": 0.03, "p_value": 0.02}) is False
    assert gate_passes({"median_difference": 0.019, "p_value": 0.001}, good) is False
    assert gate_passes(good, {"median_difference": -0.03, "p_value": 0.001}) is False
