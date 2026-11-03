from __future__ import annotations

import argparse
import logging
import time
from collections import Counter
from datetime import date, timedelta

from data.db import get_connection
from data.ingest_prices import SeriesCollisionError, ingest_bhavcopy_for_date

# Politeness delay between network fetches. Days already in the DB are skipped
# before any request is made, so a resumed backfill costs nothing for the
# stretch it already covered.
_FETCH_DELAY_SECONDS = 0.4
# 5 attempts with 5/10/20/40 s waits (75 s) rides out the DNS and connection
# resets seen on this machine; 3 attempts at 2/4 s did not (the 2019-04-01,
# 2020-12-16 and 2021-10-22 failures in the first backfill, and three canary
# dates).
_MAX_ATTEMPTS = 5
_BACKOFF_SECONDS = 5.0

log = logging.getLogger(__name__)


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


def backfill(
    start: date,
    end: date,
    delay: float = _FETCH_DELAY_SECONDS,
    verbose: bool = True,
    ingest=ingest_bhavcopy_for_date,
    max_attempts: int = _MAX_ATTEMPTS,
    backoff: float = _BACKOFF_SECONDS,
    sleep=time.sleep,
) -> tuple[Counter, list[date]]:
    """Walk [start, end] inserting each day's bhavcopy.

    Weekends are skipped locally (NSE never trades them, and it saves ~2/7 of
    all requests); every weekday is attempted, and a day NSE has no file for
    is recorded as a non-trading day rather than an error. Each date commits
    independently, so an interrupted run resumes cleanly -- already-ingested
    dates short-circuit before any network call.

    A failing date is retried up to `max_attempts` times with exponential
    backoff, then skipped and reported in the returned failed-date list; one
    bad day never aborts the run. Re-running the same range retries them.
    """
    counts = Counter()
    failed: list[date] = []
    dt = start
    while dt <= end:
        if dt.weekday() >= 5:  # Sat/Sun
            dt += timedelta(days=1)
            continue

        result = None
        for attempt in range(1, max_attempts + 1):
            try:
                result = ingest(dt)
                break
            except Exception as exc:
                if attempt == max_attempts or isinstance(exc, SeriesCollisionError):
                    counts["error"] += 1
                    failed.append(dt)
                    log.error("%s FAILED after %d attempt(s): %r", dt, attempt, exc)
                    break  # a collision is deterministic; retrying cannot help
                else:
                    log.warning("%s attempt %d/%d failed: %r", dt, attempt, max_attempts, exc)
                    sleep(backoff * 2 ** (attempt - 1))

        if result is not None:
            counts[result.status] += 1
            if result.status == "inserted":
                counts["rows"] += result.rows
                if delay:
                    sleep(delay)
            if verbose and result.status != "already_present":
                log.info("%s %s %s", dt, result.status, result.rows or "")
                done = counts["inserted"]
                if result.status == "inserted" and done % 100 == 0:
                    log.info("progress: %d days inserted, %d rows, through %s", done, counts["rows"], dt)

        dt += timedelta(days=1)

    return counts, failed


def main() -> None:
    parser = argparse.ArgumentParser(description="Backfill NSE bhavcopy into prices_raw.")
    parser.add_argument("--start", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, type=date.fromisoformat, help="YYYY-MM-DD")
    parser.add_argument("--delay", type=float, default=_FETCH_DELAY_SECONDS)
    parser.add_argument("--log-file", default="backfill.log")
    args = parser.parse_args()

    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        handlers=[logging.StreamHandler(), logging.FileHandler(args.log_file, encoding="utf-8")],
    )

    counts, failed = backfill(args.start, args.end, delay=args.delay)

    with get_connection() as conn, conn.cursor() as cur:
        cur.execute("SELECT count(*), count(DISTINCT date) FROM prices_raw")
        total_rows, total_days = cur.fetchone()

    log.info("--- summary ---")
    for key in ("inserted", "already_present", "non_trading_day", "error", "rows"):
        log.info("%s: %d", key, counts[key])
    log.info("failed after retries: %s", [d.isoformat() for d in failed] or "none")
    log.info("prices_raw total: %d rows across %d trading days", total_rows, total_days)


if __name__ == "__main__":
    main()