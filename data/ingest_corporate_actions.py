from __future__ import annotations

import argparse
import csv
from datetime import date
from decimal import Decimal, InvalidOperation

from data.adjust import SHARE_COUNT_ACTIONS, last_close_before
from data.db import get_connection

# ratio_from/ratio_to is the PRICE adjustment factor, as entered by hand from the
# company's exchange announcement: 1,2 multiplies pre-ex-date prices by 1/2;
# 2,3 by 2/3. "split+bonus" is one combined event on one ex-date carrying the
# single combined factor. The observed price ratio is only a cross-check and the
# candidate file's nearest_clean_fraction column is ignored entirely.
FLAG_TOLERANCE = 0.10

# Symbols that must never be marked as covered even if every candidate row is
# resolved, because their history cannot be adjusted correctly yet.
_KNOWN_GAPS = {
    "ADANIENT": "renewable-energy spin-off, ex-date 2018-04-05, not in the candidate list; "
    "also demergers and an unexplained 2017-04-26 drop",
    "BHARTIARTL": "rights issues in 2019 and 2021; rights need an adjustment the system does not support yet",
    "TATACONSUM": "symbol rename; history split across symbols",
    "ETERNAL": "symbol rename; history split across symbols",
    "TMPV": "demerger; history split across symbols",
    "HINDUNILVR": "Kwality Wall's demerger, ex-date 2025-12-05, has no recorded factor",
}


def read_candidates(path) -> list[dict]:
    with open(path, newline="", encoding="utf-8") as f:
        return [{k: (v or "").strip() for k, v in row.items()} for row in csv.DictReader(f)]


def _confirmed(row: dict) -> bool:
    return row["confirmed"].lower() == "y"


def _resolved(row: dict) -> bool:
    """y (an action) or n (looked at and explained as not an action). Blank is unexplained."""
    return row["confirmed"].lower() in ("y", "n")


def _demerger_without_factor(row: dict) -> bool:
    return _confirmed(row) and row["action_type"] == "demerger" and not (row["ratio_from"] or row["ratio_to"])


def _positive_decimal(row: dict, column: str) -> Decimal:
    try:
        value = Decimal(row.get(column, ""))
    except InvalidOperation as exc:
        raise ValueError(f"{row['symbol']} {row['date']}: confirmed row needs numeric {column}") from exc
    if not (value.is_finite() and value > 0):
        raise ValueError(f"{row['symbol']} {row['date']}: confirmed row needs positive {column}")
    return value


def review(rows: list[dict], conn) -> list[dict]:
    """For each confirmed row with a factor: the announced factor beside the observed
    close-to-close ratio, and whether they are more than FLAG_TOLERANCE apart. The
    factor is ratio_from / ratio_to, or for a dividend (prior close - amount) /
    prior close. A confirmed demerger with no factor is not reviewed here. Raises
    on an unsupported action_type, a missing value, or an ex-date with no bar."""
    items = []
    for r in rows:
        if not _confirmed(r) or _demerger_without_factor(r):
            continue
        ratio_from = ratio_to = dividend_amount = None
        if r["action_type"] == "dividend":
            dividend_amount = _positive_decimal(r, "dividend_amount")
        elif r["action_type"] in SHARE_COUNT_ACTIONS or r["action_type"] == "demerger":
            ratio_from = _positive_decimal(r, "ratio_from")
            ratio_to = _positive_decimal(r, "ratio_to")
        else:
            raise ValueError(f"{r['symbol']} {r['date']}: unsupported action_type {r['action_type']!r}")
        ex_date = date.fromisoformat(r["date"])
        with conn.cursor() as cur:
            cur.execute("SELECT close FROM prices_raw WHERE symbol = %s AND date = %s", (r["symbol"], ex_date))
            bar = cur.fetchone()
        prior_close = last_close_before(conn, r["symbol"], ex_date)
        if bar is None or prior_close is None:
            raise ValueError(f"{r['symbol']} {ex_date}: no bar on the ex-date or none before it")
        if dividend_amount is not None:
            announced = float((prior_close - dividend_amount) / prior_close)
        else:
            announced = float(ratio_from / ratio_to)
        observed = float(bar[0] / prior_close)
        deviation = observed / announced - 1
        items.append({
            "symbol": r["symbol"], "ex_date": ex_date, "action_type": r["action_type"],
            "ratio_from": ratio_from, "ratio_to": ratio_to, "dividend_amount": dividend_amount,
            "announced": announced, "observed": observed, "deviation": deviation,
            "flagged": abs(deviation) > FLAG_TOLERANCE,
        })
    return items


def mark_reviewed(symbols: list[str], conn, checked_at: date) -> None:
    """Set corporate_actions_checked_at for symbols a person has checked and found
    to have no actions to record, so they have no confirmed row to imply it. Does
    not commit, and keeps the date of any symbol already marked."""
    gaps = sorted(set(symbols) & set(_KNOWN_GAPS))
    if gaps:
        raise ValueError(f"known gaps cannot be marked reviewed: {gaps}")
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM symbols WHERE symbol = ANY(%s)", (symbols,))
        found = cur.fetchone()[0]
        if found != len(set(symbols)):
            raise ValueError(f"{len(set(symbols))} symbols to mark reviewed but {found} found in symbols")
        cur.execute(
            """UPDATE symbols SET corporate_actions_checked_at = %s
               WHERE symbol = ANY(%s) AND corporate_actions_checked_at IS NULL""",
            (checked_at, symbols),
        )


def ingest(rows: list[dict], conn, checked_at: date) -> dict:
    """Insert confirmed rows into corporate_actions and set
    symbols.corporate_actions_checked_at for fully resolved symbols. Does not commit.

    A symbol is marked checked only if it has at least one confirmed action, no
    unexplained (blank) row, no confirmed demerger without a factor, and is not a
    known gap. An existing row with a different factor is refused, never
    overwritten. A re-run changes nothing, including the date a symbol was first
    marked.
    """
    items = review(rows, conn)

    inserted = unchanged = 0
    with conn.cursor() as cur:
        for it in items:
            cur.execute(
                """SELECT ratio_from, ratio_to, dividend_amount FROM corporate_actions
                   WHERE symbol = %s AND ex_date = %s AND action_type = %s""",
                (it["symbol"], it["ex_date"], it["action_type"]),
            )
            existing = cur.fetchone()
            entered = (it["ratio_from"], it["ratio_to"], it["dividend_amount"])
            if existing is None:
                cur.execute(
                    """INSERT INTO corporate_actions (symbol, ex_date, action_type, ratio_from, ratio_to, dividend_amount)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (it["symbol"], it["ex_date"], it["action_type"], *entered),
                )
                inserted += 1
            elif existing == entered:
                unchanged += 1
            else:
                raise ValueError(
                    f"{it['symbol']} {it['ex_date']}: corporate_actions already holds {existing}, file says {entered}"
                )

    symbols = {r["symbol"] for r in rows}
    has_action = {it["symbol"] for it in items}
    blocked = {r["symbol"] for r in rows if not _resolved(r)}
    blocked |= {r["symbol"] for r in rows if _demerger_without_factor(r)}
    blocked |= set(_KNOWN_GAPS)
    covered = sorted((symbols & has_action) - blocked)
    with conn.cursor() as cur:
        cur.execute("SELECT count(*) FROM symbols WHERE symbol = ANY(%s)", (covered,))
        found = cur.fetchone()[0]
        if found != len(covered):
            raise ValueError(f"{len(covered)} symbols to mark checked but {found} found in symbols")
        cur.execute(
            """UPDATE symbols SET corporate_actions_checked_at = %s
               WHERE symbol = ANY(%s) AND corporate_actions_checked_at IS NULL""",
            (checked_at, covered),
        )
    return {
        "items": items,
        "inserted": inserted,
        "unchanged": unchanged,
        "covered": covered,
        "not_covered": sorted(symbols - set(covered)),
        "demergers_without_factor": sorted((r["symbol"], r["date"]) for r in rows if _demerger_without_factor(r)),
        "known_gaps": {s: reason for s, reason in _KNOWN_GAPS.items() if s in symbols},
    }


def _print_review(items: list[dict]) -> None:
    print(f"{'symbol':<11}{'ex-date':<12}{'type':<12}{'announced':>10}{'observed':>10}{'diff':>8}  flag")
    for it in items:
        print(f"{it['symbol']:<11}{it['ex_date']!s:<12}{it['action_type']:<12}"
              f"{it['announced']:>10.4f}{it['observed']:>10.4f}"
              f"{it['deviation']:>+8.1%}  {'FLAG' if it['flagged'] else ''}")
    print(f"\n{len(items)} confirmed rows with a factor; {sum(i['flagged'] for i in items)} flagged "
          f"(more than {FLAG_TOLERANCE:.0%} apart)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Ingest hand-confirmed corporate actions from the candidate CSV.")
    parser.add_argument("csv_path")
    parser.add_argument("--apply", action="store_true", help="write to the database (default: report only)")
    parser.add_argument("--reviewed", nargs="*", default=[], help="symbols checked by hand and found to have no actions")
    args = parser.parse_args()

    rows = read_candidates(args.csv_path)
    conn = get_connection()
    try:
        if not args.apply:
            _print_review(review(rows, conn))
            print("report only; re-run with --apply to ingest")
            return
        result = ingest(rows, conn, date.today())
        mark_reviewed(args.reviewed, conn, date.today())
        conn.commit()
        _print_review(result["items"])
        for symbol, reason in result["known_gaps"].items():
            print(f"not marked covered: {symbol}: {reason}")
        print({k: v for k, v in result.items() if k not in ("items", "known_gaps")})
    finally:
        conn.close()


if __name__ == "__main__":
    main()
