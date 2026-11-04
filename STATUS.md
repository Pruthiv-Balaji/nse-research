# NSE Research System — Status Report

Updated 2026-11-04. The spec, the current goal and the integrity rules are in `CLAUDE.md`; this file only says where the project stands.

## Goal

Find out which price-and-volume strategies would have made money on large, liquid NSE stocks after all real trading costs and constraints, and in which market conditions. Then show a morning shortlist only for strategies that pass. A strategy that fails is a valid result.

## Where we are: end of Phase 1

| Area | State |
|---|---|
| Prices | 5,525,617 rows, 2015-01-01 to 2026-11-02: 4,999,195 EQ, 458,350 BE, 68,072 BZ. `prices_raw` is append-only for `nse_app` |
| Corporate actions | 39 hand-confirmed rows. `corporate_actions_checked_at` set for 26 symbols. Dividends are not adjusted, and small bonuses can still be missed for names only screened at the 0.8 threshold |
| `get_adjusted()` | Checked on RELIANCE 2024-10-28, HDFCBANK 2025-08-26 and IRCTC 2021-10-28. Includes adjusted volume |
| Delisted symbols | Spot-checked HDFC, DHFL and JETAIRWAYS against public reports; each has a bar on every session of its history |
| Special sessions | 20 days labelled, all unverified |
| Tests | Run against the separate `nse_research_test` database, which a guard enforces |

## Universe

Current Nifty 50 symbols with `corporate_actions_checked_at` set: 25 symbols, because IRCTC is flagged only for the test. This is a test universe, not a survivorship-free one. It still favours names with a confirmed split or bonus; review of the other excluded names is in progress before Phase 2. ADANIENT, BHARTIARTL, TATACONSUM, ETERNAL and TMPV stay out for the reasons in `CLAUDE.md`, NTPC awaits two ex-dates, and 19 names await the tighter candidate review.

## What remains

| Phase | What | Needs from the user |
|---|---|---|
| 2 Backtest engine | Event loop, cost model, walk-forward, holdout lock, price-basis enforcement | Verify the cost rates at the stop |
| 3 S/R and trendlines | Pivots, levels, convex-hull trendlines | Nothing unless blocked |
| 4 Random-walk gate | Real vs synthetic detector comparison | Decide what happens next |
| 5 Six strategies | Fixed parameters, baselines, one holdout run | Approve which strategies continue |
| 6 Morning shortlist | Nightly job, chart page, paper-trading log | Approved strategies only |

## Estimated timeline

Rough estimates for part-time work in sessions. My earlier estimates on this project ran short, so treat these as optimistic. The user's checks at each stop drive much of the calendar time.

| Phase | Estimate |
|---|---|
| 2 | 1 week |
| 3 | 3–5 days |
| 4 | 2–3 days |
| 5 | About 1 week |
| 6 | 1 week, only if a strategy passes |

Overall: roughly 3 to 5 weeks part-time. If Phase 4 shows the detector is no better than random, the three level-based strategies stop there.
