from __future__ import annotations

import io
import time
from datetime import date, datetime, timezone

import pandas as pd
import requests

from data.db import get_connection

_EQUITY_LIST_URL = "https://nsearchives.nseindia.com/content/equities/EQUITY_L.csv"
_INDEX_URL = "https://niftyindices.com/IndexConstituent/ind_nifty{slug}list.csv"

# Sectoral indices confirmed to resolve to a real CSV, in the fixed order used
# to resolve symbols that belong to more than one (first match wins, so the
# result is reproducible run to run). Financial Services is served as
# 'finance'; no working filename exists for Private Bank, which is a subset of
# Bank in any case.
_SECTORAL_INDICES: tuple[tuple[str, str, str], ...] = (
    ("bank", "Bank", "NIFTY BANK"),
    ("psubank", "PSU Bank", "NIFTY PSU BANK"),
    ("finance", "Financial Services", "NIFTY FINANCIAL SERVICES"),
    ("it", "IT", "NIFTY IT"),
    ("auto", "Auto", "NIFTY AUTO"),
    ("pharma", "Pharma", "NIFTY PHARMA"),
    ("healthcare", "Healthcare", "NIFTY HEALTHCARE"),
    ("fmcg", "FMCG", "NIFTY FMCG"),
    ("metal", "Metal", "NIFTY METAL"),
    ("oilgas", "Oil & Gas", "NIFTY OIL & GAS"),
    ("realty", "Realty", "NIFTY REALTY"),
    ("media", "Media", "NIFTY MEDIA"),
    ("consumerdurables", "Consumer Durables", "NIFTY CONSUMER DURABLES"),
)

# A symbol with a bar this many sessions old (or newer) counts as still trading.
_ACTIVE_WINDOW_SESSIONS = 5

_HEADERS = {
    "user-agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    ),
    "accept-encoding": "gzip, deflate",
}


def _fetch_csv(url: str, attempts: int = 3, timeout: int = 30) -> str:
    """GET a CSV, retrying transient failures.

    niftyindices.com times out intermittently, so a single attempt is not
    enough. A wrong path there returns HTTP 200 with an HTML error page
    rather than a 404, so status alone proves nothing -- HTML is rejected
    outright instead of being handed to the CSV parser, which would happily
    turn it into garbage rows.
    """
    last_error: Exception | None = None
    for attempt in range(attempts):
        try:
            r = requests.get(url, headers=_HEADERS, timeout=timeout)
            r.raise_for_status()
            if r.text.lstrip().startswith("<"):
                raise ValueError(f"expected CSV but got an HTML page: {url}")
            return r.text
        except (requests.RequestException, ValueError) as exc:
            last_error = exc
            if attempt < attempts - 1:
                time.sleep(2 * (attempt + 1))
    raise RuntimeError(f"failed to fetch {url} after {attempts} attempts") from last_error


def _parse_equity_list(text: str) -> pd.DataFrame:
    df = pd.read_csv(io.StringIO(text), skipinitialspace=True)
    df.columns = [c.strip() for c in df.columns]
    out = pd.DataFrame(
        {
            "symbol": df["SYMBOL"].str.strip(),
            "name": df["NAME OF COMPANY"].str.strip(),
            "isin": df["ISIN NUMBER"].str.strip(),
            "listing_date": pd.to_datetime(
                df["DATE OF LISTING"].str.strip(), format="%d-%b-%Y"
            ).dt.date,
        }
    )
    return out.drop_duplicates(subset="symbol", keep="first")


def _parse_index_constituents(text: str) -> pd.DataFrame:
    df = pd.read_csv(io.StringIO(text), skipinitialspace=True)
    df.columns = [c.strip() for c in df.columns]
    return pd.DataFrame(
        {
            "symbol": df["Symbol"].str.strip(),
            "industry": df["Industry"].str.strip(),
        }
    )


def _default_fetch_equity_list() -> str:
    return _fetch_csv(_EQUITY_LIST_URL)


def _default_fetch_index(slug: str) -> str:
    return _fetch_csv(_INDEX_URL.format(slug=slug))


def ingest_symbols(conn=None, fetch_equity_list=None, fetch_index=None, classified_at=None) -> dict:
    """Populate `symbols` from the NSE equity list and sectoral indices.

    Three things happen, in order:

    1. Every currently-listed equity is upserted (name, ISIN, listing date).
    2. Sector/industry is overlaid for symbols appearing in a sectoral index.
       Coverage is partial by design -- NSE publishes no bulk sector file --
       so non-index symbols keep NULL sector/industry, with
       sector_source_index recording where a classification did come from.
    3. Any symbol with price history but no row yet is added, then is_active
       is recomputed for every row: active iff the symbol is on the current
       equity list OR has a bar within the last _ACTIVE_WINDOW_SESSIONS
       sessions. The second clause keeps ETFs (traded in the EQ series but
       not on EQUITY_L.csv) from being mislabelled delisted. Delisted names
       stay in the database with their history intact, because dropping them
       is precisely the survivorship bias that inflates every backtest.

    is_active is a CURRENT-STATE flag only. Backtest universes must come from
    per-date bar existence in prices_raw, never from this column. It depends
    on prices_raw being current, so run it after the nightly price ingest.

    corporate_actions_checked_at is never written here; only
    data/ingest_corporate_actions.py sets it, and a re-run here preserves it.
    """
    fetch_equity_list = fetch_equity_list or _default_fetch_equity_list
    fetch_index = fetch_index or _default_fetch_index
    classified_at = classified_at or date.today()

    listed = _parse_equity_list(fetch_equity_list())

    # Resolve multi-index membership deterministically: the first index in
    # _SECTORAL_INDICES that contains a symbol supplies its classification.
    classification: dict[str, tuple[str, str, str]] = {}
    for slug, sector, index_name in _SECTORAL_INDICES:
        for row in _parse_index_constituents(fetch_index(slug)).itertuples(index=False):
            classification.setdefault(row.symbol, (sector, row.industry, index_name))

    owns_conn = conn is None
    conn = conn or get_connection()
    now = datetime.now(timezone.utc)
    try:
        with conn.cursor() as cur:
            cur.executemany(
                """
                INSERT INTO symbols (symbol, name, isin, listing_date, is_active, updated_at)
                VALUES (%s, %s, %s, %s, true, %s)
                ON CONFLICT (symbol) DO UPDATE SET
                    name = EXCLUDED.name,
                    isin = EXCLUDED.isin,
                    listing_date = EXCLUDED.listing_date,
                    is_active = true,
                    updated_at = EXCLUDED.updated_at
                """,
                [
                    (r.symbol, r.name, r.isin, r.listing_date, now)
                    for r in listed.itertuples(index=False)
                ],
            )

            cur.executemany(
                """
                UPDATE symbols
                   SET sector = %s,
                       industry = %s,
                       sector_source_index = %s,
                       sector_classified_at = %s,
                       updated_at = %s
                 WHERE symbol = %s
                """,
                [
                    (sector, industry, index_name, classified_at, now, symbol)
                    for symbol, (sector, industry, index_name) in classification.items()
                ],
            )

            # Symbols with price history but no row yet (ETFs, delisted names).
            # Inserted inactive; the activity rule below decides which are live.
            cur.execute(
                """
                INSERT INTO symbols (symbol, is_active, updated_at)
                SELECT DISTINCT p.symbol, false, %s
                  FROM prices_raw p
                 WHERE NOT EXISTS (SELECT 1 FROM symbols s WHERE s.symbol = p.symbol)
                ON CONFLICT (symbol) DO NOTHING
                """,
                (now,),
            )
            unlisted_added = cur.rowcount

            # Sessions are distinct dates in prices_raw, not calendar days, so
            # the window follows the bhavcopy-derived trading calendar. The
            # cutoff is the oldest of the last (N + 1) sessions: a bar on or
            # after it is at most N sessions old.
            cur.execute(
                "SELECT min(date) FROM"
                " (SELECT DISTINCT date FROM prices_raw ORDER BY date DESC LIMIT %s) t",
                (_ACTIVE_WINDOW_SESSIONS + 1,),
            )
            cutoff = cur.fetchone()[0] or date.max  # empty prices_raw: nothing is recent

            # Recomputed for every row on every run, so a symbol can flip
            # active -> inactive as well as back.
            cur.execute(
                """
                WITH recent AS (SELECT DISTINCT symbol FROM prices_raw WHERE date >= %s)
                UPDATE symbols s
                   SET is_active = want.active, updated_at = %s
                  FROM (SELECT s2.symbol,
                               (s2.symbol = ANY(%s) OR r.symbol IS NOT NULL) AS active
                          FROM symbols s2
                          LEFT JOIN recent r ON r.symbol = s2.symbol) want
                 WHERE s.symbol = want.symbol
                   AND s.is_active IS DISTINCT FROM want.active
                """,
                (cutoff, now, list(listed["symbol"])),
            )

        if owns_conn:
            conn.commit()

        with conn.cursor() as cur:
            cur.execute("SELECT count(*) FROM symbols")
            total = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM symbols WHERE is_active")
            active = cur.fetchone()[0]
            cur.execute("SELECT count(*) FROM symbols WHERE sector IS NOT NULL")
            classified = cur.fetchone()[0]
    finally:
        if owns_conn:
            conn.close()

    return {
        "listed": len(listed),
        "classified": classified,
        "unlisted_added": unlisted_added,
        "total": total,
        "active": active,
    }


if __name__ == "__main__":
    for k, v in ingest_symbols().items():
        print(f"{k}: {v}")
