from __future__ import annotations

import argparse
import logging
import time
import zipfile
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
# Second pass over dates that still failed: waits this long before each of these
# attempts, to outlast a longer outage than the main pass can.
_SECOND_PASS_ATTEMPTS = 3
_SECOND_PASS_WAIT_SECONDS = 300.0
# Network failures (requests' exceptions are OSErrors) and truncated downloads.
# Anything else is a bug or a bad file: it stops the run rather than being retried.
_RETRYABLE = (OSError, zipfile.BadZipFile)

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


def record_weekend_session(dt: date, conn=None) -> None:
    """Note in special_sessions that NSE held a session on weekend day `dt`.

    Inserted unlabelled and unverified; the label is set by hand afterwards and
    an existing row is never overwritten.
    """
    owns_conn = conn is None
    conn = conn or get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO special_sessions (date, reason, reason_verified)
                VALUES (%s, 'unlabelled', false)
                ON CONFLICT (date) DO NOTHING
                """,
                (dt,),
            )
        if owns_conn:
            conn.commit()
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
    second_pass_attempts: int = _SECOND_PASS_ATTEMPTS,
    second_pass_wait: float = _SECOND_PASS_WAIT_SECONDS,
    on_weekend_session=record_weekend_session,
) -> tuple[Counter, list[date]]:
    """Walk [start, end] inserting each day's bhavcopy.

    Every calendar day is attempted, because NSE does hold special sessions on
    weekends (budget day, Muhurat, DR drills). A weekend with no matching file
    is only counted ("weekend_no_session"), not logged; one with a session is
    ingested like any day and passed to `on_weekend_session`. A weekday NSE has
    no file for is recorded as a non-trading day rather than an error. Each date commits
    independently, so an interrupted run resumes cleanly -- already-ingested
    dates short-circuit before any network call.

    A failing date is retried up to `max_attempts` times with exponential
    backoff, then skipped and reported in the returned failed-date list; one
    bad day never aborts the run. Re-running the same range retries them.

    After the main pass, every failed date gets a second pass: up to
    second_pass_attempts more attempts, each preceded by a second_pass_wait-second
    sleep, so a longer outage can pass. Only dates that still fail go in the
    returned list. A SeriesCollisionError is deterministic and is never retried.
    """
    counts = Counter()
    failed: list[date] = []
    collided: set[date] = set()

    def record(dt, result):
        weekend = dt.weekday() >= 5
        if weekend and result.status == "non_trading_day":
            counts["weekend_no_session"] += 1
            if delay:
                sleep(delay)
            return
        counts[result.status] += 1
        if result.status == "inserted":
            counts["rows"] += result.rows
            if delay:
                sleep(delay)
            if weekend:
                counts["weekend_sessions"] += 1
                on_weekend_session(dt)
                log.info("WEEKEND SESSION %s (%s): %d rows", dt, dt.strftime("%a"), result.rows)
        if verbose and result.status != "already_present":
            log.info("%s %s %s", dt, result.status, result.rows or "")
            done = counts["inserted"]
            if result.status == "inserted" and done % 100 == 0:
                log.info("progress: %d days inserted, %d rows, through %s", done, counts["rows"], dt)
    dt = start
    while dt <= end:
        result = None
        for attempt in range(1, max_attempts + 1):
            try:
                result = ingest(dt)
                break
            except SeriesCollisionError as exc:  # deterministic; retrying cannot help
                counts["error"] += 1
                failed.append(dt)
                collided.add(dt)
                log.error("%s FAILED after %d attempt(s): %r", dt, attempt, exc)
                break
            except _RETRYABLE as exc:
                if attempt == max_attempts:
                    counts["error"] += 1
                    failed.append(dt)
                    log.error("%s FAILED after %d attempt(s): %r", dt, attempt, exc)
                else:
                    log.warning("%s attempt %d/%d failed: %r", dt, attempt, max_attempts, exc)
                    sleep(backoff * 2 ** (attempt - 1))

        if result is not None:
            record(dt, result)

        dt += timedelta(days=1)

    for dt in [d for d in failed if d not in collided]:
        for attempt in range(1, second_pass_attempts + 1):
            sleep(second_pass_wait)
            try:
                result = ingest(dt)
            except SeriesCollisionError as exc:
                log.error("%s FAILED in second pass: %r", dt, exc)
                break
            except _RETRYABLE as exc:
                log.warning("%s second-pass attempt %d/%d failed: %r", dt, attempt, second_pass_attempts, exc)
                continue
            failed.remove(dt)
            counts["error"] -= 1
            log.info("%s recovered in second pass", dt)
            record(dt, result)
            break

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
    for key in ("inserted", "already_present", "non_trading_day", "not_yet_published", "weekend_no_session", "weekend_sessions", "error", "rows"):
        log.info("%s: %d", key, counts[key])
    log.info("failed after retries: %s", [d.isoformat() for d in failed] or "none")
    log.info("prices_raw total: %d rows across %d trading days", total_rows, total_days)


if __name__ == "__main__":
    main()