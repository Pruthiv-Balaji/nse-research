"""Cost model against the real harness/costs.yaml, worked by hand to the paisa."""

from decimal import Decimal

import pytest

from harness.costs import CostModel


@pytest.fixture
def costs():
    return CostModel.from_yaml()


def test_round_trip_matches_a_hand_computation_to_the_paisa(costs):
    # Buy 100 shares at an open of 1000; fill 1000 x 1.001 = 1001; value 100,100.
    #   STT       0.1%      x 100100          = 100.10
    #   exchange  0.00307%  x 100100          =   3.07307  -> 3.07
    #   SEBI      0.0001%   x 100100          =   0.1001   -> 0.10
    #   stamp     0.015%    x 100100          =  15.015    -> 15.02
    #   GST       18% x (0 + 3.07307 + 0.1001) =  0.57117  -> 0.57
    #   total 118.86
    assert costs.buy_fill_price(1000) == pytest.approx(1001.0, abs=1e-9)
    buy = costs.buy_costs(100100)
    assert (buy.stt, buy.exchange, buy.sebi, buy.stamp, buy.gst, buy.dp) == (
        Decimal("100.10"), Decimal("3.07"), Decimal("0.10"), Decimal("15.02"), Decimal("0.57"), Decimal("0.00"),
    )
    assert buy.total == Decimal("118.86")

    # Sell 100 shares at an open of 1100; fill 1100 x 0.999 = 1098.90; value 109,890.
    #   STT       0.1%      x 109890          = 109.89
    #   exchange  0.00307%  x 109890          =   3.373623 -> 3.37
    #   SEBI      0.0001%   x 109890          =   0.10989  -> 0.11
    #   GST       18% x (3.373623 + 0.10989)  =   0.62703  -> 0.63
    #   DP        one scrip                   =  15.34
    #   total 129.34
    assert costs.sell_fill_price(1100) == pytest.approx(1098.90, abs=1e-9)
    sell = costs.sell_costs(109890)
    assert (sell.stt, sell.exchange, sell.sebi, sell.stamp, sell.gst, sell.dp) == (
        Decimal("109.89"), Decimal("3.37"), Decimal("0.11"), Decimal("0.00"), Decimal("0.63"), Decimal("15.34"),
    )
    assert sell.total == Decimal("129.34")

    # Net: 109890 - 129.34 - 100100 - 118.86 = 9541.80. Gross: 100 x (1100 - 1000) = 10,000.
    # Friction: slippage 100 + 110 = 210, charges 248.20; 10000 - 458.20 = 9541.80.
    assert Decimal("109890") - sell.total - Decimal("100100") - buy.total == Decimal("9541.80")


def test_no_stamp_on_a_sale_and_no_dp_on_a_purchase(costs):
    assert costs.sell_costs(1000000).stamp == Decimal("0.00")
    assert costs.buy_costs(1000000).dp == Decimal("0.00")


def test_a_missing_rate_is_an_error_not_a_zero(tmp_path):
    path = tmp_path / "costs.yaml"
    path.write_text("stt_rate: 0.001\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing rate"):
        CostModel.from_yaml(path)
