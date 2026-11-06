"""The trendline gate's event and outcome, on hand-built series."""

import numpy as np

from validate.trendline_gate import continuation, qualifying_breaks


def _descending(n=300, cross_at=None, touches=(30, 130, 230)):
    """Tops on a line falling 0.1 a session from 200. Other bars sit 5 below it, with a
    close 0.5 under the high. From `cross_at`, the bar is 1 above the line and stays there."""
    line = 200 - 0.1 * np.arange(n)
    high = line - 5.0
    high[list(touches)] = line[list(touches)]
    close = high - 0.5
    low = high - 1.0
    if cross_at is not None:
        close[cross_at:] = line[cross_at:] + 1.0
        high[cross_at:] = close[cross_at:] + 0.5
        low[cross_at:] = close[cross_at:] - 1.0
    return high, low, close


def test_a_close_above_a_descending_line_with_three_touches_is_one_event():
    # Line through bars 30, 130 and 230, in the 252-bar window ending at t-1. The first close
    # above it is bar 280; bar 281 is also above, so it is not a new crossing.
    high, low, close = _descending(cross_at=280)
    assert qualifying_breaks(high, low, close) == [280]


def test_no_event_without_a_cross():
    assert qualifying_breaks(*_descending()) == []


def test_two_touches_do_not_qualify():
    high, low, close = _descending(cross_at=280, touches=(30, 230))
    assert qualifying_breaks(high, low, close) == []


def test_an_ascending_line_does_not_qualify():
    # Tops rising 0.1 a session, then a close above the line at bar 280.
    n = 300
    line = 100 + 0.1 * np.arange(n)
    high = line - 5.0
    high[[0, 100, 200]] = line[[0, 100, 200]]
    close = high - 0.5
    close[280:] = line[280:] + 1.0
    high[280:] = close[280:] + 0.5
    assert qualifying_breaks(high, high - 1.0, close) == []


def test_the_line_is_fitted_only_on_bars_before_the_event():
    # Whatever follows the event bar cannot change whether it is an event.
    high, low, close = _descending(cross_at=280)
    high[281:], low[281:], close[281:] = 5000.0, 4999.0, 4999.5
    assert 280 in qualifying_breaks(high, low, close)


def test_continuation_is_the_first_close_two_atr_either_way():
    # Event close 100, ATR 5: up at a close of 110 or more, down at 90 or less.
    assert continuation(np.array([100.0, 105, 110, 80]), atr=5.0, t=0) == "continuation"
    assert continuation(np.array([100.0, 95, 90, 120]), atr=5.0, t=0) == "failure"


def test_continuation_must_resolve_within_forty_bars():
    on_time = np.r_[100.0, np.full(39, 101.0), 110.0]  # bar 40 is the 40th after the event
    late = np.r_[100.0, np.full(40, 101.0), 110.0]  # bar 41 is too late
    assert continuation(on_time, atr=5.0, t=0) == "continuation"
    assert continuation(late, atr=5.0, t=0) is None
