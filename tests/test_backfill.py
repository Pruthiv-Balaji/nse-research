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


def test_weekends_skipped_and_no_retry_on_clean_results():
    calls = []

    def ingest(dt):
        calls.append(dt)
        return IngestResult(status="non_trading_day")

    counts, failed = _run(ingest, start=date(2024, 8, 16), end=date(2024, 8, 19))
    assert calls == [date(2024, 8, 16), date(2024, 8, 19)]
    assert failed == [] and counts["non_trading_day"] == 2
