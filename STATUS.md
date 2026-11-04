# NSE Research System — Status Report

Updated 2026-11-04. The spec, the current goal and the integrity rules are in `CLAUDE.md`; this file only says where the project stands.

## Goal

Find out which price-and-volume strategies would have made money on large, liquid NSE stocks after all real trading costs and constraints, and in which market conditions. Then show a morning shortlist only for strategies that pass. A strategy that fails is a valid result.

## Where we are: Phase 2 built, waiting at STOP 2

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
| 2 | Cost rates and the benchmark gap | Verify at STOP 2 |
| 3 S/R and trendlines | Pivots, levels, convex-hull trendlines | Nothing unless blocked |
| 4 Random-walk gate | Real vs synthetic detector comparison | Decide what happens next |
| 5 Six strategies | Fixed parameters, baselines, one holdout run | Approve which strategies continue |
| 6 Morning shortlist | Nightly job, chart page, paper-trading log | Approved strategies only |

## Estimated timeline

Rough estimates for part-time work in sessions. My earlier estimates on this project ran short, so treat these as optimistic. The user's checks at each stop drive much of the calendar time.

| Phase | Estimate |
|---|---|
| 3 | 3–5 days |
| 4 | 2–3 days |
| 5 | About 1 week |
| 6 | 1 week, only if a strategy passes |

If Phase 4 shows the detector is no better than random, the three level-based strategies stop there.
