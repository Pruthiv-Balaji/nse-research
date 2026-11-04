"""Delivery trading costs. Every rate lives in costs.yaml; there are no defaults."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

import yaml

_DEFAULT_PATH = Path(__file__).with_name("costs.yaml")
_RATES = (
    "brokerage_rate", "stt_rate", "exchange_rate", "sebi_rate", "stamp_rate_buy",
    "gst_rate", "dp_charge_per_sale", "slippage_per_side",
)
_PAISA = Decimal("0.01")


def _paise(amount: Decimal) -> Decimal:
    return amount.quantize(_PAISA, rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Charges:
    """One fill's charges, each rounded to the paisa."""

    brokerage: Decimal
    stt: Decimal
    exchange: Decimal
    sebi: Decimal
    stamp: Decimal
    gst: Decimal
    dp: Decimal

    @property
    def total(self) -> Decimal:
        return self.brokerage + self.stt + self.exchange + self.sebi + self.stamp + self.gst + self.dp


class CostModel:
    def __init__(self, rates: dict[str, Decimal]):
        self._rates = rates

    @classmethod
    def from_yaml(cls, path=_DEFAULT_PATH) -> "CostModel":
        with open(path, encoding="utf-8") as f:
            raw = yaml.safe_load(f)
        missing = [name for name in _RATES if name not in raw]
        if missing:
            raise ValueError(f"missing rate in {path}: {missing}")
        return cls({name: Decimal(str(raw[name])) for name in _RATES})

    def buy_fill_price(self, open_price: float) -> float:
        return open_price * float(1 + self._rates["slippage_per_side"])

    def sell_fill_price(self, price: float) -> float:
        return price * float(1 - self._rates["slippage_per_side"])

    def buy_costs(self, value: float) -> Charges:
        return self._charges(value, stamp_rate=self._rates["stamp_rate_buy"], dp=Decimal(0))

    def sell_costs(self, value: float) -> Charges:
        return self._charges(value, stamp_rate=Decimal(0), dp=self._rates["dp_charge_per_sale"])

    def _charges(self, value: float, stamp_rate: Decimal, dp: Decimal) -> Charges:
        v = Decimal(str(value))
        brokerage = v * self._rates["brokerage_rate"]
        exchange = v * self._rates["exchange_rate"]
        sebi = v * self._rates["sebi_rate"]
        gst = (brokerage + exchange + sebi) * self._rates["gst_rate"]
        return Charges(
            brokerage=_paise(brokerage),
            stt=_paise(v * self._rates["stt_rate"]),
            exchange=_paise(exchange),
            sebi=_paise(sebi),
            stamp=_paise(v * stamp_rate),
            gst=_paise(gst),
            dp=_paise(dp),
        )
