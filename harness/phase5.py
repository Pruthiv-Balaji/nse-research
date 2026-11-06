"""Phase 5: every strategy beside its same-universe baselines, then the holdout, once.

Run with: python -m harness.phase5 test_windows OUTFILE [--with-trendline]
          python -m harness.phase5 holdout OUTFILE [--with-trendline]

The universe is today's survivors, so results are only meaningful beside the baselines.
"""

from __future__ import annotations

import argparse
import json
import zlib
from datetime import date
from pathlib import Path

import numpy as np
import pandas as pd

from data.db import get_connection
from harness.market_data import HOLDOUT_START, load_market_data
from harness.metrics import compute_metrics
from harness.regime import market_regime
from harness.universe import UNIVERSE
from harness.walk_forward import Window, run_walk_forward, walk_forward_windows
from strategies.buy_and_hold import BuyAndHold
from strategies.ma_crossover import MovingAverageCrossover
from strategies.random_entry import RandomEntry
from strategies.range_breakout import RangeBreakout
from strategies.rsi_reversion import RsiReversion

SEED = 20261106
RANDOM_RUNS = 20
BASELINE_CAPITAL = 50_000_000  # Rs 5 crore, so whole-share rounding leaves no stock out
_TRADING_DAYS = 252
_REGIMES = ("trending", "sideways")


def holding_schedule(trades, data, start: date, end: date, rng: np.random.Generator) -> dict:
    """The trades' holding periods, each on a random session in [start, end), never the last
    because no fill could follow it."""
    sessions = data.sessions[(data.sessions >= start) & (data.sessions <= end)][:-1]
    schedule: dict = {}
    for t in trades:
        held = len(data.bars[t.symbol].loc[t.entry_date : t.exit_date])
        if not t.forced_exit:
            held -= 1  # the exit fill is the session after the last one held
        schedule.setdefault(sessions[rng.integers(len(sessions))], []).append(max(held, 1))
    return schedule


def regime_split(equity: pd.DataFrame, trades, regime: pd.Series) -> dict:
    """Annualised net return and trades in each regime. A session's return takes the label
    known at the previous session's close, and a trade the label on its signal session."""
    returns = equity["net"].pct_change().dropna()
    label_before = regime.shift(1)
    out = {}
    for name in _REGIMES:
        mine = returns[label_before.reindex(returns.index) == name]
        entries = [t for t in trades if label_before.get(t.entry_date) == name]
        out[name] = {
            "sessions": len(mine),
            "annualised_net": float((1 + mine).prod() ** (_TRADING_DAYS / len(mine)) - 1) if len(mine) else None,
            "trades": len(entries),
            "mean_net_pnl": float(np.mean([t.net_pnl for t in entries])) if entries else None,
        }
    return out


def verdict(cagr, buy_hold, random_entry, holdout, holdout_buy_hold, holdout_random, beats_both_by_regime) -> str:
    """The fixed rule from CLAUDE.md."""
    contradicted = holdout < holdout_buy_hold and holdout < holdout_random
    if cagr > buy_hold and cagr > random_entry and not contradicted:
        return "passes"
    if cagr <= buy_hold or cagr <= random_entry:
        if sum(bool(v) for v in beats_both_by_regime.values()) == 1:
            return "works only in one regime"
    return "fails"


def refuse_if_holdout_was_run(path) -> None:
    if Path(path).exists():
        raise RuntimeError(f"the holdout was already run: {path} exists")


def _strategies(with_trendline: bool) -> dict:
    strategies = {
        "ma_crossover": MovingAverageCrossover,
        "range_breakout": RangeBreakout,
        "rsi_reversion": RsiReversion,
    }
    if with_trendline:
        from strategies.trendline_break import TrendlineBreak

        strategies["trendline_break"] = TrendlineBreak
    return strategies


def _clean(metrics: dict) -> dict:
    return {k: (float(v) if isinstance(v, (float, np.floating)) else v) for k, v in metrics.items()}


def _run_set(data, windows, with_trendline: bool, regime: pd.Series | None) -> dict:
    def eligible_on_first_session(start):
        first = data.sessions[data.sessions >= start][0]
        return sum(bool(mask.at[first]) for mask in data.eligible.values())

    buy_hold = run_walk_forward(
        BuyAndHold, data, windows=windows, capital=BASELINE_CAPITAL, max_positions=eligible_on_first_session
    )
    report = {"buy_and_hold": {"metrics": _clean(compute_metrics(buy_hold))}}
    if regime is not None:
        report["buy_and_hold"]["regime"] = regime_split(buy_hold.equity, buy_hold.trades, regime)

    for name, factory in _strategies(with_trendline).items():
        result = run_walk_forward(factory, data, windows=windows)
        entry = {"metrics": _clean(compute_metrics(result))}
        if regime is not None:
            entry["regime"] = regime_split(result.equity, result.trades, regime)

        runs = []
        for run_index in range(RANDOM_RUNS):
            rng = np.random.default_rng([SEED, zlib.crc32(name.encode()), run_index])
            schedules = iter(
                holding_schedule(part.trades, data, w.test_start, w.test_end, rng)
                for part, w in zip(result.windows, windows)
            )
            runs.append(run_walk_forward(lambda: RandomEntry(next(schedules), rng), data, windows=windows))
        ordered = sorted(range(RANDOM_RUNS), key=lambda i: compute_metrics(runs[i])["net_cagr"])
        median_run = runs[ordered[RANDOM_RUNS // 2]]
        entry["random"] = {"metrics": _clean(compute_metrics(median_run))}
        if regime is not None:
            entry["random"]["regime"] = regime_split(median_run.equity, median_run.trades, regime)
        entry["random"]["net_cagr_range"] = [
            float(compute_metrics(runs[ordered[0]])["net_cagr"]),
            float(compute_metrics(runs[ordered[-1]])["net_cagr"]),
        ]
        report[name] = entry
        print(name, entry["metrics"], flush=True)
    return report


def run_test_windows(out_path: str, with_trendline: bool) -> dict:
    data = load_market_data(UNIVERSE, date(2025, 10, 31))
    regime = market_regime(data.bars, data.sessions, data.eligible)
    report = _run_set(data, walk_forward_windows(), with_trendline, regime)
    report["regime_share_trending"] = float((regime == "trending").sum() / regime.notna().sum())
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, default=str)
    return report


def run_holdout(out_path: str, with_trendline: bool) -> dict:
    refuse_if_holdout_was_run(out_path)
    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT max(date) FROM prices_raw")
        last = cur.fetchone()[0]
    data = load_market_data(UNIVERSE, last, unlock_holdout=True)
    window = Window(date(2022, 11, 1), date(2025, 10, 31), HOLDOUT_START, last)
    report = _run_set(data, [window], with_trendline, None)
    report["last_date"] = str(last)
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(report, f, indent=1, default=str)
    return report


def main() -> None:
    parser = argparse.ArgumentParser(description="Run Phase 5.")
    parser.add_argument("mode", choices=("test_windows", "holdout"))
    parser.add_argument("out_path")
    parser.add_argument("--with-trendline", action="store_true")
    args = parser.parse_args()
    (run_test_windows if args.mode == "test_windows" else run_holdout)(args.out_path, args.with_trendline)


if __name__ == "__main__":
    main()
