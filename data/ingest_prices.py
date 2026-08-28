from __future__ import annotations

import io
import zipfile
from dataclasses import dataclass
from datetime import date, datetime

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

_EQUITY_SERIES = {"EQ"}


@dataclass
class IngestResult:
    status: str  # "inserted" | "already_present" | "non_trading_day"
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
    return df[df["SERIES"].isin(_EQUITY_SERIES)]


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
        }
    )
    return bars, file_date


def ingest_bhavcopy_for_date(dt: date, conn=None, fetch=None) -> IngestResult:
    """Fetch + store one day's EQ-series bhavcopy into prices_raw.

    Idempotent: if prices_raw already has any row for `dt`, the network fetch
    is skipped entirely and "already_present" is returned. That short-circuit
    is only safe because a day's rows are inserted in a single transaction
    (rollback on any failure) -- so "a row exists for this date" always means
    "this date is fully ingested", never a partial write.

    Returns "non_trading_day" (not an error) when NSE has no bhavcopy for
    `dt` -- the trading calendar is derived from bhavcopy availability itself,
    not a separate holiday source (see CLAUDE.md Phase 1 open items: the
    holiday-master API sits behind the same Akamai wall as corporate actions).
    "Availability" means the file NSE returns actually carries `dt` inside it:
    a holiday request comes back 200 with the *previous* session's file, so
    the internal date is checked and a mismatch counts as a non-trading day.
    """
    fetch = fetch or _default_fetch
    owns_conn = conn is None
    conn = conn or get_connection()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM prices_raw WHERE date = %s LIMIT 1", (dt,))
            if cur.fetchone() is not None:
                return IngestResult(status="already_present")

        text = fetch(dt)
        if text is None:
            return IngestResult(status="non_trading_day")

        parse = _parse_old_format if dt < _OLD_FORMAT_CUTOVER else _parse_new_format
        bars, file_date = parse(text)

        # A holiday request does NOT 404 -- NSE serves the previous trading
        # day's file with its original date inside (verified: requesting
        # 2024-08-15, Independence Day, returns a file whose DATE1 reads
        # 14-Aug-2024). Trusting the HTTP 200 would stamp those bars with the
        # holiday date and fabricate a phantom trading day that duplicates the
        # prior session. The file's own date is the authority, not the URL.
        if file_date != dt:
            return IngestResult(status="non_trading_day")

        rows = [
            (r.symbol, dt, float(r.open), float(r.high), float(r.low), float(r.close), int(r.volume))
            for r in bars.itertuples(index=False)
        ]

        try:
            with conn.cursor() as cur:
                cur.executemany(
                    """
                    INSERT INTO prices_raw (symbol, date, open, high, low, close, volume)
                    VALUES (%s, %s, %s, %s, %s, %s, %s)
                    ON CONFLICT (symbol, date) DO NOTHING
                    """,
                    rows,
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

        return IngestResult(status="inserted", rows=len(rows))
    finally:
        if owns_conn:
            conn.close()
