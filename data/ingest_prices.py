from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import pandas as pd
from jugaad_data.nse import NSEArchives

from data.db import get_connection

# NSE circular 62424 (2024-06-12) retired the old cm*.csv.zip bhavcopy format
# effective 2024-07-08; the last old-format trading day was 2024-07-05.
# Verified directly against nsearchives.nseindia.com: old format 200s through
# 2024-07-05 and 404s/BadZipFile's from 2024-07-08 onward, while the
# sec_bhavdata_full_* endpoint used below for the new era has served a stable
# column layout continuously from 2020-01-02 to today.
_OLD_FORMAT_CUTOVER = date(2024, 7, 8)

# Series kept per bar and recorded in prices_raw.series. BE (trade-for-trade)
# and BZ (non-compliant) names skew distressed, so dropping them biases the
# universe toward survivors. Every other series (SM/ST SME platform, GB/GS
# bonds, N* notes, ...) is deliberately excluded.
_INGESTED_SERIES = ("EQ", "BE", "BZ")

_IST = timezone(timedelta(hours=5, minutes=30))


class SeriesCollisionError(ValueError):
    """A symbol appears in more than one ingested series (or twice) in one file.

    (symbol, date) is the primary key, so ON CONFLICT DO NOTHING would drop the
    extra row silently. Surfaced instead so the date can be inspected.
    """


@dataclass
class IngestResult:
    status: str  # "inserted" | "already_present" | "non_trading_day" | "not_yet_published"
    rows: int = 0


def _unzip_first_file(content: bytes) -> str:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = zf.namelist()[0]
        with zf.open(name) as fp:
            return fp.read().decode("utf-8")


def _fetch_old_format(archives: NSEArchives, dt: date) -> str | None:
    r = archives.get("bhavcopy", yyyy=dt.year, MMM=dt.strftime("%b").upper(), dd=dt.strftime("%d"))
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return _unzip_first_file(r.content)


def _fetch_new_format(archives: NSEArchives, dt: date) -> str | None:
    r = archives.get("bhavcopy_full", yyyy=dt.year, mm=dt.strftime("%m"), dd=dt.strftime("%d"))
    if r.status_code == 404:
        return None
    r.raise_for_status()
    return r.text


def _default_fetch(dt: date) -> str | None:
    archives = NSEArchives()
    if dt < _OLD_FORMAT_CUTOVER:
        return _fetch_old_format(archives, dt)
    return _fetch_new_format(archives, dt)


def _clean_symbol_series(df: pd.DataFrame) -> pd.DataFrame:
    df.columns = df.columns.str.strip()
    df["SYMBOL"] = df["SYMBOL"].str.strip()
    df["SERIES"] = df["SERIES"].str.strip()
    return df[df["SERIES"].isin(_INGESTED_SERIES)]


# NSE is not consistent about how it renders the date inside old-format
# bhavcopy files. Most use a four-digit year ('06-JAN-2020'), but at least
# one day -- 2020-07-13, whose every row reads '13-Jul-20' -- uses two.
# strptime's %b is already case-insensitive, so month casing needs no
# special handling. Two-digit years are ambiguous in principle, but harmless
# here: the parsed date is validated against the requested date by the
# caller, so a misparse degrades to "non-trading day" rather than to
# mis-dated bars.
_FILE_DATE_FORMATS = ("%d-%b-%Y", "%d-%b-%y")


def _file_date(df: pd.DataFrame, column: str) -> date:
    """The trading date the file itself claims, read from its date column."""
    raw = str(df[column].iloc[0]).strip()
    for fmt in _FILE_DATE_FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"unrecognised bhavcopy date {raw!r} in column {column}")


def _parse_old_format(text: str) -> tuple[pd.DataFrame, date]:
    raw = pd.read_csv(io.StringIO(text), skipinitialspace=True)
    raw.columns = raw.columns.str.strip()
    file_date = _file_date(raw, "TIMESTAMP")
    df = _clean_symbol_series(raw)
    bars = pd.DataFrame(
        {
            "symbol": df["SYMBOL"],
            "open": df["OPEN"],
            "high": df["HIGH"],
            "low": df["LOW"],
            "close": df["CLOSE"],
            "volume": df["TOTTRDQTY"],
            "series": df["SERIES"],
        }
    )
    return bars, file_date


def _parse_new_format(text: str) -> tuple[pd.DataFrame, date]:
    raw = pd.read_csv(io.StringIO(text), skipinitialspace=True)
    raw.columns = raw.columns.str.strip()
    file_date = _file_date(raw, "DATE1")
    df = _clean_symbol_series(raw)
    bars = pd.DataFrame(
        {
            "symbol": df["SYMBOL"],
            "open": df["OPEN_PRICE"],
            "high": df["HIGH_PRICE"],
            "low": df["LOW_PRICE"],
            "close": df["CLOSE_PRICE"],
            "volume": df["TTL_TRD_QNTY"],
            "series": df["SERIES"],
        }
    )
    return bars, file_date


def _today_ist() -> date:
    return datetime.now(_IST).date()


def ingest_bhavcopy_for_date(dt: date, conn=None, fetch=None, today: date | None = None) -> IngestResult:
    """Fetch + store one day's EQ/BE/BZ-series bhavcopy into prices_raw.

    Idempotent: if prices_raw already holds a BE or BZ row for `dt`, the
    network fetch is skipped entirely and "already_present" is returned. That
    short-circuit is only safe because a day's rows are inserted in a single
    transaction (rollback on any failure) -- so "a BE/BZ row exists for this
    date" always means "this date was ingested under the all-series rule",
    never a partial write. An EQ-only date (ingested before BE/BZ were kept)
    does not count: it is re-fetched and gains its BE/BZ rows, while the
    existing EQ rows are left untouched (ON CONFLICT DO NOTHING -- prices_raw
    is append-only). A date that genuinely has no BE/BZ rows is simply
    re-fetched on each run, which is harmless.

    `rows` in the result is the number of rows actually inserted, not the
    number in the file. Raises SeriesCollisionError, writing nothing, if a
    symbol appears more than once in the file. Commits only a connection it
    opened itself; closing it on an error discards the uncommitted day. An
    injected connection's transaction belongs to the caller.

    Returns "non_trading_day" (not an error) when NSE has no bhavcopy for
    `dt` -- the trading calendar is derived from bhavcopy availability itself,
    not a separate holiday source (see CLAUDE.md Phase 1 open items: the
    holiday-master API sits behind the same Akamai wall as corporate actions).
    "Availability" means the file NSE returns actually carries `dt` inside it:
    a holiday request comes back 200 with the *previous* session's file, so
    the internal date is checked and a mismatch counts as a non-trading day.
    The exception is `dt` on or after today (IST, or `today` if given): the file
    may simply not be out yet, so the status is "not_yet_published". Neither
    status writes a row, so a later run tries the date again.
    """
    fetch = fetch or _default_fetch
    owns_conn = conn is None
    conn = conn or get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute(
                "SELECT 1 FROM prices_raw WHERE date = %s AND series IN ('BE', 'BZ') LIMIT 1",
                (dt,),
            )
            if cur.fetchone() is not None:
                return IngestResult(status="already_present")

        # NSE publishes in the evening IST, so no file for today says nothing
        # about whether today is a trading day.
        no_file = "not_yet_published" if dt >= (today or _today_ist()) else "non_trading_day"

        text = fetch(dt)
        if text is None:
            return IngestResult(status=no_file)

        parse = _parse_old_format if dt < _OLD_FORMAT_CUTOVER else _parse_new_format
        bars, file_date = parse(text)

        # A holiday request does NOT 404 -- NSE serves the previous trading
        # day's file with its original date inside (verified: requesting
        # 2024-08-15, Independence Day, returns a file whose DATE1 reads
        # 14-Aug-2024). Trusting the HTTP 200 would stamp those bars with the
        # holiday date and fabricate a phantom trading day that duplicates the
        # prior session. The file's own date is the authority, not the URL.
        if file_date != dt:
            return IngestResult(status=no_file)

        dup = bars[bars.duplicated("symbol", keep=False)]
        if not dup.empty:
            detail = sorted(set(zip(dup["symbol"], dup["series"])))
            raise SeriesCollisionError(f"{dt}: symbol repeated within one bhavcopy file: {detail}")

        rows = [
            (r.symbol, dt, float(r.open), float(r.high), float(r.low), float(r.close), int(r.volume), r.series)
            for r in bars.itertuples(index=False)
        ]

        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (symbol, date) DO NOTHING
                """,
                rows,
            )
            inserted = cur.rowcount
        if owns_conn:
            conn.commit()

        return IngestResult(status="inserted", rows=inserted)
    finally:
        if owns_conn:
            conn.close()
