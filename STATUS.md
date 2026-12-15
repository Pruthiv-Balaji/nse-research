# NSE Research System — Status Report

**Concluded 2026-11-06 with a negative result: no strategy passed.** See [README.md](README.md) for the summary and results. The spec, the goal and the integrity rules are in `CLAUDE.md`.

## Goal

Find out which price-and-volume strategies would have made money on large, liquid NSE stocks after all real trading costs and constraints, and in which market conditions. Then show a morning shortlist only for strategies that pass. A strategy that fails is a valid result.

## Final state

No strategy passes. Levels and trendlines failed their random-walk gates, so strategies 1, 2 and 3 were dropped. Strategies 4, 5 and 6 all fail against the same-universe baselines (see Phase 4 and Phase 5 in `CLAUDE.md`). Phase 6 was not built, because there is no strategy to show.

| Area | State |
|---|---|
| Prices | 5,525,617 rows, 2015-01-01 to 2026-11-02: 4,999,195 EQ, 458,350 BE, 68,072 BZ. `prices_raw` is append-only for `nse_app` |
| Corporate actions | 49 hand-confirmed rows. `corporate_actions_checked_at` set for 48 symbols. Ordinary dividends are not adjusted, and small bonuses can still be missed for names only screened at the 0.8 threshold |
| Universe | 47 symbols, fixed in `harness/universe.py`. This is a test universe, not a survivorship-free one. ADANIENT, BHARTIARTL and TMPV are excluded for the reasons in `CLAUDE.md` |
| Engine | Built: costs, fills, sizing, walk-forward windows, holdout lock, metrics. Current rates are applied to every year |
| Tests | Run against the separate `nse_research_test` database, which a guard enforces |
