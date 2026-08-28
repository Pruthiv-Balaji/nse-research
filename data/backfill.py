from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from datetime import date, timedelta

from data.db import get_connection
from data.ingest_prices import ingest_bhavcopy_for_date

# Politeness delay between network fetches. Days already in the DB are skipped
# before any request is made, so a resumed backfill costs nothing for the
# stretch it already covered.
_FETCH_DELAY_SECONDS = 0.4


def trading_days_ingested(conn=None) -> set[date]:
    """Dates with at least one bar in prices_raw -- i.e. the trading calendar
    as derived from bhavcopy availability. There is no separate holiday
    source (see CLAUDE.md Phase 1 open items).
    """
    owns_conn = conn is None
    conn = conn or get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT DISTINCT date FROM prices_raw")
            return {r[0] for r in cur.fetchall()}
    finally:
        if owns_conn:
            conn.close()


def backfill(start: date, end: date, delay: float = _FETCH_DELAY_SECONDS, verbose: bool = True) -> Counter:
    """Walk [start, end] inserting each day's bhavcopy.

    Weekends are skipped locally (NSE never trades them, and it saves ~2/7 of
    all requests); every weekday is attempted, and a day NSE has no file for
    is recorded as a non-trading day rather than an error. Each date commits
    independently, so an interrupted run resumes cleanly -- already-ingested
    dates short-circuit before any network call.
    """
    counts = Counter()
    dt = start
    while dt <= end:
        if dt.weekday() >= 5:  # Sat/Sun
            dt += timedelta(days=1)
            continue

        try:
            result = ingest_bhavcopy_for_date(dt)
            counts[result.status] += 1
            if result.status == "inserted":
                counts["rows"] += result.rows
                if delay:
                    time.sleep(delay)
            if verbose and result.status != "already_present":
                print(f"{dt} {result.status} {result.rows or ''}".rstrip(), flush=True)
        except Exception as exc:  # keep going; a single bad day must not kill a long backfill
            counts["error"] += 1
            print(f"{dt} ERROR {exc!r}", file=sys.stderr, flush=True)

        dt += timedelta(days=1)

    return counts


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill NSE bhavcopy into prices_raw.")
    parser.add_argument("--start", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    parser.add_argument("--delay", type=float, default=_FETCH_DELAY_SECONDS)
    args = parser.parse_args()

    counts = backfill(args.start, args.end, delay=args.delay)
    print("\n--- summary ---")
    for key in ("inserted", "already_present", "non_trading_day", "error", "rows"):
        print(f"{key}: {counts[key]}")


if __name__ == "__main__":
    main()
