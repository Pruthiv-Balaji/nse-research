# NSE Technical Analysis Research System — Build Spec

## Purpose

A research system for Indian equities (NSE). Two deliverables:

1. An **offline backtest harness** that measures whether technical-analysis rules produce returns after real transaction costs.
2. A **screener + charting web app** that surfaces stocks matching structured criteria and overlays support/resistance/trendlines.

The harness is the primary artifact. The web app is only worth building for rules the harness shows are not worthless.

## Current goal and scope (narrowed 2026-11-04; wins over anything below that conflicts)

**Goal:** find out which price-and-volume strategies would have made money on large, liquid NSE stocks after all real trading costs and constraints, and in which market conditions. Then show a morning shortlist only for strategies that pass.

- **Strategies:** 6, not ~40, with parameters fixed in the Phase 5 list before any backtest runs.
- **Universe:** current Nifty 50 symbols with `corporate_actions_checked_at` set. This is a test universe, not a survivorship-free one, and every report must say so. 47 symbols as of 2026-11-04. ADANIENT, BHARTIARTL and TMPV are excluded for the reasons in the Phase 1 open items. Renamed symbols (SHRIRAMFIN, ETERNAL, TATACONSUM) have history only from their rename. IRCTC has the flag set for the `get_adjusted()` test but is not a Nifty 50 symbol. Expanding the universe requires the same candidate-file verification for the new symbols first.
- **Point-in-time liquidity filter (`harness/universe.py`):** on each date a symbol is eligible only if it traded on at least 90% of the prior 60 sessions and its median daily traded value over those sessions is at least Rs 5 crore, computed only from data up to that date.
- **Stops:** work pauses for the user's reply at each checkpoint: Phase 1 finish, Phase 2 cost rates, the Phase 4 gate, the Phase 5 table, and Phase 6 delivery.

### Integrity rules (override convenience, speed and "getting it working")

1. **No fake data in a real result.** Every reported number comes from `prices_raw`, `corporate_actions` and the cost table. Synthetic data only in unit-test fixtures and the Phase 4 random walks, in its own module, never written to `prices_raw` or mixed into a real backtest. A test must prove the engine refuses a series not loaded from the database.
2. **No fake tests.** Every test asserts a specific expected value or behaviour that fails if the code is wrong. Banned: tests that only run code, `assert True`, not-None, `len > 0` when the value is knowable, comparing a function's output to itself. Numerical tests carry at least one hand-computed value in comments, asserted exactly or within a stated tolerance.
3. **Never change a test to make it pass.** If one fails, find out whether the code or the test is wrong. If the test was wrong, report the old assertion, the new one and the reason. No loosening, deleting or skipping otherwise.
4. **No placeholders.** No hardcoded return values, silent TODO paths, default cost of zero, or try/except that swallows errors. If something cannot be computed, raise a clear error.
5. **No redundant code.** One implementation per concept (cost model, price loader, adjustment path). Delete what is replaced. Check for unused functions and imports before each stop.
6. **No look-ahead.** Everything reading a time series cuts it at an explicit `as_of` (sliced data, not a full series plus an index); the only exception is `get_adjusted()`, governed by the price-basis rule. Signals on day t fill at day t+1 open. Support, resistance and pivots are usable only from their confirmation day. A missing bar means the stock did not trade: never forward-fill, and no order fills that day.
7. **No tuning after seeing test results.** Parameters and train/test windows are fixed before any backtest. A failed strategy is reported, never rescued by changing parameters, thresholds, filters, costs or dates.
8. **Report honestly.** Gross and net side by side. A failed strategy is never "promising". A result that looks too good (net Sharpe above 2, or win rate above 70% with average win above average loss) is a bug until proven otherwise; look for look-ahead first.

Efficiency: load each symbol's adjusted history once per run and backtest from memory, never querying the database in the per-bar loop. No caching or parallelism unless a full run exceeds 15 minutes, and tell the user first.

At every stop: run the full suite and report the count, remove unused code, confirm `prices_raw` row counts per series changed only by legitimate ingest, commit, and list any test whose assertion changed and why.

## Non-goals — do not build these

- **No LLM or agent generating buy/sell signals.** Output is nondeterministic (unbackestable) and the model has memorised historical prices (look-ahead bias baked into weights). There is no validation path. All signal logic must be deterministic Python.
- **No browsing agent for screening.** Price/sector/market-cap filters are SQL over local data.
- **No order placement, no broker execution API, no real-time tick data.** Daily bars only.
- **No mobile app.**

## Stack

- Python 3.11+
- PostgreSQL
- pandas / numpy / scipy
- FastAPI (only from Phase 6)
- pytest

Repository layout:

```
data/          ingest, corporate actions, universe metadata
harness/       backtest engine, cost model, metrics
detect/        pivots, S/R clustering, trendlines
strategies/    rule definitions
validate/      synthetic data generation, null tests
web/           FastAPI app (Phase 6 only)
tests/
```

## Build order — strictly sequential

Each phase has a stated done-condition. Do not start a phase before the previous one meets it. Do not scaffold later phases early.

---

## Phase 1 — Data layer

### Source
NSE daily bhavcopy (published per trading day, CSV). Historical archive backfill to 2015. Equity list and sector classification are published as separate CSVs.

### Schema

```sql
symbols (
  symbol TEXT PRIMARY KEY,
  name TEXT,
  isin TEXT,
  sector TEXT,
  industry TEXT,
  sector_source_index TEXT,   -- NSE sectoral index this classification was read from, e.g. 'NIFTY AUTO'; NULL if unclassified
  sector_classified_at DATE,  -- date the sector/industry classification was captured
  corporate_actions_checked_at DATE,  -- date this symbol's corporate-action history was last verified from an authoritative source; NULL means unknown coverage, NOT "no actions occurred"
  listing_date DATE,
  is_active BOOLEAN,
  updated_at TIMESTAMPTZ
)

prices_raw (
  symbol TEXT,
  date DATE,
  open NUMERIC, high NUMERIC, low NUMERIC, close NUMERIC,
  volume BIGINT,
  series TEXT NOT NULL,       -- NSE series of the bar: EQ | BE | BZ. One bar per symbol per date, so a symbol is never in two series on the same date; a file that says otherwise is rejected, not silently resolved.
  PRIMARY KEY (symbol, date)
)

corporate_actions (
  symbol TEXT,
  ex_date DATE,
  action_type TEXT,   -- split | bonus | split+bonus (one event, one combined factor) | demerger (price factor only, adj_volume unchanged) | rights (price factor only, adj_volume unchanged) | dividend | consolidation
  ratio_from NUMERIC, -- ratio_from/ratio_to is the PRICE factor applied to bars before ex_date: 1,2 -> x1/2; 2,3 -> x2/3
  ratio_to NUMERIC,
  dividend_amount NUMERIC,
  PRIMARY KEY (symbol, ex_date, action_type)
)

shares_outstanding (
  symbol TEXT,
  as_of DATE,
  shares BIGINT,
  PRIMARY KEY (symbol, as_of)
)

special_sessions (
  date DATE PRIMARY KEY,
  reason TEXT NOT NULL,                   -- budget | muhurat | dr_drill | dr_full_session | outage | unlabelled
  reason_verified BOOLEAN NOT NULL DEFAULT false
)
```

Tests run against a separate `nse_research_test` database (`TEST_DATABASE_URL`), with the same schema applied at the start of each run. `conftest.py` fails any test not connected to it.

### Hard rules

- `prices_raw` is **append-only and never overwritten**. Adjustment is computed at read time from `corporate_actions`, not baked into stored prices.
- Provide `get_adjusted(symbol, start, end)` returning a DataFrame with a cumulative adjustment factor applied.
- `get_adjusted()` must never let a symbol with zero corporate-action coverage look identical to one verified to have zero actions. Every row it returns carries `corporate_actions_checked_at` / `corporate_actions_coverage_verified` from `symbols`, so callers (including Phase 2's harness) can distinguish "confirmed no splits/bonuses" from "we don't know."
- **Price-basis rule.** `get_adjusted()` deliberately has no `as_of`: it back-adjusts with every action on record, including later ones, so an adjusted *level* is not a price anyone saw on that date, while *ratios* between adjusted bars are unaffected. Therefore: **adjusted prices and volume (`adj_*`) only for anything scale-invariant** (returns, moving averages, ATR, RSI, pivots, lines, volume ratios); **raw as-traded prices and volume for anything in rupees** (traded-value liquidity filter, position sizing, costs, price-level filters). Never compare an absolute adjusted price to a rupee amount, and never multiply an adjusted price by raw volume. Phase 2 must enforce this in the engine, and every indicator still reads only up to its `as_of` (`tests/test_price_basis.py`).
- Ingest must be **idempotent** — re-running a date is a no-op.
- Delisted symbols stay in the database with `is_active = false`. Deleting them creates survivorship bias and silently inflates every future backtest.
- **`symbols.is_active` is a current-state flag only.** It says whether a symbol is trading *now* (on the current equity list, or with a bar within the last 5 sessions — sessions counted as distinct dates in `prices_raw`, not calendar days). It carries no history. **Backtests must build their universe from per-date bar existence in `prices_raw`, never from this flag** — otherwise a stock delisted in 2022 is indistinguishable from one that never existed, and survivorship bias returns. The flag is recomputed on every `ingest_symbols` run and depends on `prices_raw` being current, so run it after the nightly price ingest.

### Jobs

None of these is scheduled yet: `data/backfill.py` and `data/ingest_symbols.py` are run by hand. The nightly job is built in Phase 6.

- Prices: nightly, after the evening IST bhavcopy publication.
- Metadata: weekly. Shares outstanding has no ingest (see open items), so market cap cannot be computed yet.
- Market cap is computed (`shares × close`), not stored as a static field.

### Done when
`get_adjusted()` returns correct values across three known corporate actions verified by hand against public records, and delisted symbols are present with full history.

**Checked 2026-11-04.** Actions: RELIANCE 2024-10-28, HDFCBANK 2025-08-26, IRCTC 2021-10-28 (announcements confirmed by hand). Delisted symbols, spot-checked against public reports; each has a bar on every session between its first and last date, and its first bar is the 2015-01-01 start of the backfill: HDFC to 2023-07-12 (merged into HDFC Bank, record date 2023-07-13), DHFL to 2021-06-11 (suspended from 2021-06-14), JETAIRWAYS to 2024-11-07 (EQ, then BE from 2019-06-28, then BZ from 2019-09-24; suspended from 2024-11-08). This is a sample of three, not a check of every delisted symbol. Delisted symbols have no name or ISIN in `symbols`, because those come only from the current equity list.

### Data source gotchas (verified, not assumed)

- **A holiday request returns HTTP 200, not 404 — serving the *previous* session's file.** Requesting 2024-08-15 (Independence Day) returns a file whose internal `DATE1` column reads `14-Aug-2024`. Trusting the 200 fabricates a phantom trading day that is a byte-identical duplicate of the prior session — caught in testing after it inserted 1886 such rows. **The file's internal date is the authority, never the requested URL.** `ingest_bhavcopy_for_date()` validates it and reports a mismatch as a non-trading day. This is what makes "bhavcopy availability defines the trading calendar" actually safe.
- **Two bhavcopy formats.** NSE circular 62424 retired the old `cm<DD><MON><YYYY>bhav.csv.zip` format effective 2024-07-08 (last old-format day: 2024-07-05). Backfill to 2015 therefore spans two column layouts; the ingest picks the parser by date. The newer `sec_bhavdata_full_*` endpoint only goes back to ~2020, so pre-2020 history *requires* the old format.
- **`close` is `CLOSE_PRICE`, not `LAST_PRICE`.** The new format carries both, adjacent and similar-looking. Verified against RELIANCE on 2024-08-06: `CLOSE_PRICE=2912.10` vs `LAST_PRICE=2915.55`.
- **Unblocked hosts:** `nsearchives.nseindia.com` (bhavcopy, `content/equities/EQUITY_L.csv`) and `niftyindices.com` (`IndexConstituent/ind_<indexname>list.csv`, which includes an Industry column). **Blocked:** `www.nseindia.com/api/*` sits behind Akamai Bot Manager.
- **Do not touch `www.nseindia.com/api/*` again — settled.** It was probed and confirmed Akamai-protected. Do not re-probe it, and do not attempt it with or without evasion workarounds of any kind (cookie priming, user-agent rotation, referrer spoofing, human-timing delays). If a feature needs data only that host serves, record it as a deferred open item; do not reopen the question. (The small politeness delay between requests to `nsearchives.nseindia.com` is rate-limiting courtesy toward an unblocked host, not evasion.)
- **jugaad-data stays behind our own seam.** Only `data/ingest_prices.py` imports `jugaad_data` (used by `_fetch_old_format` / `_fetch_new_format` / `_default_fetch`); everything else reaches prices through `ingest_bhavcopy_for_date(dt, fetch=...)`, whose injectable `fetch` callable is the interface. Nothing else in the codebase may import `jugaad_data` directly, so swapping the library touches one module.
- **Trading calendar = bhavcopy availability, not a holiday source.** A date is a trading day iff NSE serves a bhavcopy file for it *whose internal date equals the requested date* (a 200 alone is not enough — see the holiday gotcha above). There is no separate holiday list; a 404 or a date mismatch means non-trading day. Consequence: non-trading days leave no row in `prices_raw`, so a resumed backfill re-requests them (cheap) rather than skipping.
- **Sector/industry source:** `niftyindices.com` index-constituent CSVs only (`ind_<indexname>list.csv`) — see the partial-coverage open item below. Each classification is stored with the source index and the capture date, never the bare sector alone.

### Open items (Phase 1)

- **Sector/industry coverage is partial by design.** NSE does not publish one bulk file mapping every listed equity to sector/industry — only per-sectoral-index constituent lists (Nifty Auto, Nifty Bank, etc.), which cover index members only. `symbols.sector`/`industry` are populated only for symbols that appear in an NSE sectoral index; `sector_source_index` and `sector_classified_at` record which index and when, so partial coverage is visible in the data rather than silently indistinguishable from "not yet classified." Non-index symbols keep `sector`/`industry` NULL until a fuller source is found.
- **`shares_outstanding` ingest is deferred.** The table stays in the schema so nothing downstream (e.g. market cap computation) needs restructuring later, but no ingest job populates it yet — NSE has no bulk feed for it; it requires parsing per-company quarterly shareholding-pattern filings (XBRL), which is materially heavier than the rest of Phase 1 and isn't required by this phase's done-condition. Revisit once a reliable bulk source is identified. **Do not attempt to solve this now** — schema is reserved only.
- **`corporate_actions` bulk sourcing is deferred — BLOCKING for small/mid-cap strategy runs.** No unblocked bulk source exists: `nsearchives.nseindia.com` (the host that serves bhavcopy, the equity list, and sectoral index constituents without issue) has no corporate-actions archive, and the only endpoint that has one (`www.nseindia.com/api/corporates-corporateActions`) sits behind Akamai Bot Manager — confirmed by live probe (fresh `_abck`/`bm_sz` cookies, `Akamai-GRN` header, non-cached requests returning unparseable payloads). Per working rules, we do not attempt bot-detection evasion (rotating user-agents, human-timing delays, referrer spoofing) to get past it. No vendor has been brought in either. Until this is resolved: `symbols.corporate_actions_checked_at` is NULL for every symbol except the 48 reviewed by hand (see the Nifty 50 candidate-list item below), and `get_adjusted()` surfaces that as unverified coverage (see Hard rules) rather than silently implying a symbol has no splits/bonuses/dividends. **Do not run Phase 5 strategies against small/mid-cap names until real coverage exists** — an unnoticed split or bonus on a thin, low-liquidity name is exactly the kind of thing that fabricates a fake breakout/crash in the raw series and can produce a convincing but false backtest result. Large-caps are lower risk in practice (their corporate actions are well publicized and easier to spot-check manually) but are not exempt from the same unverified-coverage flag.
- **ETFs are in `symbols` and `prices_raw` but untagged.** Bhavcopy's EQ series includes ETFs (BANKBEES, GOLDBEES, LIQUIDBEES, ...) — about 350 of them as of the 2015–2026-10 backfill — and they are indistinguishable from operating companies in the schema. Phase 2 must define the backtest universe so ETFs are excluded (or tagged via a new column then); until it does, any universe built from all symbols includes them.
- **Renames look like delistings.** A symbol change ends the old symbol's history and starts a new one, so it appears as one delisting plus one new listing. The 1,135 inactive symbols (as of 2026-11-03) are therefore an *upper bound* on true delistings; the count of renames hasn't been measured. Resolving them would need an ISIN-based match (the old-format bhavcopy carries ISIN; the new format does not). Until then, a rename is a survivorship-bias source in both directions.
- **EQ, BE and BZ are ingested; SM and everything else are not (resolved 2026-11-03).** Before this, only EQ was kept, so a stock moved from EQ to BE stopped having bars and looked delisted: 168 of the 284 listed symbols with no bar in the last 5 sessions were BE/BZ. After the full re-ingest (every bar carries its `series`), only 4 listed symbols lack a bar in the window, two of them listed on 2026-11-03 itself. As of 2026-11-03 the table holds 4,999,195 EQ, 458,350 BE and 68,072 BZ rows; no symbol ever appeared in two series on one date. BE/BZ names skew toward distressed companies, so Phase 2 should filter by `series` deliberately rather than by default.
- **A missing bhavcopy for the most recent date means "not yet published", not "holiday".** NSE publishes the day's file in the evening IST. The nightly price job must run after publication, and today's date must never be recorded as a non-trading day. `ingest_bhavcopy_for_date` returns `not_yet_published` for a date on or after today (IST) with no matching file, and neither status writes a row, so a later run retries it.
- **Weekend sessions exist, are in `prices_raw`, and are listed in `special_sessions`; the harness must decide explicitly whether to include them.** NSE holds special Saturday/Sunday sessions (budget day, Muhurat, DR drills). `backfill` attempts every calendar day and relies on the file-date check to reject weekends without a session (counted as `weekend_no_session`, not logged per date). 11 were found from 2015-01-01 to 2026-11-03: 2015-02-28, 2016-10-30, 2019-10-27, 2020-02-01, 2020-11-14, 2023-11-12, 2024-01-20, 2024-03-02, 2024-05-18, 2025-02-01, 2026-02-01. They are recorded in `special_sessions (date, reason, reason_verified)` without changing the `prices_raw` primary key. The table also holds the seven weekday Muhurat sessions (2015-11-11, 2017-10-19, 2018-11-07, 2021-11-04, 2022-10-24, 2024-11-01, 2025-10-21), whose bars are the only session of that day, and two weekday `outage` days where an NSE technical failure halted trading for part of the session: 2017-07-10 (technical glitch) and 2021-02-24 (connectivity outage, halted midday; the session was extended to make up the lost hours). Outage days are full-length calendar days with abnormally low volume (ratios 0.31 and 0.56), so a harness treating them as ordinary will see an artificial volume dip and a possible gap or stale close. The `reason` labels (budget, muhurat, dr_drill, dr_full_session, outage) are inferred from the calendar, not read from an NSE circular, so every `reason_verified` is false. Volume evidence, total EQ volume against the median of the 5 prior sessions: the weekday Muhurat sessions run 0.20 to 0.29, the DR drills on 2024-03-02 and 2024-05-18 run 0.15 and 0.22 (short sessions), and 2024-01-20 runs 0.80 (`dr_full_session`, normal hours, treat as a regular day). Muhurat and `dr_drill` sessions are short, so a harness that treats them as full days will see odd volume and gaps. Any weekend session found later is inserted as `unlabelled`. Weekday-only checksums (`EXTRACT(isodow FROM date) < 6`) are the stable way to compare against pre-weekend data.

- **SM (SME-platform) series is excluded from ingest — decide in Phase 2 whether SME-platform symbols belong in the tradable universe.** SM is the largest series after BE (~125 rows/day in a 50-date sample), and SME listings are thin and illiquid, so excluding them is the conservative default. But it carries the same survivorship question as BE/BZ did: SME names that delist or migrate to the main board vanish from the data. Not ingested until Phase 2 defines the universe rules. Other series (ST, GB, GS, N*, ...) are bonds, notes or other instruments and stay out.

- **The bhavcopy previous-close field does NOT reveal corporate actions — settled, do not re-probe.** `PREV_CLOSE` (new format) and `PREVCLOSE` (old format) are NSE's last traded close, not an ex-date-adjusted base price. Probed read-only over 67 dates across both formats (125,389 symbol-date rows, 125,335 with a prior bar): 125,331 rows equal the symbol's own prior close exactly; the only four outliers were stocks resuming after 318–395-session gaps and one 3% move (ALLSEC) — none was a split or bonus. The two known events in the sample, RELIANCE 2017-09-07 (1:1 bonus) and HDFCBANK 2019-09-19 (split), both show previous close equal to the unadjusted prior close while the stored close halves. A symbol's prior close must be its last traded session, which the probe confirmed matches the reported field even across gaps. Corporate actions therefore still need an authoritative source.
- **The discontinuity detector (`data/discontinuities.py`) produces candidates, not corporate-action coverage.** `find_discontinuities(as_of, ...)` is read-only over stored bars and returns every session whose close is below 0.8 or above 1.25 times the symbol's last traded close (not the previous calendar session), with the nearest clean fraction (a/b, a and b in 1..10) and volume against the median of the symbol's 5 preceding bars. `python -m data.discontinuities --as-of YYYY-MM-DD --out FILE SYMBOL...` writes the candidate file for hand confirmation; expanding the universe starts there. It cannot see dividends (a cash dividend is a few percent, far inside the band), rights issues or small-ratio actions, cannot tell a split from a demerger (TATAMOTORS 2025-10-14) or a crash (ADANIENT 2023-02, the 2020-03 sell-off), cannot recover exact ratios, and never sets `corporate_actions_checked_at`. Exclusion comes from the universe rule: a symbol with `corporate_actions_checked_at` unset stays out of backtests, so an unreviewed discontinuity never reaches one.
- **The corporate-actions candidate list is built from current Nifty 50 constituents, so it is a test universe, not a survivorship-free one.** Symbols that left the index, and pre-rename history of renamed constituents (e.g. ETERNAL starts 2025-04-09, TMPV 2025-10-24), are absent from it. Dividends are not covered by this method. The list is a CSV kept outside the repo for hand confirmation against company announcements.
- **Hand-confirmed corporate actions are ingested (`data/ingest_corporate_actions.py`, 2026-11-04).** 49 confirmed rows (40 split / bonus / split+bonus, 4 demerger, 4 rights, 1 dividend) for the Nifty 50 candidate list plus IRCTC, including small bonuses added by hand: ICICIBANK 2017-06-20 and BEL 2017-09-28 (both factor 10/11, no source URL recorded), NTPC 2019-03-19 (factor 5/6) and NTPC's 2015-03-20 Rs 12.50 bonus debentures, treated as a dividend, from `C:\Users\Pruthiv\nse-work\corporate_actions_candidates_nifty50.csv`. Factors come only from the entered `ratio_from`/`ratio_to` (the price factor: 1,2 multiplies earlier prices by 1/2; 2,3 by 2/3), never from the observed price ratio, and `nearest_clean_fraction` is ignored (it matched IRCTC's 1:5 split to 2/9). `split+bonus` is one event with one combined factor. The ingest prints announced vs observed for each row and flags pairs more than 10% apart; only IRCTC 2021-10-28 flagged (+10.6%, the stock rallied that day), which is expected. A re-run is a no-op and a changed factor for an existing row is refused. `get_adjusted()` is tested against RELIANCE 2024-10-28, HDFCBANK 2025-08-26 and IRCTC 2021-10-28.
- **`corporate_actions_checked_at` is set for 48 symbols (47 in the universe, plus IRCTC for its test), and it means "no unexplained large discontinuity remains", not "complete".** A row marked `n` is verified as "not a corporate action" (e.g. COVID crash), so it counts as confirmed (user decision, 2026-11-04).
  - **29 have a confirmed action and no unexplained row:** BAJAJFINSV, BAJFINANCE, BEL, BSE, DRREDDY, EICHERMOT, GRASIM, HCLTECH, HDFCBANK, HINDUNILVR, ICICIBANK, INFY, IRCTC, ITC, JSWSTEEL, KOTAKBANK, LT, M&M, NESTLEIND, NTPC, ONGC, POWERGRID, RELIANCE, SHRIRAMFIN, TATACONSUM, TATASTEEL, TCS, TECHM, TRENT.
  - **18 were checked by the user against each company's corporate-action history and found to have no split, bonus or rights issue since 2015 (`--reviewed`):** ADANIPORTS, APOLLOHOSP, ASIANPAINT, AXISBANK, BAJAJ-AUTO, CIPLA, COALINDIA, HDFCLIFE, HINDALCO, INDIGO, JIOFIN, MARUTI, MAXHEALTH, SBILIFE, SBIN, SUNPHARMA, TITAN, ULTRACEMCO.
  - **ETERNAL has no recorded action since its rename on 2025-04-09:** Trendlyne shows no rights issue, and the discontinuity screen shows no move outside 0.8–1.25. This was a Trendlyne and price check, not a hand check of company records. Its largest move is +10.3% on 2025-07-22.
  - **Blind spots:** the screen behind the first group only caught one-session drops below 0.8 and rises above 1.25, so small bonuses and spin-offs may still be missed there. The rights check rests on Trendlyne alone. Ordinary dividends are not adjusted (NTPC's bonus debentures are the one dividend row). Treat the flag as weaker than the spec's "verified from an authoritative source" until a real source exists.
- **Excluded from the universe, and never marked covered (`_KNOWN_GAPS` in `data/ingest_corporate_actions.py`):**
  - **ADANIENT:** renewable-energy spin-off, ex-date 2018-04-05, is missing, and the 2017-04-26 drop (-21%) is unexplained.
  - **BHARTIARTL:** neither rights issue is entered, because no NSE factor was found for one (see below).
  - **TMPV:** bars only from 2025-10-24, too little history.
- **Demerger factors come from NSE's special pre-open price: factor = discovered ex-date price / prior close, entered as `ratio_from`/`ratio_to`.** `adj_volume` is unchanged. NSE's F&O circulars publish no factor for a demerger: they expire the contracts and relist them after the pre-open session. That session is the exchange's own price discovery of the stock without the demerged business, so it is the closest thing to an official factor, and it is not an estimate from a day's trading: the day's close also carries that day's market move. A row is ingested only where the stored ex-date open matches a published discovered price within 0.5%, and a confirmed demerger with no factor blocks a symbol from being marked covered.
  - **Ingested:** RELIANCE 2023-07-20 (2580 / 2841.85), ITC 2025-01-06 (455.60 / 481.60), HINDUNILVR 2025-12-05 (2422 / 2462.20). Stored open equals the published price in all three.
  - **GRASIM 2017-07-19 is the one exception (1070.05 / 1307.80, user-approved):** normal opening auction, no special pre-open session existed in 2017; not checked against a published price. The company's cost apportionment (94.66% / 5.34%) is book-value based and cannot be used.
  - **Circulars showing the expire-and-relist treatment:** [RELIANCE](https://nsearchives.nseindia.com/content/circulars/FAOP57525.pdf), [ITC](https://nsearchives.nseindia.com/content/circulars/FAOP65846.pdf), [GRASIM](https://nsearchives.nseindia.com/content/circulars/FAOP35239.pdf), [HINDUNILVR](https://nsearchives.nseindia.com/content/circulars/FAOP71509.pdf), [ADANIENT 2018-09-06](https://nsearchives.nseindia.com/content/circulars/FAOP38747.pdf).
- **Residual risk: the original 23 universe symbols were screened for demergers, and none beyond those already listed was found, but a price screen cannot prove absence.** The screen was a one-session drop below 0.97 with a relative ratio (against the median of all symbols that day) below 0.95. It returned 292 rows (35 known actions, 257 others), accepted by the user on 2026-11-04. The largest are attributed to news: INFY 2019-10-22 (whistleblower), DRREDDY 2015-11-06 (FDA warning letter), BSE 2024-04-29 (SEBI fee), ONGC 2022-07-01 (windfall tax). The screen also missed ITC's own demerger (relative ratio 0.9524), so it can miss real events.
- **Rights issues use TERP / prior close at the full issue price, which matches NSE's own F&O factors.** TERP = (N x prior close + R x issue price) / (N + R) for an R-for-N issue, entered as `ratio_from`/`ratio_to` under `action_type = rights`; `adj_volume` is unchanged. Partly paid issues still use the full issue price, as NSE does. Ingested, with NSE's factor beside ours: TATASTEEL 2018-01-31, one combined row (0.942411, NSE 0.942411); RELIANCE 2020-05-13 (0.990610, forum-reported NSE figure 0.990610); GRASIM 2024-01-10 (0.996040, NSE 0.995989, difference unexplained); TATACONSUM 2024-07-26, 1-for-26 at Rs 818 (0.987723, broker-quoted NSE figure 0.987724). Shriram Transport's 2020-07-09 issue predates the first SHRIRAMFIN bar on 2022-12-20, so that series needs no adjustment. Trendlyne's rights pages are the only source for symbols showing no rights issue.
- **Renamed symbols keep history only from their rename.** SHRIRAMFIN from 2022-12-20, TATACONSUM from 2020-02-27 and ETERNAL from 2025-04-09 are in the universe on that basis. Bars under the old symbols (SRTRANSFIN, TATAGLOBAL, ZOMATO) are separate and not used.
- **Open: BHARTIARTL stays excluded because its 2019 rights issue has no NSE factor to check.** The user's condition was that both factors match an NSE-published factor within 0.01%. 2021-09-27, 1-for-14 at Rs 535, prior close 739.40: ours 10886.60 / 11091.00 = 0.981570, [NSE 0.981571](https://nsearchives.nseindia.com/content/circulars/FAOP49720.pdf), which matches. 2019-04-23, 19-for-67 at Rs 220, prior close 349.40: ours 27589.80 / 30048.40 = 0.918178, but no NSE circular or factor was found. Neither is ingested.
- **ADANIENT's history before 2018-09-06 must be excluded from every backtest universe.** This is a rule for the Phase 2 universe, not enforced in the database. TATAMOTORS 2025-10-14 looks like a demerger (a 0.598 one-session drop) and is not yet reviewed; the current Nifty 50 symbol TMPV only has bars from 2025-10-24.

---

## Phase 2 — Backtest harness

### Strategy interface

```python
class Strategy(Protocol):
    def on_bar(self, ctx: Context) -> list[Order]: ...
```

`Context` exposes bars **only up to and including the current bar**. This must be enforced structurally — the strategy is handed a sliced/immutable view, not the full series with a date index it could accidentally read past. Add a test that asserts a strategy attempting to read a future bar raises.

### Engine

- Enforce the Phase 1 price-basis rule: strategies and indicators see adjusted series only; fills, position sizing, costs and the liquidity filter use raw as-traded prices and volume. A bar's adjusted level must never reach rupee arithmetic.
- Event loop over trading days.
- Orders submitted on bar `t` fill on bar `t+1` open. No same-bar fills.
- Track positions, cash, equity curve, per-trade log.
- Configurable universe, date range, position sizing, max concurrent positions.

### Fill assumptions
Fills are worse than the bar's open by 0.1% per side, for this large-cap universe. One configurable number, used everywhere. Do not fill at last-traded or mid price.

### Position sizing and windows (fixed before any backtest)
- Equal weight, max 10 concurrent positions, starting capital Rs 5 lakh. No leverage, no shorting. Delivery trades only.
- Walk-forward: train on 3 years, test on the following 1 year, step 1 year, starting 2015. Reported results come only from test windows.
- Final holdout: 2025-11-01 to the latest date stays untouched until Phase 5's final run. No backtest may read it before then, enforced in code.
- Required tests: a strategy reading tomorrow's bar raises; a hand-computed round trip matches the cost model to the paisa; buy-and-hold of one symbol over a known period matches a hand-computed return; no fill on a no-bar day.

### Engine decisions (fixed before any strategy runs, 2026-11-04)
- **Sessions:** Muhurat and DR-drill sessions are dropped from the calendar and from bars at load. Budget, outage and full DR sessions stay.
- **Corporate actions while held:** quantity scales by the change in `adj_factor`, so a position keeps its value across an ex-date. For demergers and rights this is a stand-in for the value the holder receives, and can leave fractional shares.
- **No-bar days:** a buy with no bar on its fill session is dropped; a sell waits for the symbol's next bar. An open position is valued at its last close.
- **End of a run:** open positions are sold at the last close, less slippage and costs, and marked `forced_exit`.
- **Gross vs net:** gross equity is net equity plus all charges and slippage, on the same trades.
- **Sizing:** whole shares, targeting equity / max positions at the previous close, cut until the cash covers the charges.
- **Charges:** rounded to the paisa per component per fill. Current rates apply to every year, though past rates differed.
- **Returns exclude ordinary dividends,** so results compare with a price index, not a total-return one.
- **Rates:** verified by the user 2026-11-04 against Zerodha's charges page and the NSE circular (Rs 307 per crore from 2026-03-01). Current rates are applied to all years; pre-July-2020 stamp duty varied by state. Known small inaccuracy.
- **Benchmark gap accepted as survivorship bias (user decision, 2026-11-04).** Buy-and-hold of the current-constituent universe, 2016-01-01 to 2025-10-31: net CAGR 19.08% against 12.69% for the Nifty 50. The universe is today's Nifty 50, so absolute returns are inflated by roughly 6 points a year versus the index. **Reports must present strategies only relative to the same-universe baselines, never as standalone absolute returns.**

### Cost model

Put all rates in `harness/costs.yaml` with a comment recording the date they were checked — these change with regulation and must not be hardcoded in logic.

Components to model for NSE equities:

- Brokerage (delivery vs intraday differ; flat-fee-or-percentage-whichever-lower structures are common)
- STT (differs delivery vs intraday, and buy vs sell side)
- Exchange transaction charges
- SEBI turnover fees
- Stamp duty (buy side)
- GST on brokerage + transaction charges
- Slippage

**Verify current rates against the broker's published charge list and NSE circulars before trusting any backtest output.** Do not use rates from model knowledge.

### Metrics
Trade count, win rate, average win/loss, gross return, net return after costs, CAGR, max drawdown, Sharpe, exposure, turnover. Always report gross and net side by side — the gap is usually the whole story.

### Walk-forward
Split the date range into sequential train/test windows. Any parameter tuning happens on train windows only; reported results come from test windows only. Refuse to report a single figure fitted on the whole series.

### Done when
A trivial strategy (e.g. buy-and-hold NIFTY constituents) reproduces a known benchmark return within a tolerable margin, and the look-ahead test passes.

---

## Phase 3 — Support/resistance and trendline detection

Pure functions over a price series. No strategy logic here — this is feature generation.

### Pivots
`high[i]` is a swing high if it is the maximum over `[i-k, i+k]`, default `k=5`. Inverse for lows.

**Confirmation lag:** a pivot at index `i` is not knowable until index `i+k`. Every returned pivot must carry a `confirmed_at` index, and the harness must filter on it. This is the most common source of fake S/R backtest returns.

### S/R levels
Two independent methods, both implemented:

1. **Pivot clustering** — 1D KDE or histogram binning over pivot prices. Score clusters by touch count, recency weighting, and volume at touching bars.
2. **Volume profile** — histogram total volume by price bucket over a lookback window. High-volume nodes are levels directly, no pivot step.

### Trendlines
Primary method: **convex hull**. The lower hull vertices of the price series are exactly the points a support line can pass through without being violated by any bar in the window; the upper hull gives resistance. O(n log n), deterministic, no arbitrary pair selection. Filter output segments by minimum span and slope bounds.

Secondary method: RANSAC over swing lows, for tolerance to minor violations.

### Constraints

- **Normalise tolerance.** "Within ₹2" is meaningless across price scales. Use ATR-relative or percentage bands.
- **Log price scale** for trendline fitting on windows longer than a year.
- All functions take a `as_of` index and must not read beyond it.

### Done when
Levels and lines are reproducible, respect `as_of`, and render sanely on 20 manually inspected charts.

---

## Phase 4 — Null hypothesis validation

**Gate. Nothing downstream is trustworthy until this passes.**

### Synthetic data
Generate random walks with per-symbol volatility matched to real series (bootstrap real returns, and separately GBM with matched sigma). Same length, same bar count.

### Test
Run the Phase 3 detector over 100 real symbols and 100 synthetic series. Compare:

- Levels detected per series
- Mean touch count per level
- Forward-looking hit rate: how often price reverses within X ATR of a detected level

### Fixed test design (written 2026-11-04, before the detector ran on any real data)
- **Series:** each universe symbol's adjusted bars to 2025-10-31 (the holdout stays shut), against 20 synthetic series per symbol from each generator: bootstrap of its real daily log returns, and GBM with its mean and standard deviation. Same length and start price. Each synthetic bar borrows a real bar's high/low/open shape and volume. Seed 20261104.
- **Detector:** pivots k=5, pivot-cluster levels over 252 sessions with 0.5 ATR(14) clustering tolerance and at least 2 touches. Volume-profile levels are reported alongside.
- **Sampling:** every 21 sessions, once 252 sessions of history exist.
- **Reversal:** a level counts as approached on the first of the next 63 bars within 0.25 ATR of it. Within 20 bars after that, the first close at least 1 ATR back on the original side is a reversal, and the first close at least 1 ATR through the level is a break. Neither is not counted. Hit rate = reversals / (reversals + breaks).
- **Comparison:** per symbol, real against the mean of its 20 synthetic series, for levels per date, touches per level and hit rate. Two-sided Wilcoxon signed-rank test across symbols.
- **Pass rule:** on pivot-cluster levels, real's hit rate must beat **both** generators with a median per-symbol advantage of at least 2 percentage points and p < 0.01. Otherwise the gate fails, and the user decides what happens next. Thresholds are not changed to make it pass.

### Result (2026-11-04): the gate failed
Run from commit `c22abf9`, seed 20261104, 46 of the 47 symbols (ETERNAL has too few bars before the holdout). Full output: `C:\Users\Pruthiv\nse-work\phase4_gate.json`.

| Pivot-cluster levels, per symbol | Real median | Bootstrap median | GBM median | Median advantage vs bootstrap | vs GBM |
|---|---|---|---|---|---|
| Hit rate | 59.3% | 58.5% | 67.7% | +1.1 pts, p = 0.24 | -7.8 pts, p < 0.001 |
| Touches per level | 4.02 | 3.99 | 4.71 | +0.09, p = 0.14 | -0.72, p < 0.001 |
| Levels per date | 6.21 | 6.30 | 6.12 | -0.07, p = 0.20 | +0.15, p = 0.06 |

Real prices do not beat random walks on the pass rule. Volume-profile levels fail the same comparison on hit rate (+1.2 pts, p = 0.12; -7.4 pts, p < 0.001). A raw hit rate near 60% means nothing on its own, because random walks score the same or higher.

**Decision (user, 2026-11-06): no level-based strategy runs.** Strategies 1 (support bounce) and 2 (resistance breakout) are dropped because pivot-cluster and volume-profile levels failed the gate. The detector and its thresholds are unchanged.

### Trendline gate: fixed design (written 2026-11-06, before it ran on any data)
Measures what strategy 3 relies on: after a close above a qualifying descending trendline, does price continue upward more often than after the same event on random series?
- **Series:** each universe symbol's adjusted bars to 2025-10-31, against 20 synthetic series per symbol from each generator, built as in the level gate. Seed 20261106.
- **Event:** on session t, with lines fitted on the 252 sessions ending at t-1: a resistance line from `find_trendlines` with a negative slope, a span of at least 40 sessions and at least 3 touches, where the close at t-1 is at or below the line and the close at t is above it. One event per session per series, however many lines cross.
- **Outcome:** from the event close, the first close within 40 bars at least 2 ATR(14) above it is a continuation, and the first at least 2 ATR below it is a failure. Neither is not counted. These match strategy 3's 2 ATR stop and 40-session limit. Hit rate = continuations / (continuations + failures).
- **Comparison:** per symbol with at least one event, real against the mean of its synthetic series. Two-sided Wilcoxon signed-rank test across symbols.
- **Pass rule (same as the level gate):** real's hit rate must beat **both** generators with a median per-symbol advantage of at least 2 percentage points and p < 0.01. If it fails, strategy 3 is dropped. Thresholds are not changed to make it pass.

### Trendline gate result (2026-11-06): failed, so strategy 3 is dropped
Run from commit `153fbf3`, seed 20261106, 46 of the 47 symbols. Full output: `C:\Users\Pruthiv\nse-work\trendline_gate.json`. Real median hit rate 59.4%, bootstrap 57.0%, GBM 56.5%. Median advantage +2.7 pts against bootstrap (p = 0.12) and +0.8 pts against GBM (p = 0.17). Real has 1,819 events (1,703 resolved); the mean across synthetic series is 1,744 for bootstrap and 1,239 for GBM. Neither comparison reaches p < 0.01, and GBM's advantage is also under 2 points.

### Interpretation
- Real ≈ synthetic → the detector is measuring artifacts of its own algorithm, not market structure. Stop. Change the detector, not the threshold.
- Real significantly higher → proceed.

Report as a distribution comparison with a significance test, not a single number.

### Done when
The comparison is written up with numbers, and the result is stated plainly either way — including if the answer is that the detector finds nothing.

---

## Phase 5 — Strategy library

Encode these setups as deterministic rules. Parameters are fixed here and are not to change after results. Strategies 1, 2 and 3 are dropped (their detectors failed the Phase 4 gates) and are kept here only as the record of what was planned:

1. **Support bounce (dropped):** close within 0.5 ATR above a support level with at least 3 touches, then a higher close next day. Exit at nearest resistance, stop 1 ATR below support, max 20 sessions.
2. **Resistance breakout (dropped):** close above a resistance level with at least 3 touches, volume above 1.5x its 20-day median. Exit trailing stop 2 ATR, max 40 sessions.
3. **Trendline break (dropped):** close above a descending trendline spanning at least 40 sessions with at least 3 touches. Exit trailing stop 2 ATR, max 40 sessions.
4. **Moving average crossover:** 50-day crosses above 200-day. Exit on cross back below.
5. **Range breakout:** 20-day range narrower than its 120-day median range, then close above the 20-day high. Exit trailing stop 2 ATR, max 30 sessions.
6. **RSI(14) mean reversion:** RSI below 30 while close is above the 200-day average. Exit when RSI above 50 or after 10 sessions.

Baselines in the same table: buy-and-hold equal-weight universe, and a random-entry strategy with the same holding periods.

Each strategy is a separate module with explicit parameters and a docstring stating the source of the rule.

### Run decisions (fixed 2026-11-06, before any strategy or baseline has run)
- **Reading the rules, all on adjusted bars:**
  - Moving averages are simple averages of the close. A crossover is SMA50 above SMA200 today and at or below it on the symbol's previous bar.
  - Range breakout: the 20-day range (highest high minus lowest low) over the 20 bars before today must be below the median of that range over the previous 120 sessions, and today's close above the highest high of those 20 bars.
  - RSI is Wilder's RSI(14), as in `harness/indicators.py`.
  - A trailing stop is the highest close since entry less 2 x today's ATR(14). A close below it sends a sell.
  - A session limit counts the symbol's bars since entry, including the entry bar.
  - Signals need a bar today. Exits fill at the next open, like entries.
- **Same-day signals beyond the free slots** are filled in alphabetical order. The engine skips the rest and logs them.
- **Windows:** each test window starts fresh with Rs 5 lakh, 10 positions and a new strategy, and force-closes at its end. Indicators may read history from before the window. Window returns are chained for CAGR, drawdown and Sharpe. Turnover is the session-weighted mean across windows.
- **Buy-and-hold baseline:** each window, buys each symbol eligible on its first session, equally weighted across that count. It uses Rs 5 crore, so whole-share rounding doesn't leave high-priced stocks out; results are compared in percent only. It pays the same costs and is sold at each window's end.
- **Random-entry baseline, one per strategy:** same trade count and holding periods per window as that strategy, with each entry on a random session and a random eligible symbol, using the same engine, costs and limits. 20 runs, seed 20261106, and the median run's net CAGR is the comparison. Drawdown and Sharpe come from that same run.
- **Regime (one rule for all):** a universe index built from the equal-weight mean of each eligible symbol's daily open, high, low and close relative to its previous close. Wilder ADX(14) of that index at or above 25 is trending, otherwise sideways. Each session's return is assigned the regime known at the previous session's close, and each trade the regime on its signal session.
- **Verdict:**
  - **Passes:** net CAGR above both baselines in the test windows, and the holdout does not contradict it.
  - **Holdout contradiction:** holdout net return below both baselines' holdout net returns.
  - **Works only in one regime:** fails overall, but its annualised net return beats both baselines in exactly one regime.
  - **Fails:** anything else.
- **Holdout:** runs once, from 2025-11-01 to the last stored bar, with all strategies and baselines at once. The run writes its results to a file and refuses to run again if that file exists.
- **Reporting:** the universe is today's survivors, so every result is shown beside its same-universe baselines, never as a standalone absolute return.

Run all through the harness with walk-forward evaluation. Report per strategy across test windows: trades, win rate, average win and loss, gross and net CAGR, max drawdown, Sharpe, exposure, and results split by market regime (trending vs sideways, using a fixed ADX rule decided before running). Then run the final holdout once, for all six, and report it separately. A strategy passes only if net returns beat both baselines in test windows and the holdout does not contradict it.

### Result (2026-11-06): no strategy passes
Test windows 2018-01-01 to 2025-10-31, holdout 2025-11-01 to 2026-11-02 run once, from commit `2d3c53b`. Full output: `C:\Users\Pruthiv\nse-work\phase5_test_windows.json` and `phase5_holdout.json`. The universe is today's survivors, so only the gaps to the baselines mean anything.

| Strategy | Test net CAGR | Same-universe buy-and-hold | Its random-entry baseline | Holdout net | Holdout buy-and-hold | Holdout random | Verdict |
|---|---|---|---|---|---|---|---|
| MA crossover | 3.95% | 18.39% | 9.63% | -11.22% | -4.44% | -1.70% | Fails |
| Range breakout | 7.13% | 18.39% | 8.50% | -12.27% | -4.44% | -6.35% | Fails |
| RSI mean reversion | 0.80% | 18.39% | 0.40% | +0.79% | -4.44% | -1.47% | Fails |

None beats both baselines in either regime, so none earns "works only in one regime". With nothing passing, Phase 6 has no strategy to show unless the user decides otherwise.

**Expect most to show no edge after costs.** That is the normal result and is a valid finding, not a failure. Do not tune parameters until something looks profitable — that is overfitting and the walk-forward split exists to catch it.

### Done when
The comparison table exists for all strategies with out-of-sample results only.

---

## Phase 6 — Screener and charting web app

Only include strategies that survived Phase 5.

- FastAPI backend over the existing database.
- Screening endpoint: structured filters (price range, sector, industry, market cap band, volume, plus any surviving setup flags) → SQL query.
- Nightly job runs surviving setups across the universe, stores a shortlist, emails it pre-market.
- Chart endpoint returns OHLCV plus detected levels and trendlines for one symbol.
- Frontend: candlestick chart with overlays. Lightweight Charts or similar.

### Done when
A morning shortlist is delivered and charts render with overlays.

---

## Working rules for this repo

- One phase at a time. State which phase you are in before making changes.
- Write the test before the implementation for anything in `harness/` or `detect/`.
- Every function that touches a time series takes an explicit `as_of` and must not read beyond it. Treat any violation as a bug of the highest severity — it silently produces good-looking, worthless results.
- Do not add configuration options, abstraction layers, or plugin systems that no current phase needs.
- Report negative results plainly. A strategy with no edge is the expected finding.

---

## Future Enhancements — Backlog

**This is a backlog, not a plan.** Nothing here is current work and nothing here gets built early. Each item is gated on its prerequisite phase being both *complete* and *proven* — meaning that phase's done-condition is met, not merely that its code exists. Each item also needs its own done-condition written before implementation starts.

Everything above still governs: the non-goals stand, the phase order stands, and the no-premature-abstraction rule stands. In particular, do not add scaffolding, config surface, or abstraction layers to earlier phases in anticipation of anything listed here.

### Depends on Phase 1 and the Phase 5 result

- **Point-in-time universe.** Rebuild the universe from historical Nifty 50 constituents (point-in-time membership) to remove the survivorship bias in today's-constituents backtests. Each added symbol needs the same corporate-action verification first.

### Depends on Phase 3 (S/R and trendline detection)

- **Multi-timeframe confluence.** Detect S/R levels independently at daily and weekly resolution, then cross-check for overlap. A level confirmed on both timeframes is a stronger signal than either alone. Both resolutions must respect the same `as_of` discipline — a weekly bar is only knowable once its final constituent daily bar has closed.
- **Volume-weighted level strength.** Add volume-at-touch as a third weight in pivot clustering, alongside touch count and recency.

### Depends on Phase 5 (strategy library)

- **Regime detection.** Tag periods as trending vs ranging (e.g. ADX-based) and report strategy performance conditioned on regime rather than pooled. Note that conditioning multiplies the number of reported results, which increases multiple-comparisons risk — regime splits must be decided on train windows, never chosen after seeing which split flatters a strategy.
- **Portfolio-level backtest metrics.** Cross-strategy correlation and combined drawdown when several strategies run concurrently, rather than per-strategy metrics alone. Two strategies that each look survivable can be the same bet wearing different clothes.
- **Sentiment as a feature column.** A daily sentiment score derived from news/filings, stored alongside price data and consumed by deterministic rules. This does **not** relax the no-LLM-in-signal-path rule: the score is an input feature, the decision rule stays deterministic Python. Two hard requirements follow from the rest of this spec — (a) scores must be point-in-time, carrying the timestamp the underlying news was public, or the whole series is look-ahead contaminated; and (b) if the score is model-generated, the generated scores must be frozen and versioned on disk, because a backtest over a non-reproducible feature cannot be re-run or trusted.

### Depends on Phase 1 being stable for equities first

- **F&O data as a second asset class.** NSE bhavcopy also publishes derivatives, reachable through the same ingest pipeline, adding open interest and put-call ratio as candidate features. Do not start this until the equity data layer is complete and its done-condition is met — including corporate-actions coverage, since a second asset class widens the same unverified-coverage hole rather than closing it.
