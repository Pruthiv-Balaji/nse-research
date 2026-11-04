"""The Phase 4 gate: does the detector find more on real prices than on random walks?

Design and pass rule are fixed in CLAUDE.md. Run with: python -m validate.null_test OUTFILE
"""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from datetime import date

import numpy as np
from scipy.stats import wilcoxon

from detect.levels import LOOKBACK, atr_series, pivot_cluster_levels, volume_profile_levels
from harness.market_data import load_market_data
from harness.universe import UNIVERSE
from validate.synthetic import bootstrap_series, gbm_series

SEED = 20261104
REPLICATES = 20
SAMPLE_EVERY = 21
LAST_REAL_DATE = date(2025, 10, 31)

APPROACH_BARS = 63
APPROACH_BAND_ATR = 0.25
RESOLVE_BARS = 20
RESOLVE_ATR = 1.0

PASS_MEDIAN_ADVANTAGE = 0.02
PASS_P_VALUE = 0.01


@dataclass
class ApproachCount:
    reversals: int = 0
    breaks: int = 0

    @property
    def hit_rate(self) -> float | None:
        total = self.reversals + self.breaks
        return self.reversals / total if total else None


def count_approaches(high, low, close, level: float, atr: float, t: int) -> str | None:
    """What happens to `level` after bar `t`: "reversal", "break", or None if it is not
    approached within APPROACH_BARS or not resolved within RESOLVE_BARS after that."""
    above = close[t] > level
    band = APPROACH_BAND_ATR * atr
    move = RESOLVE_ATR * atr
    for touch in range(t + 1, min(t + 1 + APPROACH_BARS, len(close))):
        if low[touch] <= level + band and high[touch] >= level - band:
            for i in range(touch + 1, min(touch + 1 + RESOLVE_BARS, len(close))):
                if (above and close[i] >= level + move) or (not above and close[i] <= level - move):
                    return "reversal"
                if (above and close[i] <= level - move) or (not above and close[i] >= level + move):
                    return "break"
            return None
    return None


def measure(high, low, close, volume) -> dict:
    """Levels per sampled date, touches per level and hit rate, for each detector."""
    atr = atr_series(high, low, close)
    out = {}
    for name, detector in (("pivot_cluster", pivot_cluster_levels), ("volume_profile", volume_profile_levels)):
        dates = levels_found = touches = 0
        count = ApproachCount()
        for t in range(LOOKBACK, len(close) - 1, SAMPLE_EVERY):
            found = detector(high, low, close, volume, t)
            dates += 1
            levels_found += len(found)
            touches += sum(level.touches for level in found)
            for level in found:
                outcome = count_approaches(high, low, close, level.price, atr[t], t)
                if outcome == "reversal":
                    count.reversals += 1
                elif outcome == "break":
                    count.breaks += 1
        out[name] = {
            "levels_per_date": levels_found / dates if dates else None,
            "touches_per_level": touches / levels_found if levels_found else None,
            "hit_rate": count.hit_rate,
            "events": count.reversals + count.breaks,
        }
    return out


def summarise_comparison(real, synthetic) -> dict:
    """Paired across symbols: distribution of each side, and a two-sided Wilcoxon test."""
    real, synthetic = np.asarray(real, dtype=float), np.asarray(synthetic, dtype=float)
    difference = real - synthetic
    return {
        "n": len(real),
        "real_quartiles": tuple(float(q) for q in np.quantile(real, [0.25, 0.5, 0.75])),
        "synthetic_quartiles": tuple(float(q) for q in np.quantile(synthetic, [0.25, 0.5, 0.75])),
        "median_difference": float(np.median(difference)),
        "share_real_higher": float(np.mean(difference > 0)),
        "p_value": float(wilcoxon(difference).pvalue),
    }


def gate_passes(bootstrap: dict, gbm: dict) -> bool:
    """The fixed pass rule, on pivot-cluster hit rate, against both generators."""
    return all(
        s["median_difference"] >= PASS_MEDIAN_ADVANTAGE and s["p_value"] < PASS_P_VALUE for s in (bootstrap, gbm)
    )


def _mean_of(replicates: list[dict], detector: str, metric: str) -> float | None:
    values = [r[detector][metric] for r in replicates if r[detector][metric] is not None]
    return float(np.mean(values)) if values else None


def run(out_path: str) -> dict:
    data = load_market_data(UNIVERSE, LAST_REAL_DATE)
    rng = np.random.default_rng(SEED)
    per_symbol = {}
    for symbol in UNIVERSE:
        f = data.bars[symbol]
        bars = tuple(f[c].to_numpy() for c in ("adj_open", "adj_high", "adj_low", "adj_close", "adj_volume"))
        _, high, low, close, volume = bars
        real = measure(high, low, close, volume)
        runs = {"bootstrap": [], "gbm": []}
        for name, generate in (("bootstrap", bootstrap_series), ("gbm", gbm_series)):
            for _ in range(REPLICATES):
                s = generate(*bars, rng)
                runs[name].append(measure(s.high, s.low, s.close, s.volume))
        per_symbol[symbol] = {
            "bars": len(close),
            "real": real,
            **{
                name: {
                    d: {m: _mean_of(reps, d, m) for m in ("levels_per_date", "touches_per_level", "hit_rate", "events")}
                    for d in ("pivot_cluster", "volume_profile")
                }
                for name, reps in runs.items()
            },
        }

    comparisons = {}
    for detector in ("pivot_cluster", "volume_profile"):
        for metric in ("levels_per_date", "touches_per_level", "hit_rate"):
            for name in ("bootstrap", "gbm"):
                rows = [
                    (v["real"][detector][metric], v[name][detector][metric])
                    for v in per_symbol.values()
                    if v["real"][detector][metric] is not None and v[name][detector][metric] is not None
                ]
                comparisons[f"{detector}.{metric}.{name}"] = summarise_comparison(*zip(*rows))
    report = {
        "seed": SEED,
        "replicates": REPLICATES,
        "symbols": len(per_symbol),
        "per_symbol": per_symbol,
        "comparisons": comparisons,
        "gate_passes": gate_passes(
            comparisons["pivot_cluster.hit_rate.bootstrap"], comparisons["pivot_cluster.hit_rate.gbm"]
        ),
    }
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the Phase 4 random-walk gate.")
    parser.add_argument("out_path")
    report = run(parser.parse_args().out_path)
    print("gate_passes:", report["gate_passes"])
    for key, value in report["comparisons"].items():
        print(key, {k: round(v, 4) if isinstance(v, float) else v for k, v in value.items()})


if __name__ == "__main__":
    main()
