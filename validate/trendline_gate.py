"""The trendline gate: after a close above a qualifying descending line, does price continue
upward more often on real prices than on random walks?

Design and pass rule are fixed in CLAUDE.md. Run with: python -m validate.trendline_gate OUTFILE
"""

from __future__ import annotations

import argparse
import json

import numpy as np

from detect.levels import atr_series
from detect.trendlines import MIN_SPAN, WINDOW, find_trendlines
from harness.market_data import load_market_data
from harness.universe import UNIVERSE
from validate.null_test import LAST_REAL_DATE, REPLICATES, ApproachCount, gate_passes, summarise_comparison
from validate.synthetic import bootstrap_series, gbm_series

SEED = 20261106
MIN_TOUCHES = 3
OUTCOME_BARS = 40
OUTCOME_ATR = 2.0


def qualifying_descending_lines(high, low, as_of: int):
    """Resistance lines on the window ending at `as_of` that strategy 3 would accept."""
    return [
        line
        for line in find_trendlines(high, low, as_of, window=WINDOW, min_span=MIN_SPAN)
        if line.kind == "resistance" and line.slope < 0 and line.touches >= MIN_TOUCHES
    ]


def is_break(high, low, close, t: int) -> bool:
    """Whether the close at `t` crosses above a qualifying line fitted up to t-1."""
    return any(
        close[t - 1] <= line.value_at(t - 1) and close[t] > line.value_at(t)
        for line in qualifying_descending_lines(high, low, t - 1)
    )


def qualifying_breaks(high, low, close) -> list[int]:
    return [t for t in range(WINDOW, len(close)) if is_break(high, low, close, t)]


def continuation(close, atr: float, t: int) -> str | None:
    """The first close within OUTCOME_BARS at least OUTCOME_ATR x ATR from close[t], or None."""
    distance = OUTCOME_ATR * atr
    for i in range(t + 1, min(t + 1 + OUTCOME_BARS, len(close))):
        if close[i] >= close[t] + distance:
            return "continuation"
        if close[i] <= close[t] - distance:
            return "failure"
    return None


def measure(high, low, close) -> dict:
    atr = atr_series(high, low, close)
    events = qualifying_breaks(high, low, close)
    count = ApproachCount()
    for t in events:
        outcome = continuation(close, atr[t], t)
        if outcome == "continuation":
            count.reversals += 1
        elif outcome == "failure":
            count.breaks += 1
    return {"events": len(events), "resolved": count.reversals + count.breaks, "hit_rate": count.hit_rate}


def run(out_path: str) -> dict:
    data = load_market_data(UNIVERSE, LAST_REAL_DATE)
    rng = np.random.default_rng(SEED)
    per_symbol = {}
    for symbol in UNIVERSE:
        f = data.bars[symbol]
        bars = tuple(f[c].to_numpy() for c in ("adj_open", "adj_high", "adj_low", "adj_close", "adj_volume"))
        row = {"bars": len(bars[3]), "real": measure(bars[1], bars[2], bars[3])}
        for name, generate in (("bootstrap", bootstrap_series), ("gbm", gbm_series)):
            runs = []
            for _ in range(REPLICATES):
                s = generate(*bars, rng)
                runs.append(measure(s.high, s.low, s.close))
            rates = [r["hit_rate"] for r in runs if r["hit_rate"] is not None]
            row[name] = {
                "events": float(np.mean([r["events"] for r in runs])),
                "resolved": float(np.mean([r["resolved"] for r in runs])),
                "hit_rate": float(np.mean(rates)) if rates else None,
            }
        per_symbol[symbol] = row
        with open(out_path, "w", encoding="utf-8") as f_out:
            json.dump({"seed": SEED, "per_symbol": per_symbol}, f_out, indent=1)
        print(symbol, row["real"], flush=True)

    comparisons = {}
    for name in ("bootstrap", "gbm"):
        rows = [
            (v["real"]["hit_rate"], v[name]["hit_rate"])
            for v in per_symbol.values()
            if v["real"]["hit_rate"] is not None and v[name]["hit_rate"] is not None
        ]
        comparisons[name] = summarise_comparison(*zip(*rows))
    report = {
        "seed": SEED,
        "replicates": REPLICATES,
        "per_symbol": per_symbol,
        "comparisons": comparisons,
        "gate_passes": gate_passes(comparisons["bootstrap"], comparisons["gbm"]),
    }
    with open(out_path, "w", encoding="utf-8") as f_out:
        json.dump(report, f_out, indent=1)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the trendline gate.")
    parser.add_argument("out_path")
    report = run(parser.parse_args().out_path)
    print("gate_passes:", report["gate_passes"])
    print(report["comparisons"])


if __name__ == "__main__":
    main()
