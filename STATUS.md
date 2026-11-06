# NSE Research System — Status Report

Updated 2026-11-04. The spec, the current goal and the integrity rules are in `CLAUDE.md`; this file only says where the project stands.

## Goal

Find out which price-and-volume strategies would have made money on large, liquid NSE stocks after all real trading costs and constraints, and in which market conditions. Then show a morning shortlist only for strategies that pass. A strategy that fails is a valid result.

## Where we are: Phase 5 finished, waiting at STOP 4

No strategy passes. Levels and trendlines failed their random-walk gates, so strategies 1, 2 and 3 were dropped. Strategies 4, 5 and 6 all fail against the same-universe baselines (see Phase 4 and Phase 5 in `CLAUDE.md`). The user decides what happens next.

| Area | State |
|---|---|
| Prices | 5,525,617 rows, 2015-01-01 to 2026-11-02: 4,999,195 EQ, 458,350 BE, 68,072 BZ. `prices_raw` is append-only for `nse_app` |
| Corporate actions | 49 hand-confirmed rows. `corporate_actions_checked_at` set for 48 symbols. Ordinary dividends are not adjusted, and small bonuses can still be missed for names only screened at the 0.8 threshold |
| Universe | 47 symbols, fixed in `harness/universe.py`. This is a test universe, not a survivorship-free one. ADANIENT, BHARTIARTL and TMPV are excluded for the reasons in `CLAUDE.md` |
| Engine | Built: costs, fills, sizing, walk-forward windows, holdout lock, metrics. Current rates are applied to every year |
| Tests | Run against the separate `nse_research_test` database, which a guard enforces |

## What remains

| Phase | What | Needs from the user |
|---|---|---|
| 6 Morning shortlist | Only for approved strategies, and none passes | Decide whether anything continues |

## Estimated timeline

Nothing is scheduled until the user decides. A point-in-time universe rebuild is in the backlog, and Phase 6 would take about a week if a strategy is ever approved.
