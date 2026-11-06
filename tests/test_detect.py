"""Pivots, levels and trendlines on small hand-built series whose answers are known."""

import numpy as np
import pytest

from detect.levels import atr_series, pivot_cluster_levels, volume_profile_levels
from detect.pivots import find_pivots
from detect.trendlines import find_trendlines

# --- ATR ------------------------------------------------------------------------------

def test_atr_matches_wilder_by_hand():
    # Three-period ATR.
    high = np.array([11.0, 12.0, 13.0, 16.0, 15.0])
    low = np.array([9.0, 10.0, 11.0, 13.0, 14.0])
    close = np.array([10.0, 11.0, 12.0, 15.0, 14.5])
    # True ranges:  2 | max(2, 2, 0) = 2 | max(2, 2, 0) = 2 | max(3, 4, 1) = 4 | max(1, 0, 1) = 1
    # Seed at index 2: (2 + 2 + 2) / 3 = 2. Index 3: (2 x 2 + 4) / 3 = 2.6667. Index 4: (2.6667 x 2 + 1) / 3 = 2.1111
    atr = atr_series(high, low, close, period=3)
    assert np.isnan(atr[1])
    assert atr[2] == pytest.approx(2.0)
    assert atr[3] == pytest.approx(8 / 3)
    assert atr[4] == pytest.approx(19 / 9)


# --- pivots ---------------------------------------------------------------------------

_HIGH = np.array([10, 11, 12, 13, 14, 20, 14, 13, 12, 11, 10, 11, 12], dtype=float)
_LOW = _HIGH - 1


def test_swing_high_needs_k_bars_each_side_and_carries_its_confirmation():
    pivots = find_pivots(_HIGH, _LOW, as_of=12, k=5)
    highs = [p for p in pivots if p.kind == "high"]
    assert [(p.index, p.price, p.confirmed_at) for p in highs] == [(5, 20.0, 10)]


def test_swing_low_is_found_the_same_way():
    # Low 9 at index 10 needs bars to index 15; add them.
    high = np.array([14, 13, 12, 11, 10, 9, 10, 11, 12, 13, 14, 15], dtype=float)
    pivots = find_pivots(high, high - 1, as_of=11, k=5)
    assert [(p.kind, p.index, p.price, p.confirmed_at) for p in pivots] == [("low", 5, 8.0, 10)]


def test_a_pivot_is_not_known_before_its_confirmation():
    # The peak at index 5 is confirmed at index 10. At as_of 9 it must not exist.
    assert [p for p in find_pivots(_HIGH, _LOW, as_of=9, k=5) if p.kind == "high"] == []
    assert [p.index for p in find_pivots(_HIGH, _LOW, as_of=10, k=5) if p.kind == "high"] == [5]


def test_pivots_do_not_read_past_as_of():
    changed = _HIGH.copy()
    changed[11:] = 1000.0
    assert find_pivots(_HIGH, _LOW, as_of=10, k=5) == find_pivots(changed, _LOW, as_of=10, k=5)


def test_a_flat_top_gives_one_pivot_at_its_first_bar():
    high = np.array([1, 2, 3, 4, 5, 9, 9, 5, 4, 3, 2, 1, 0], dtype=float)
    highs = [p for p in find_pivots(high, high - 1, as_of=12, k=5) if p.kind == "high"]
    assert [p.index for p in highs] == [5]


# --- pivot-cluster levels -------------------------------------------------------------

def _zigzag(tops, bottoms, half_period=6):
    """A series that rises to each top and falls to each bottom in straight lines."""
    points = [bottoms[0]]
    for top, bottom in zip(tops, bottoms[1:] + [bottoms[-1]]):
        points += list(np.linspace(points[-1], top, half_period + 1)[1:])
        points += list(np.linspace(top, bottom, half_period + 1)[1:])
    return np.array(points)


def test_three_equal_tops_cluster_into_one_level_with_three_touches():
    # Tops at 110, 110.4, 109.8; bottoms all 100. By hand the top level is
    # (110 + 110.4 + 109.8) / 3 = 110.0667, and the three bottoms make a level at 100 less the bar's half range.
    close = _zigzag([110.0, 110.4, 109.8], [100.0, 100.0, 100.0, 100.0])
    high, low = close + 0.5, close - 0.5
    volume = np.full(len(close), 1000.0)
    levels = pivot_cluster_levels(high, low, close, volume, as_of=len(close) - 1)
    top = max(levels, key=lambda l: l.price)
    assert top.touches == 3
    assert top.price == pytest.approx((110.5 + 110.9 + 110.3) / 3, abs=1e-9)
    bottom = min(levels, key=lambda l: l.price)
    assert bottom.price == pytest.approx(99.5, abs=1e-9)


def test_a_lone_pivot_is_not_a_level():
    # One peak only: a single touch at the top, so no level there.
    close = np.array([100.0] * 10 + [100, 105, 110, 115, 120, 125, 120, 115, 110, 105, 100] + [100.0] * 10)
    # A flat run makes ties, which give no pivot beyond the first; only the peak can be a level.
    levels = pivot_cluster_levels(close + 0.5, close - 0.5, close, np.full(len(close), 1.0), as_of=len(close) - 1)
    assert all(l.price < 120 for l in levels)


def test_level_score_weights_recency_and_volume():
    # Two identical tops, each confirmed 126 sessions before as_of counts half. Direct check on score:
    # pivot volumes 2000 and 1000 against a median of 1000, ages 0 and 126 sessions:
    # score = (2000 / 1000) x 0.5^(0 / 126) + (1000 / 1000) x 0.5^(126 / 126) = 2.5
    from detect.levels import level_score

    assert level_score(
        volumes=np.array([2000.0, 1000.0]), ages=np.array([0, 126]), median_volume=1000.0
    ) == pytest.approx(2.5)


def test_levels_ignore_pivots_older_than_the_lookback():
    close = _zigzag([110.0, 110.4, 109.8], [100.0, 100.0, 100.0, 100.0])
    high, low = close + 0.5, close - 0.5
    volume = np.full(len(close), 1000.0)
    n = len(close) - 1
    all_levels = pivot_cluster_levels(high, low, close, volume, as_of=n, lookback=252)
    recent = pivot_cluster_levels(high, low, close, volume, as_of=n, lookback=8)
    assert max(l.touches for l in all_levels) == 3
    assert recent == []  # no two pivots were confirmed in the last 8 sessions


def test_levels_do_not_read_past_as_of():
    close = _zigzag([110.0, 110.4, 109.8], [100.0, 100.0, 100.0, 100.0])
    high, low = close + 0.5, close - 0.5
    volume = np.full(len(close), 1000.0)
    as_of = 30
    before = pivot_cluster_levels(high, low, close, volume, as_of=as_of)
    for arr in (high, low, close, volume):
        arr[as_of + 1:] = 5000.0
    assert pivot_cluster_levels(high, low, close, volume, as_of=as_of) == before


# --- volume profile -------------------------------------------------------------------

def test_volume_profile_finds_the_price_where_volume_traded():
    # 40 quiet sessions drifting 100 -> 119.5, with a heavy cluster traded at 110.
    close = 100 + 0.5 * np.arange(40.0)
    high, low = close + 0.25, close - 0.25
    volume = np.full(40, 100.0)
    volume[20] = 10000.0  # the bar at close 110
    levels = volume_profile_levels(high, low, close, volume, as_of=39, lookback=40)
    assert len(levels) == 1
    assert levels[0].price == pytest.approx(110.0, abs=0.5)  # within half a bucket of 110


def test_volume_profile_has_no_node_when_volume_is_even():
    close = 100 + 0.5 * np.arange(40.0)
    levels = volume_profile_levels(close + 0.25, close - 0.25, close, np.full(40, 100.0), as_of=39, lookback=40)
    assert levels == []


def test_volume_profile_does_not_read_past_as_of():
    close = 100 + 0.5 * np.arange(50.0)
    high, low = close + 0.25, close - 0.25
    volume = np.full(50, 100.0)
    volume[20] = 10000.0
    before = volume_profile_levels(high, low, close, volume, as_of=39, lookback=40)
    volume[40:] = 1e9
    assert volume_profile_levels(high, low, close, volume, as_of=39, lookback=40) == before


# --- trendlines -----------------------------------------------------------------------

def test_descending_resistance_line_through_three_known_tops():
    # Tops on a line falling 0.1 a session: 110 at 0, 105 at 50, 100 at 100. Bars between
    # sit 5 below the line, so the upper hull is exactly that line, with 3 touches.
    n = 101
    line = 110 - 0.1 * np.arange(n)
    high = line - 5.0
    high[[0, 50, 100]] = line[[0, 50, 100]]
    low = high - 1.0
    lines = find_trendlines(high, low, as_of=100, window=101)
    resistance = [l for l in lines if l.kind == "resistance"]
    assert len(resistance) == 1
    r = resistance[0]
    assert (r.start, r.end) == (0, 100)
    assert r.value_at(50) == pytest.approx(105.0, abs=1e-9)
    assert r.value_at(120) == pytest.approx(98.0, abs=1e-9)  # extended past the window
    assert r.slope < 0 and r.touches == 3


def test_consecutive_bars_near_a_line_are_one_touch():
    # Same line as above, but bars 49, 50 and 51 all sit on it. That is one contact, so the
    # line has 3 touches (bar 0, bars 49-51, bar 100), not 5.
    n = 101
    line = 110 - 0.1 * np.arange(n)
    high = line - 5.0
    high[[0, 49, 50, 51, 100]] = line[[0, 49, 50, 51, 100]]
    resistance = [l for l in find_trendlines(high, high - 1, as_of=100, window=101) if l.kind == "resistance"]
    assert [l.touches for l in resistance] == [3]


def test_ascending_support_line_from_the_lower_hull():
    # Lows on a line rising 0.1 a session, other bars 5 above it.
    n = 101
    line = 100 + 0.1 * np.arange(n)
    low = line + 5.0
    low[[0, 50, 100]] = line[[0, 50, 100]]
    high = low + 1.0
    support = [l for l in find_trendlines(high, low, as_of=100, window=101) if l.kind == "support"]
    assert len(support) == 1
    assert support[0].value_at(100) == pytest.approx(110.0, abs=1e-9)
    assert support[0].slope > 0 and support[0].touches == 3


def test_no_bar_violates_a_hull_line():
    rng = np.random.default_rng(1)
    close = 100 * np.exp(np.cumsum(rng.normal(0, 0.01, 200)))
    high, low = close * 1.01, close * 0.99
    for line in find_trendlines(high, low, as_of=199, window=200, min_span=2, max_slope=1.0):
        for i in range(line.start, line.end + 1):
            if line.kind == "resistance":
                assert high[i] <= line.value_at(i) + 1e-9
            else:
                assert low[i] >= line.value_at(i) - 1e-9


def test_short_segments_and_steep_segments_are_filtered():
    # A hull with one 10-bar segment only: below the 40-bar minimum span.
    high = np.array([100.0 - i for i in range(11)])
    assert find_trendlines(high, high - 1, as_of=10, window=11, min_span=40) == []
    # 3% a session is steeper than the 2% bound, whatever the span.
    steep = 100 * np.exp(-0.03 * np.arange(60))
    assert [l for l in find_trendlines(steep, steep * 0.99, as_of=59, window=60) if l.kind == "resistance"] == []


def test_windows_over_a_year_fit_on_a_log_scale():
    # Falling 0.1% a session for 400 sessions is a straight line only in log terms.
    # log(price) at bar i is log(100) - 0.001 i, so at bar 200 the price is 100 x exp(-0.2) = 81.8731.
    high = 100 * np.exp(-0.001 * np.arange(400))
    low = high * 0.5
    lines = find_trendlines(high, low, as_of=399, window=400)
    resistance = [l for l in lines if l.kind == "resistance"]
    assert len(resistance) == 1 and resistance[0].log_scale is True
    assert (resistance[0].start, resistance[0].end) == (0, 399)
    assert resistance[0].value_at(200) == pytest.approx(81.8731, abs=0.001)


def test_windows_of_a_year_or_less_fit_on_a_linear_scale():
    high = 110 - 0.1 * np.arange(101)
    lines = [l for l in find_trendlines(high, high - 1, as_of=100, window=101) if l.kind == "resistance"]
    assert lines[0].log_scale is False


def test_trendlines_do_not_read_past_as_of():
    n = 150
    line = 110 - 0.1 * np.arange(n)
    high, low = line.copy(), line - 1.0
    before = find_trendlines(high, low, as_of=100, window=101)
    high[101:] = 5000.0
    low[101:] = 0.001
    assert find_trendlines(high, low, as_of=100, window=101) == before
