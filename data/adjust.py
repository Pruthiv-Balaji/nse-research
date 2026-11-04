from __future__ import annotations

import numpy as np
import pandas as pd

from data.db import get_connection

# "split+bonus" is one event on one ex-date carrying a single combined factor.
_SHARE_COUNT_ACTIONS = {"split", "bonus", "split+bonus", "consolidation"}


def _action_factor(action_type, ratio_from, ratio_to, dividend_amount, prev_close):
    """Multiplicative factor applied to every bar strictly before ex_date.

    Convention: ratio_from:ratio_to is old-share-count:new-share-count for
    split/bonus/consolidation (a 1:2 bonus is ratio_from=1, ratio_to=2; a 5:1
    consolidation is ratio_from=5, ratio_to=1). factor = ratio_from/ratio_to
    rescales pre-ex-date prices onto the post-ex-date share-count scale.
    Dividends use the standard total-return factor (prev_close - amount) / prev_close.
    """
    if action_type in _SHARE_COUNT_ACTIONS:
        return float(ratio_from) / float(ratio_to)
    if action_type == "dividend":
        if prev_close is None:
            raise ValueError("dividend ex-date has no earlier close to adjust against")
        if prev_close <= float(dividend_amount):
            raise ValueError(f"dividend {dividend_amount} is not below the previous close {prev_close}")
        return (prev_close - float(dividend_amount)) / prev_close
    raise ValueError(f"unknown action_type: {action_type!r}")


def _cumulative_factor(bar_dates, ex_dates, factors) -> np.ndarray:
    """Per-bar product of the factors of every action with ex_date after the bar."""
    # suffix[i] = product of factors[i:], the combined factor for a bar dated
    # strictly before ex_dates[i] given no earlier action applies.
    suffix = np.empty(len(factors))
    running = 1.0
    for i in range(len(factors) - 1, -1, -1):
        running *= factors[i]
        suffix[i] = running

    k = np.searchsorted(np.array(ex_dates), bar_dates, side="right")
    safe_k = np.clip(k, 0, len(suffix) - 1)
    return np.where(k < len(suffix), suffix[safe_k], 1.0)


def get_adjusted(symbol: str, start, end, conn=None) -> pd.DataFrame:
    """Bars for `symbol` in [start, end], back-adjusted using every corporate
    action on record for that symbol -- including ones dated after `end`,
    since a later split still back-adjusts earlier bars. prices_raw is never
    modified; the factor is recomputed on every call.

    Because later actions rescale earlier bars, an adjusted LEVEL is not what
    anyone saw on that date. Ratios between adjusted bars are. So adj_* columns
    are only for scale-invariant work (returns, moving averages, ATR, RSI, pivots,
    lines, volume ratios); anything in rupees uses the raw open/high/low/close and
    volume columns. See the price-basis rule in CLAUDE.md.

    `conn` may be supplied to run inside an existing transaction (tests do
    this); otherwise a connection is opened and closed internally.

    Every row also carries `corporate_actions_checked_at` and
    `corporate_actions_coverage_verified`, sourced from `symbols`. Coverage
    is currently unverified for every symbol (bulk corporate-actions
    ingest is deferred -- see CLAUDE.md Phase 1 open items), so callers
    must not treat an empty `corporate_actions` table as proof a symbol
    never split or paid a dividend.
    """
    owns_conn = conn is None
    conn = conn or get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT date, open, high, low, close, volume, series
                FROM prices_raw
                WHERE symbol = %s AND date BETWEEN %s AND %s
                ORDER BY date
                """,
                (symbol, start, end),
            )
            price_rows = cur.fetchall()
            price_cols = [d.name for d in cur.description]

            cur.execute(
                """
                SELECT ex_date, action_type, ratio_from, ratio_to, dividend_amount
                FROM corporate_actions
                WHERE symbol = %s
                ORDER BY ex_date
                """,
                (symbol,),
            )
            action_rows = cur.fetchall()

            cur.execute(
                "SELECT date, close FROM prices_raw WHERE symbol = %s ORDER BY date",
                (symbol,),
            )
            all_closes = cur.fetchall()

            cur.execute(
                "SELECT corporate_actions_checked_at FROM symbols WHERE symbol = %s",
                (symbol,),
            )
            symbol_row = cur.fetchone()
    finally:
        if owns_conn:
            conn.close()

    # NULL (including a missing symbols row) means "we have never verified this
    # symbol's corporate-action history", not "this symbol has no actions". See
    # CLAUDE.md Phase 1 open items -- callers must not conflate the two.
    corporate_actions_checked_at = symbol_row[0] if symbol_row else None
    corporate_actions_coverage_verified = corporate_actions_checked_at is not None

    prices = pd.DataFrame(price_rows, columns=price_cols)
    if prices.empty:
        for col in ("adj_factor", "adj_open", "adj_high", "adj_low", "adj_close", "adj_volume"):
            prices[col] = pd.Series(dtype=float)
        prices["corporate_actions_checked_at"] = pd.Series(dtype=object)
        prices["corporate_actions_coverage_verified"] = pd.Series(dtype=bool)
        return prices

    if not action_rows:
        prices["adj_factor"] = 1.0
        share_factor = 1.0
    else:
        close_by_date = {d: float(c) for d, c in all_closes}
        dates_sorted = sorted(close_by_date)

        def prev_close(ex_date):
            idx = np.searchsorted(dates_sorted, ex_date)
            return close_by_date[dates_sorted[idx - 1]] if idx > 0 else None

        ex_dates = []
        factors = []
        share_factors = []
        for ex_date, action_type, ratio_from, ratio_to, dividend_amount in action_rows:
            factor = _action_factor(action_type, ratio_from, ratio_to, dividend_amount, prev_close(ex_date))
            ex_dates.append(ex_date)
            factors.append(factor)
            share_factors.append(factor if action_type in _SHARE_COUNT_ACTIONS else 1.0)

        bar_dates = prices["date"].to_numpy()
        prices["adj_factor"] = _cumulative_factor(bar_dates, ex_dates, factors)
        share_factor = _cumulative_factor(bar_dates, ex_dates, share_factors)

    for raw_col, adj_col in (
        ("open", "adj_open"),
        ("high", "adj_high"),
        ("low", "adj_low"),
        ("close", "adj_close"),
    ):
        prices[adj_col] = prices[raw_col].astype(float) * prices["adj_factor"]
    # Volume moves opposite to price, and only with the share count: a cash
    # dividend changes the price scale but not how many shares traded.
    prices["adj_volume"] = prices["volume"].astype(float) / share_factor

    prices["corporate_actions_checked_at"] = corporate_actions_checked_at
    prices["corporate_actions_coverage_verified"] = corporate_actions_coverage_verified

    return prices
