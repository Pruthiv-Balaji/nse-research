import zipfile
from datetime import date

import pytest

from data.backfill import backfill, record_weekend_session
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


def test_a_programming_error_stops_the_run_instead_of_being_retried():
    calls = []

    def ingest(dt):
        calls.append(dt)
        raise TypeError("a bug, not a network failure")

    with pytest.raises(TypeError, match="a bug"):
        _run(ingest)
    assert calls == [date(2024, 8, 12)]  # one call: no retry, no next date


def test_an_unrecognised_file_stops_the_run_instead_of_being_retried():
    calls = []

    def ingest(dt):
        calls.append(dt)
        raise ValueError("unrecognised bhavcopy date")

    with pytest.raises(ValueError, match="unrecognised"):
        _run(ingest)
    assert len(calls) == 1


def test_truncated_download_is_retried():
    calls = []

    def ingest(dt):
        calls.append(dt)
        if len(calls) == 1:
            raise zipfile.BadZipFile("truncated")
        return IngestResult(status="inserted", rows=10)

    counts, failed = _run(ingest, end=date(2024, 8, 12))
    assert calls == [date(2024, 8, 12), date(2024, 8, 12)]
    assert failed == [] and counts["inserted"] == 1


def test_collision_found_in_the_second_pass_stays_failed_and_stops_retrying():
    calls = []

    def ingest(dt):
        calls.append(dt)
        if dt != date(2024, 8, 14):
            return IngestResult(status="inserted", rows=10)
        if calls.count(dt) <= 2:
            raise ConnectionError("outage")
        raise SeriesCollisionError("ABC in EQ and BE")

    counts, failed, sleeps = _run_with_sleeps(ingest, second_pass_attempts=3, second_pass_wait=300)
    assert failed == [date(2024, 8, 14)]
    assert calls.count(date(2024, 8, 14)) == 3  # 2 main-pass attempts + 1 second-pass attempt
    assert sleeps.count(300) == 1


def test_not_yet_published_is_counted_apart_from_non_trading_days():
    def ingest(dt):
        return IngestResult(status="not_yet_published")

    counts, failed = _run(ingest, start=date(2024, 8, 12), end=date(2024, 8, 12))
    assert counts["not_yet_published"] == 1
    assert counts["non_trading_day"] == 0
    assert failed == []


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


def test_record_weekend_session_is_idempotent_and_keeps_an_existing_label(db_conn):
    dt = date(2099, 1, 3)
    record_weekend_session(dt, conn=db_conn)
    with db_conn.cursor() as cur:
        cur.execute("SELECT reason, reason_verified FROM special_sessions WHERE date = %s", (dt,))
        assert cur.fetchall() == [("unlabelled", False)]
        cur.execute("UPDATE special_sessions SET reason = 'budget', reason_verified = true WHERE date = %s", (dt,))
    record_weekend_session(dt, conn=db_conn)
    with db_conn.cursor() as cur:
        cur.execute("SELECT reason, reason_verified FROM special_sessions WHERE date = %s", (dt,))
        assert cur.fetchall() == [("budget", True)]
