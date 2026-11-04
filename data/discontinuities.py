from __future__ import annotations

import argparse
import math
from datetime import date
from fractions import Fraction

import pandas as pd

from data.db import get_connection

# A one-session close-to-close move outside [LOW, HIGH] is too large for an
# ordinary day (exchange price bands are +-20% or tighter for most names), so it
# is flagged as a suspected unadjusted corporate action. This is a candidate
# detector, NOT corporate-action coverage: it cannot see dividends, rights or
# small-ratio actions, cannot tell a split from a demerger or a crash, and never
# sets symbols.corporate_actions_checked_at.
LOW = 0.8
HIGH = 1.25

# Ratios a bonus, split or consolidation can produce: a/b with a, b in 1..10.
_CLEAN_FRACTIONS = sorted(
    {Fraction(a, b) for a in range(1, 11) for b in range(1, 11) if a != b}
)


def nearest_clean_fraction(ratio: float) -> str:
    """The a/b (a, b in 1..10) closest to `ratio` on a log scale, e.g. '1/2'."""
    best = min(_CLEAN_FRACTIONS, key=lambda f: abs(math.log(float(f)) - math.log(ratio)))
    return f"{best.numerator}/{best.denominator}"


def find_discontinuities(
    as_of, symbols=None, low: float = LOW, high: float = HIGH, conn=None
) -> pd.DataFrame:
    """One row per session whose close is outside [low, high] x the symbol's
    previous close, using only bars dated <= `as_of`.

    The previous close is the symbol's last traded session, however far back --
    not the previous calendar session -- so an illiquid name that skipped days
    is compared with its own last bar. `volume_vs_5_session_median` is that
    day's volume over the median of the symbol's own 5 preceding bars. A symbol's
    first bar has no prior and is never returned. Read-only.
    """
    owns_conn = conn is None
    conn = conn or get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                WITH t AS (
                  SELECT symbol, date, close, volume, series,
                         lag(close) OVER w AS prior_close,
                         lag(date) OVER w AS prior_date
                  FROM prices_raw
                  WHERE date <= %(as_of)s AND (%(symbols)s::text[] IS NULL OR symbol = ANY(%(symbols)s))
                  WINDOW w AS (PARTITION BY symbol ORDER BY date)
                )
                SELECT t.symbol, t.date, t.prior_date, t.prior_close, t.close,
                       t.close / t.prior_close AS ratio,
                       t.volume / NULLIF((
                         SELECT percentile_cont(0.5) WITHIN GROUP (ORDER BY v.volume)
                         FROM (SELECT volume FROM prices_raw p
                               WHERE p.symbol = t.symbol AND p.date < t.date
                               ORDER BY p.date DESC LIMIT 5) v
                       ), 0) AS volume_vs_5_session_median
                FROM t
                WHERE t.prior_close > 0 AND (t.close / t.prior_close < %(low)s OR t.close / t.prior_close > %(high)s)
                ORDER BY t.symbol, t.date
                """,
                {"as_of": as_of, "symbols": list(symbols) if symbols is not None else None, "low": low, "high": high},
            )
            cols = [d.name for d in cur.description]
            df = pd.DataFrame(cur.fetchall(), columns=cols)
    finally:
        if owns_conn:
            conn.close()

    for col in ("prior_close", "close", "ratio", "volume_vs_5_session_median"):
        df[col] = df[col].astype(float)
    df.insert(df.columns.get_loc("ratio") + 1, "nearest_clean_fraction", [nearest_clean_fraction(r) for r in df["ratio"]])
    return df


def write_candidates(df: pd.DataFrame, path) -> None:
    """Write discontinuities as a candidate file for hand confirmation, with the
    empty columns data/ingest_corporate_actions.py reads back."""
    out = df.copy()
    for col in ("action_type", "ratio_from", "ratio_to", "source_url", "confirmed", "note"):
        out[col] = ""
    out.to_csv(path, index=False, float_format="%.4f")


def main() -> None:
    parser = argparse.ArgumentParser(description="Write a corporate-actions candidate file for hand confirmation.")
    parser.add_argument("--as-of", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    parser.add_argument("--out", required=True, help="CSV path, outside the repo")
    parser.add_argument("--low", type=float, default=LOW, help="flag a close below this times the prior close")
    parser.add_argument("--high", type=float, default=HIGH, help="flag a close above this times the prior close")
    parser.add_argument("symbols", nargs="+")
    args = parser.parse_args()
    write_candidates(find_discontinuities(args.as_of, args.symbols, args.low, args.high), args.out)


if __name__ == "__main__":
    main()
