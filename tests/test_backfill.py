from datetime import date

from data.backfill import backfill
from data.ingest_prices import IngestResult, SeriesCollisionError


def _run(ingest, start=date(2024, 8, 12), end=date(2024, 8, 16), max_attempts=3):
    return backfill(
        start, end, delay=0, verbose=False, ingest=ingest,
        max_attempts=max_attempts, backoff=0, sleep=lambda s: None,
    )


def test_transient_failure_is_retried_then_succeeds():
    calls = {}

    def ingest(dt):
        calls[dt] = calls.get(dt, 0) + 1
        if dt == date(2024, 8, 13) and calls[dt] < 3:
            raise ConnectionError("blip")
        return IngestResult(status="inserted", rows=10)

    counts, failed = _run(ingest)
    assert calls[date(2024, 8, 13)] == 3
    assert failed == []
    assert counts["inserted"] == 5 and counts["error"] == 0


def test_persistent_failure_is_skipped_not_fatal():
    def ingest(dt):
        if dt == date(2024, 8, 14):
            raise ConnectionError("down")
        return IngestResult(status="inserted", rows=10)

    counts, failed = _run(ingest)
    assert failed == [date(2024, 8, 14)]
    assert counts["inserted"] == 4 and counts["error"] == 1


def _run_with_sleeps(ingest, **kw):
    sleeps = []
    counts, failed = backfill(
        date(2024, 8, 12), date(2024, 8, 16), delay=0, verbose=False, ingest=ingest,
        max_attempts=2, backoff=1, sleep=sleeps.append, **kw,
    )
    return counts, failed, sleeps


def test_second_pass_recovers_a_date_that_failed_the_main_pass():
    calls = {}

    def ingest(dt):
        calls[dt] = calls.get(dt, 0) + 1
        # main pass uses 2 attempts; the 3rd call (first second-pass attempt) succeeds
        if dt == date(2024, 8, 14) and calls[dt] < 3:
            raise ConnectionError("outage")
        return IngestResult(status="inserted", rows=10)

    counts, failed, sleeps = _run_with_sleeps(ingest, second_pass_attempts=3, second_pass_wait=300)
    assert failed == []
    assert counts["error"] == 0 and counts["inserted"] == 5 and counts["rows"] == 50
    assert 300 in sleeps  # waited before the second-pass attempt


def test_date_failing_every_attempt_stays_in_final_failed_list():
    calls = []

    def ingest(dt):
        if dt == date(2024, 8, 14):
            calls.append(dt)
            raise ConnectionError("down for good")
        return IngestResult(status="inserted", rows=10)

    counts, failed, sleeps = _run_with_sleeps(ingest, second_pass_attempts=3, second_pass_wait=300)
    assert failed == [date(2024, 8, 14)]
    assert len(calls) == 2 + 3  # main pass attempts + second pass attempts
    assert sleeps.count(300) == 3
    assert counts["error"] == 1 and counts["inserted"] == 4


def test_collision_is_excluded_from_the_second_pass():
    calls = []

    def ingest(dt):
        if dt == date(2024, 8, 14):
            calls.append(dt)
            raise SeriesCollisionError("ABC in EQ and BE")
        return IngestResult(status="inserted", rows=10)

    counts, failed, sleeps = _run_with_sleeps(ingest, second_pass_attempts=3, second_pass_wait=300)
    assert calls == [date(2024, 8, 14)]  # exactly one call, ever
    assert failed == [date(2024, 8, 14)]
    assert 300 not in sleeps


def test_series_collision_is_not_retried_and_is_reported():
    calls = []

    def ingest(dt):
        calls.append(dt)
        if dt == date(2024, 8, 14):
            raise SeriesCollisionError("ABC in EQ and BE")
        return IngestResult(status="inserted", rows=10)

    counts, failed = _run(ingest)
    assert calls.count(date(2024, 8, 14)) == 1  # deterministic: retrying cannot help
    assert failed == [date(2024, 8, 14)]


def test_weekends_are_attempted_and_a_miss_is_counted_separately():
    calls = []

    def ingest(dt):
        calls.append(dt)
        return IngestResult(status="non_trading_day")

    counts, failed = _run(ingest, start=date(2024, 8, 16), end=date(2024, 8, 19))
    assert calls == [date(2024, 8, 16), date(2024, 8, 17), date(2024, 8, 18), date(2024, 8, 19)]
    assert failed == []
    assert counts["non_trading_day"] == 2  # Fri + Mon
    assert counts["weekend_no_session"] == 2  # Sat + Sun, kept out of the weekday count


def test_weekend_session_is_reported_to_the_callback_and_weekdays_are_not():
    def ingest(dt):
        return IngestResult(status="inserted", rows=10)

    found = []
    backfill(
        date(2024, 8, 16), date(2024, 8, 19), delay=0, verbose=False, ingest=ingest,
        backoff=0, sleep=lambda s: None, on_weekend_session=found.append,
    )
    assert found == [date(2024, 8, 17), date(2024, 8, 18)]


def test_record_weekend_session_is_idempotent_and_keeps_an_existing_label():
    from data.backfill import record_weekend_session
    from data.db import get_connection

    dt = date(2099, 1, 3)
    conn = get_connection()
    try:
        record_weekend_session(dt, conn=conn)
        with conn.cursor() as cur:
            cur.execute("UPDATE special_sessions SET reason = 'budget', reason_verified = true WHERE date = %s", (dt,))
        record_weekend_session(dt, conn=conn)
        with conn.cursor() as cur:
            cur.execute("SELECT reason, reason_verified FROM special_sessions WHERE date = %s", (dt,))
            assert cur.fetchall() == [("budget", True)]
    finally:
        conn.rollback()
        conn.close()
