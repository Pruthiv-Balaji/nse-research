"""Backtest metrics. Gross and net are always reported together."""

from __future__ import annotations

import numpy as np

_TRADING_DAYS_PER_YEAR = 252
_DAYS_PER_YEAR = 365.25


def _max_drawdown(equity) -> float:
    return float((equity / equity.cummax() - 1).min())


def _sharpe(equity) -> float | None:
    """Annualised, with a zero risk-free rate. None if returns have no variation."""
    returns = equity.pct_change().dropna()
    deviation = returns.std(ddof=1)
    if not deviation > 0:
        return None
    return float(returns.mean() / deviation * np.sqrt(_TRADING_DAYS_PER_YEAR))


def compute_metrics(result) -> dict:
    equity = result.equity
    net, gross = equity["net"], equity["gross"]
    years = (equity.index[-1] - equity.index[0]).days / _DAYS_PER_YEAR
    wins = [t.net_pnl for t in result.trades if t.net_pnl > 0]
    losses = [t.net_pnl for t in result.trades if t.net_pnl <= 0]
    if hasattr(result, "window_turnover"):
        # Rupee trades restart with each window's capital, so turnover is measured per window.
        turnover = float(np.average(result.window_turnover, weights=result.window_sessions))
    else:
        turnover = sum(t.entry_value + t.exit_value for t in result.trades) / net.mean() / years
    return {
        "trades": len(result.trades),
        "win_rate": len(wins) / len(result.trades) if result.trades else None,
        "average_win": float(np.mean(wins)) if wins else None,
        "average_loss": float(np.mean(losses)) if losses else None,
        "gross_return": gross.iloc[-1] / gross.iloc[0] - 1,
        "net_return": net.iloc[-1] / net.iloc[0] - 1,
        "gross_cagr": (gross.iloc[-1] / gross.iloc[0]) ** (1 / years) - 1,
        "net_cagr": (net.iloc[-1] / net.iloc[0]) ** (1 / years) - 1,
        "max_drawdown": _max_drawdown(net),
        "gross_sharpe": _sharpe(gross),
        "net_sharpe": _sharpe(net),
        "exposure": float((equity["invested"] > 0).mean()),
        "turnover": turnover,
    }
