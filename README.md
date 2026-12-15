# NSE technical analysis research

This project tested whether common price-and-volume trading rules would have made money on large Indian stocks (NSE) after real trading costs. The answer was no. Support and resistance levels and trendline breaks failed a test against random price series, so the three strategies built on them were dropped before any backtest. The other three strategies (moving average crossover, range breakout and RSI mean reversion) were backtested, and none passed. **No strategy here showed an edge after costs.** The project is finished, and this repo is the record of how it was tested.

This is research code, not investment advice.

## The question

Which price-and-volume strategies would have made money on large, liquid NSE stocks after all trading costs and constraints, and in which market conditions?

A strategy passed only if both of these were true:

- Its net return beat **both** baselines in the walk-forward test windows: buying and holding the same stocks, and random entries with the same trade count and holding periods.
- A final holdout period, run once, did not contradict that.

## The universe, and its main flaw

The universe is the current Nifty 50 stocks whose corporate actions were checked: 47 symbols. ADANIENT, BHARTIARTL and TMPV are left out because their history is incomplete or could not be adjusted reliably.

**This universe has survivorship bias.** It is today's index members, tested on their past. Companies that did badly and left the index are missing, so every absolute return is too high. From 2016-01-01 to 2025-10-31, buying and holding this universe returned a net CAGR of 19.08%, against 12.69% for the Nifty 50 itself.

So only the gap between a strategy and its same-universe baselines means anything. Don't read any return below as what someone would have earned.

## Method

### Data

- **Prices:** NSE's daily bhavcopy files, 2015 to 2026, for the EQ, BE and BZ series. Stored prices are never overwritten.
- **Trading calendar:** a day counts as a session only if the date inside NSE's file matches the date requested. NSE can answer a holiday request with the previous session's file.
- **Corporate actions:** splits, bonuses, demergers and rights issues were confirmed by hand. Adjustment happens when prices are read, so the raw prices stay as traded.
- **Two price bases:** adjusted prices are used for returns and indicators. Raw prices are used for anything in rupees, such as costs, position sizes and liquidity.

### Backtest engine

- A signal on one day fills at the next day's open, 0.1% worse than that price. If the stock has no bar that day, nothing fills.
- Strategies only receive data up to the current bar, and a test checks that reading a future bar raises an error.
- Costs cover brokerage, STT, exchange and SEBI charges, stamp duty, GST, depository charges and slippage. The rates and their sources are in [harness/costs.yaml](harness/costs.yaml).
- Starting capital is Rs 5 lakh, with at most 10 equal-weight positions, delivery trades only, no leverage and no shorting.
- On each date, a stock is eligible only if it traded on at least 90% of the prior 60 sessions and its median daily traded value was at least Rs 5 crore.
- Walk-forward windows are 3 years of training and 1 year of testing, moving forward 1 year at a time. Reported results come only from test windows.
- The holdout, from 2025-11-01 onwards, was locked in code and run once.

### Random-walk test (Phase 4)

A chart pattern detector will find patterns in random data too. So before any level or trendline strategy could run, its detector had to do better on real prices than on random ones.

- Each real series was compared with 20 random series from each of two generators: a bootstrap of the stock's own daily returns, and geometric Brownian motion (GBM) with matching drift and volatility.
- The pass rule was written down before the test ran: the real hit rate had to beat **both** generators, with a median advantage of at least 2 percentage points and p < 0.01.
- For levels, a hit means price reversed at the level instead of breaking through it. For trendlines, it means price kept rising after closing above a falling line.

## Results

### Phase 4: the random-walk gates failed

Support and resistance levels, 46 of the 47 symbols (ETERNAL has too few bars before the holdout):

| Pivot-cluster levels, per symbol | Real median | Bootstrap median | GBM median | Median advantage vs bootstrap | vs GBM |
|---|---|---|---|---|---|
| Hit rate | 59.3% | 58.5% | 67.7% | +1.1 pts, p = 0.24 | -7.8 pts, p < 0.001 |
| Touches per level | 4.02 | 3.99 | 4.71 | +0.09, p = 0.14 | -0.72, p < 0.001 |
| Levels per date | 6.21 | 6.30 | 6.12 | -0.07, p = 0.20 | +0.15, p = 0.06 |

Real prices did not beat random walks on the pass rule. A hit rate near 60% looks good on its own, but random walks scored about the same or higher. Levels based on traded volume failed the same comparison.

The trendline test failed too. The real median hit rate was 59.4%, against 57.0% for the bootstrap and 56.5% for GBM. The median advantage was +2.7 points over the bootstrap (p = 0.12) and +0.8 points over GBM (p = 0.17).

The support bounce, resistance breakout and trendline break strategies were dropped as a result.

Full summaries: [results/phase4_gate.txt](results/phase4_gate.txt) and [results/trendline_gate.txt](results/trendline_gate.txt).

### Phase 5: no strategy passed

Test windows run from 2018-01-01 to 2025-10-31, and the holdout from 2025-11-01 to 2026-11-02.

| Strategy | Test net CAGR | Same-universe buy-and-hold | Its random-entry baseline | Holdout net | Holdout buy-and-hold | Holdout random | Verdict |
|---|---|---|---|---|---|---|---|
| MA crossover | 3.95% | 18.39% | 9.63% | -11.22% | -4.44% | -1.70% | Fails |
| Range breakout | 7.13% | 18.39% | 8.50% | -12.27% | -4.44% | -6.35% | Fails |
| RSI mean reversion | 0.80% | 18.39% | 0.40% | +0.79% | -4.44% | -1.47% | Fails |

- All three trailed buy-and-hold by a wide margin in the test windows.
- RSI mean reversion beat both baselines in the holdout, but on only 13 trades. It still fails, because it was far behind buy-and-hold in the test windows.
- No strategy beat both baselines in either trending or sideways markets.

Trades, win rates, drawdowns, Sharpe ratios, and gross and net returns for each strategy: [results/phase5_test_windows.txt](results/phase5_test_windows.txt) and [results/phase5_holdout.txt](results/phase5_holdout.txt). Those files cover the strategies only. The baseline figures above come from [CLAUDE.md](CLAUDE.md).

## Integrity rules

The full list is in [CLAUDE.md](CLAUDE.md). In short:

1. Reported results use only real data. Synthetic prices stay in their own module, and the engine refuses them.
2. Every test must be able to fail. Numerical tests are checked against values worked out by hand.
3. A failing test is never loosened to make it pass.
4. No look-ahead: nothing uses data from after the date it is calculated for.
5. Rules, parameters and dates are fixed before results are seen, and never changed to rescue a strategy.
6. Negative results are reported plainly. Results that look too good are treated as bugs first.

## Known limitations

- **Survivorship bias:** the universe is today's Nifty 50, as described above.
- **Dividends are excluded:** ordinary dividends are not in the returns, so compare results with a price index, not a total-return one.
- **Small bonuses may be missed:** for many symbols, the screen for corporate actions only caught one-session moves below 0.8 or above 1.25 times the prior close. Smaller bonuses and spin-offs could slip through.
- **Rights issues rest on one source:** for symbols showing no rights issue, Trendlyne was the only source checked.
- **Renamed stocks have short histories:** SHRIRAMFIN, ETERNAL and TATACONSUM only have data from the date of their rename.
- **Current costs are applied to every year,** although past rates were different.
- **Demergers and rights issues are approximated:** a held position keeps its value across the event, standing in for what the holder would have received.
- **Special session labels are inferred:** short sessions such as Muhurat trading were identified from the calendar, not from NSE circulars.

## How to run it

**No price data is included in this repo.** You download it from NSE yourself.

You need Python 3.11+ and PostgreSQL. Commands are for Windows PowerShell, run from the repo folder.

### 1. Install

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

### 2. Set up Postgres

In `psql`, as an admin user, create a role and two databases. The tests use their own database and refuse to run against the real one.

```sql
CREATE ROLE nse_app LOGIN;
\password nse_app
CREATE DATABASE nse_research OWNER nse_app;
CREATE DATABASE nse_research_test OWNER nse_app;
```

### 3. Create `.env`

```powershell
Copy-Item .env.example .env
```

The example expects Postgres on port 5000, so change the port if yours differs. The URLs contain no password. Put it in Postgres's own password file (`%APPDATA%\postgresql\pgpass.conf` on Windows, `~/.pgpass` elsewhere), or in `.env`, which git ignores.

### 4. Create the tables

```powershell
psql -h localhost -p 5000 -U nse_app -d nse_research -f data/schema.sql
```

The tests create their own tables in `nse_research_test`.

### 5. Run the tests

```powershell
python -m pytest
```

If Windows blocks psycopg's bundled DLL ("An Application Control policy has blocked this file"), add PostgreSQL's `bin` folder to `PATH` for that terminal. psycopg then uses PostgreSQL's own library.

### 6. Download the data

```powershell
python -m data.backfill --start 2015-01-01 --end 2026-11-02
python -m data.ingest_symbols
```

The backfill makes one request per calendar day with a short pause between requests, so it takes a while. If it stops, run it again and it skips the days already stored.

### 7. Add what had to be done by hand

Two inputs were prepared by hand and are not in this repo, so **a fresh copy will not reproduce the results exactly** until you recreate them:

- **Corporate actions.** `python -m data.discontinuities` writes a CSV of suspicious price jumps. Confirm each one against company announcements, then load the file with `python -m data.ingest_corporate_actions FILE --apply`. Until a symbol is checked, its data is marked as unverified.
- **Special session labels.** The backfill records weekend sessions as `unlabelled`, and does not record weekday Muhurat sessions. [CLAUDE.md](CLAUDE.md) lists the dates to label in the `special_sessions` table. Muhurat and disaster-recovery drill sessions are left out of backtests.

### 8. Run the analysis

```powershell
python -m validate.null_test phase4_gate.json
python -m validate.trendline_gate trendline_gate.json
python -m harness.phase5 test_windows phase5_test_windows.json
python -m harness.phase5 holdout phase5_holdout.json
```

The holdout command refuses to run if its output file already exists.

## Repo layout

| Folder | Contents |
|---|---|
| `data/` | Price download, corporate actions, symbol list, adjustment |
| `harness/` | Backtest engine, costs, metrics, walk-forward runs |
| `detect/` | Pivots, support and resistance levels, trendlines |
| `strategies/` | Strategy rules and baselines |
| `validate/` | Random series and the Phase 4 gates |
| `tests/` | Test suite |
| `results/` | Short text summaries of the final runs |

[CLAUDE.md](CLAUDE.md) is the full specification, including every design decision and when it was fixed.

## Licence

The code is under the [MIT licence](LICENSE). NSE's data is not included and has its own terms.
