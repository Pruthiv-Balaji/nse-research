"""Tests for data/ingest_corporate_actions.py and its use by get_adjusted().

All writes happen inside rolled-back transactions in the test database.
"""

import csv
from datetime import date
from decimal import Decimal

import pytest

from data.adjust import get_adjusted
from data.ingest_corporate_actions import ingest, read_candidates, review

_HEADER = [
    "symbol", "date", "prior_date", "prior_close", "close", "ratio", "nearest_clean_fraction",
    "volume_vs_5_session_median", "action_type", "ratio_from", "ratio_to", "source_url", "confirmed", "note",
]
_PRIOR, _EX = date(2099, 3, 1), date(2099, 3, 2)
_TODAY = date(2099, 6, 1)


def _symbol(conn, symbol, prior_close=100, ex_close=50):
    with conn.cursor() as cur:
        cur.execute(
            "INSERT INTO symbols (symbol) VALUES (%s) ON CONFLICT (symbol) DO NOTHING", (symbol,)
        )
        for d, c in ((_PRIOR, prior_close), (_EX, ex_close)):
            cur.execute(
                """INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                   VALUES (%s, %s, %s, %s, %s, %s, 1000, 'EQ')""",
                (symbol, d, c, c, c, c),
            )


def _row(symbol, action="bonus", ratio_from="1", ratio_to="2", confirmed="y", clean="2/9", ex=_EX):
    r = dict.fromkeys(_HEADER, "")
    r.update(symbol=symbol, date=ex.isoformat(), action_type=action, ratio_from=ratio_from,
             ratio_to=ratio_to, confirmed=confirmed, nearest_clean_fraction=clean)
    return r


def _csv(tmp_path, rows):
    p = tmp_path / "cands.csv"
    with open(p, "w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=_HEADER)
        w.writeheader()
        w.writerows(rows)
    return p


def _stored(conn, symbol):
    with conn.cursor() as cur:
        cur.execute(
            "SELECT ex_date, action_type, ratio_from, ratio_to FROM corporate_actions WHERE symbol = %s ORDER BY ex_date",
            (symbol,),
        )
        return cur.fetchall()


def _checked(conn, symbol):
    with conn.cursor() as cur:
        cur.execute("SELECT corporate_actions_checked_at FROM symbols WHERE symbol = %s", (symbol,))
        return cur.fetchone()[0]


def test_only_confirmed_y_rows_are_inserted(db_conn, tmp_path):
    for s in ("ZTESTA", "ZTESTB", "ZTESTC", "ZTESTD"):
        _symbol(db_conn, s)
    rows = read_candidates(_csv(tmp_path, [
        _row("ZTESTA"),
        _row("ZTESTB", confirmed="n"),
        _row("ZTESTC", confirmed=""),
        _row("ZTESTD", action="demerger", ratio_from="", ratio_to=""),
    ]))
    result = ingest(rows, db_conn, _TODAY)
    assert result["inserted"] == 1
    assert _stored(db_conn, "ZTESTA") == [(_EX, "bonus", Decimal(1), Decimal(2))]
    for s in ("ZTESTB", "ZTESTC", "ZTESTD"):
        assert _stored(db_conn, s) == []


def test_factor_comes_from_entered_ratios_not_the_observed_price_or_clean_fraction(db_conn, tmp_path):
    _symbol(db_conn, "ZTESTA", prior_close=100, ex_close=60)  # observed 0.6, entered 1:2
    rows = read_candidates(_csv(tmp_path, [_row("ZTESTA", clean="2/9")]))
    ingest(rows, db_conn, _TODAY)
    assert _stored(db_conn, "ZTESTA") == [(_EX, "bonus", Decimal(1), Decimal(2))]


@pytest.mark.parametrize(
    "ex_close, flagged",
    [(50, False), (54.9, False), (56, True), (44, True)],  # announced 0.5: +9.8%, +12%, -12%
)
def test_review_flags_pairs_more_than_ten_percent_apart(db_conn, tmp_path, ex_close, flagged):
    _symbol(db_conn, "ZTESTA", prior_close=100, ex_close=ex_close)
    (item,) = review(read_candidates(_csv(tmp_path, [_row("ZTESTA")])), db_conn)
    assert item["announced"] == pytest.approx(0.5)
    assert item["observed"] == pytest.approx(ex_close / 100)
    assert item["flagged"] is flagged


def test_prior_close_for_the_observed_ratio_is_the_last_traded_session(db_conn, tmp_path):
    _symbol(db_conn, "ZTESTA", prior_close=100, ex_close=50)
    with db_conn.cursor() as cur:  # an older bar must not be used
        cur.execute(
            """INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
               VALUES ('ZTESTA', '2099-01-05', 9, 9, 9, 9, 1, 'EQ')"""
        )
    (item,) = review(read_candidates(_csv(tmp_path, [_row("ZTESTA")])), db_conn)
    assert item["observed"] == pytest.approx(0.5)


def test_checked_at_is_set_only_for_symbols_whose_rows_are_all_resolved(db_conn, tmp_path):
    for s in ("ZTESTA", "ZTESTB", "ZTESTC", "ZTESTD", "ZTESTE", "ADANIENT"):
        _symbol(db_conn, s)
    rows = read_candidates(_csv(tmp_path, [
        _row("ZTESTA"),                                      # confirmed only
        _row("ZTESTB"), _row("ZTESTB", confirmed="", ex=_PRIOR),  # confirmed + unexplained row
        _row("ZTESTC"), _row("ZTESTC", confirmed="n", ex=_PRIOR),  # confirmed + explained non-action
        _row("ZTESTD", confirmed="n"),                        # nothing confirmed at all
        _row("ZTESTE"), _row("ZTESTE", action="demerger", ratio_from="", ratio_to="", ex=_PRIOR),
        _row("ADANIENT"),                                     # known gap: never fully covered
    ]))
    result = ingest(rows, db_conn, _TODAY)
    assert _checked(db_conn, "ZTESTA") == _TODAY
    assert _checked(db_conn, "ZTESTC") == _TODAY
    for s in ("ZTESTB", "ZTESTD", "ZTESTE", "ADANIENT"):
        assert _checked(db_conn, s) is None
    assert result["covered"] == ["ZTESTA", "ZTESTC"]
    assert list(result["known_gaps"]) == ["ADANIENT"]
    assert "2018-04-05" in result["known_gaps"]["ADANIENT"]


def test_a_small_confirmed_bonus_uses_its_entered_factor_and_marks_the_symbol(db_conn, tmp_path):
    # BEL 2017-09-28, a 1:10 bonus. By hand: factor 10/11; 176.85 x 10/11 = 160.7727.
    _symbol(db_conn, "BEL", prior_close=176.85, ex_close=163.55)
    result = ingest(read_candidates(_csv(tmp_path, [_row("BEL", ratio_from="10", ratio_to="11")])), db_conn, _TODAY)
    assert result["items"][0]["announced"] == pytest.approx(10 / 11, abs=1e-9)
    assert result["items"][0]["flagged"] is False  # 163.55 / 176.85 = 0.9248, +1.7% from 0.9091
    assert _checked(db_conn, "BEL") == _TODAY
    df = get_adjusted("BEL", _PRIOR, _EX, conn=db_conn)
    assert df.loc[0, "adj_close"] == pytest.approx(160.7727, abs=0.001)


def test_rerun_is_a_noop_and_a_changed_factor_is_refused(db_conn, tmp_path):
    _symbol(db_conn, "ZTESTA")
    rows = read_candidates(_csv(tmp_path, [_row("ZTESTA")]))
    assert ingest(rows, db_conn, _TODAY)["inserted"] == 1
    again = ingest(rows, db_conn, date(2099, 7, 1))
    assert again["inserted"] == 0 and again["unchanged"] == 1
    assert _checked(db_conn, "ZTESTA") == _TODAY  # still the first date, not the re-run's
    changed = read_candidates(_csv(tmp_path, [_row("ZTESTA", ratio_to="3")]))
    with pytest.raises(ValueError, match="already holds"):
        ingest(changed, db_conn, _TODAY)


def test_unsupported_or_incomplete_confirmed_rows_raise(db_conn, tmp_path):
    _symbol(db_conn, "ZTESTA")
    with pytest.raises(ValueError, match="unsupported action_type"):
        ingest(read_candidates(_csv(tmp_path, [_row("ZTESTA", action="dividend")])), db_conn, _TODAY)
    with pytest.raises(ValueError, match="numeric ratio_from/ratio_to"):
        ingest(read_candidates(_csv(tmp_path, [_row("ZTESTA", ratio_to="")])), db_conn, _TODAY)
    with pytest.raises(ValueError, match="positive ratio_from/ratio_to"):
        ingest(read_candidates(_csv(tmp_path, [_row("ZTESTA", ratio_to="0")])), db_conn, _TODAY)
    with pytest.raises(ValueError, match="positive ratio_from/ratio_to"):
        ingest(read_candidates(_csv(tmp_path, [_row("ZTESTA", ratio_to="Infinity")])), db_conn, _TODAY)


def test_confirmed_row_without_an_ex_date_bar_raises(db_conn, tmp_path):
    _symbol(db_conn, "ZTESTA")
    bad = read_candidates(_csv(tmp_path, [_row("ZTESTA", ex=date(2099, 4, 1))]))
    with pytest.raises(ValueError, match="no bar"):
        review(bad, db_conn)


def test_split_plus_bonus_is_adjusted_with_the_single_combined_factor(db_conn, tmp_path):
    _symbol(db_conn, "ZTESTA", prior_close=1000, ex_close=100)
    ingest(read_candidates(_csv(tmp_path, [_row("ZTESTA", action="split+bonus", ratio_from="1", ratio_to="10")])),
           db_conn, _TODAY)
    df = get_adjusted("ZTESTA", _PRIOR, _EX, conn=db_conn)
    assert list(df["adj_factor"]) == [pytest.approx(0.1), 1.0]
    assert df.loc[0, "adj_close"] == pytest.approx(100.0)


# --- the three events named for the done-condition ----------------------------------
# The closes are copied from nse_research.prices_raw as literal test bars. Expected
# adjusted closes for the session before each ex-date, worked out by hand:
#   RELIANCE 2024-10-25: 2655.70 x 1/2 = 1327.85
#   HDFCBANK 2025-08-25: 1964.10 x 1/2 =  982.05
#   IRCTC    2021-10-27: 4130.15 x 1/5 =  826.03

@pytest.mark.parametrize(
    "symbol, action, ratio_to, day_before, close_before, expected_adj_close, ex_date, ex_close",
    [
        ("RELIANCE", "bonus", 2, date(2024, 10, 25), 2655.70, 1327.85, date(2024, 10, 28), 1334.35),
        ("HDFCBANK", "bonus", 2, date(2025, 8, 25), 1964.10, 982.05, date(2025, 8, 26), 973.40),
        ("IRCTC", "split", 5, date(2021, 10, 27), 4130.15, 826.03, date(2021, 10, 28), 913.50),
    ],
)
def test_get_adjusted_across_a_real_action(
    db_conn, symbol, action, ratio_to, day_before, close_before, expected_adj_close, ex_date, ex_close
):
    with db_conn.cursor() as cur:
        for d, c in ((day_before, close_before), (ex_date, ex_close)):
            cur.execute(
                """INSERT INTO prices_raw (symbol, date, open, high, low, close, volume, series)
                   VALUES (%s, %s, %s, %s, %s, %s, 1000, 'EQ')""",
                (symbol, d, c, c, c, c),
            )
        cur.execute(
            "INSERT INTO corporate_actions (symbol, ex_date, action_type, ratio_from, ratio_to) VALUES (%s, %s, %s, 1, %s)",
            (symbol, ex_date, action, ratio_to),
        )
    df = get_adjusted(symbol, day_before, ex_date, conn=db_conn).set_index("date")

    assert df.loc[day_before, "adj_close"] == pytest.approx(expected_adj_close, abs=0.001)
    assert df.loc[day_before, "adj_factor"] == pytest.approx(1 / ratio_to, abs=1e-12)
    assert df.loc[ex_date, "adj_close"] == pytest.approx(ex_close, abs=0.001)  # ex-date bar untouched
    assert df.loc[ex_date, "adj_factor"] == 1.0
