# Equity Intraday Intelligence — audit and implementation plan

Status: **for review**. No strategy engine has been changed for this work.
Audit date: 2026-12-23.

## 1. Summary

- The repository already has most of the building blocks: a NIFTY 100 universe and daily momentum ranking
  (`public-web/momentum_engine.py`), intraday pattern logic for indices (`public-web/index_signals.py`),
  an Indian cost model (`india-timemachine`), catalyst tools (`india-news`, `india-analyst`, `india-insiders`),
  a paper-trading journal that runs every 5 minutes on GitHub Actions (`public-web/paper.py`, `paper-data` branch)
  and a deployed dashboard (`public-web`, Render).
- What is missing is the core of the request: **multi-year intraday data, a multi-strategy intraday backtester
  with walk-forward validation, per-stock profiles, and a learning loop**. Nothing in the repo backtests more
  than 60 days of intraday data, and the only intraday backtester (`india-timemachine`) handles one stock and
  one rule (ORB) at a time, with no slippage and no walk-forward.
- **Data is feasible.** The Upstox historical-candle API is public (no login), serves 5-minute bars with volume
  back to at least February 2022 for stocks and sector indices, is split/bonus adjusted, and answered
  20 requests in 1.6 s without throttling. Yahoo only serves 60 days of 5/15/30-minute bars.
- **Expectation to set now:** intraday edges in large caps are thin after costs (round trip ≈ 0.06–0.10 % incl.
  slippage). With 17 strategies × parameters × 3 timeframes × 2 sides × 100 stocks, most "winners" in a
  search are luck. The validation rules in section 6 are designed so that many stocks will end up
  **NO TRADE**; that is the intended behaviour, not a failure.

## 2. Audit of the existing application

### 2.1 Components

| Area | Where | Reusable for this project |
|---|---|---|
| Web app + dashboard | `public-web/app.py`, `static/index.html` (FastAPI, single page, tabs) | Yes: new tab + `/api/intraday/*` endpoints |
| NIFTY 100 universe, sectors | `public-web/data/ind_nifty100list.csv`, `momentum_engine.load_universe` | Yes (Phase 1) |
| Daily indicators (EMA, Wilder RSI, ATR, ADX, MACD, rolling VWAP, pivots, S/R zones) | `momentum_engine.py` 186–267 (stdlib) | Yes, move to a shared module |
| Daily momentum rank (trend, RS 12-1/6-1, sector, volume) | `momentum_engine.momentum_rank` | Yes: momentum / RS dimension of the intraday rank |
| Intraday patterns on 5-min bars (engulfing, piercing, star, hammer, tweezer, CPR, pivots, ORB levels, swing levels, higher-low breakout) | `index_signals.py` | Yes: pattern detectors, level builder |
| Live prices | `groww.py` (public), `kite_client.py`, `upstox_client.py` (login needed) | Yes |
| Live intraday stock bars | Yahoo 5-min (60 d) in many modules; Upstox intraday endpoint (public, tested) | Use Upstox, Yahoo as fallback |
| Cost model (brokerage, STT, exchange, SEBI, stamp, GST; Zerodha 2026) | `india-timemachine/timemachine.py:332` (copied in `india-risk`, `india-budget`) | Yes: move to one shared `costs.py` |
| Intraday backtest | `india-timemachine` (Monte Carlo + ORB history replay, single stock, 60 d, no slippage) | Ideas only; a new engine is needed |
| Catalysts | `india-news` (NSE announcements + Google News), `india-analyst` (XBRL results, next results date), `india-insiders` (PIT, bulk/block deals) | Yes, via `skill_runner.run_skill` |
| Delivery % | `momentum_engine.delivery_pct` (NSE bhavcopy) | Yes |
| Paper journal + scheduler | `paper.py`, `.github/workflows/paper.yml` (every 5 min, journal on `paper-data` branch) | Yes: trade monitoring and daily performance history |
| Phone desk (Streamlit/FastAPI, pandas) | `india-day-trader-skill/phone_desk/` | Not reused: separate stack, no tests, local paths |
| DuckDB research schema | `india-day-trader-skill/data/db/research.duckdb` (tables `bars_ohlcv`, `strategies`, `backtest_runs`, `stock_profiles`, …) | Schema idea only: no code reads it, `duckdb` not installed |
| Tests | 365 `unittest` tests for the skills (offline fixtures) | Pattern to follow; nothing tests `public-web` or `phone_desk` |

### 2.2 Weaknesses found (to fix or work around)

1. No intraday history beyond 60 days anywhere; every intraday "backtest" is on ~42 sessions.
2. Equity calls on the phone desk used 5-minute ATR stops (≈0.2 %) and stale prior-close targets
   (partly fixed on 2026-12-22: ordered ORB levels, daily-ATR stops).
3. One fixed rule set for every stock; no per-stock evaluation of any strategy.
4. No slippage, walk-forward or out-of-sample testing anywhere except the daily momentum backtests.
5. Two opening-range definitions (3 vs 4 bars) and two RSI formulas (Wilder vs SMA) in different modules.
6. Cost model copy-pasted into three files; NSE holiday table hard-codes 2026 (2027 missing).
7. Duplicate folder `india-entry/india-exit/` (identical to `india-exit/`) breaks `tests/test_repo.py`;
   hard-coded `C:\Users\...\.cursor\skills` paths in `phone_desk/orchestrator.py:15` and
   `scripts/plan_watchlist_exits.py:15`; `orchestrator.py:20` expects a missing `research-engine` folder.
8. `india-day-trader-skill/.streamlit/credentials.toml` is committed; checked: it only holds `email = ""`.
9. The Kite MCP server configured in Cursor is failing, so Kite historical data is not available to agents.

### 2.3 Data availability (tested 2026-12-23)

| Need | Source | Status |
|---|---|---|
| 5-min stock bars, 2+ years | Upstox `v3/historical-candle/{key}/minutes/5/{to}/{from}` | **Available, public**, from 2022, adjusted, with volume; 1 month per request |
| 15/30-min bars | Build from 5-min (exact) | Available |
| Today's intraday bars | Upstox `v3/historical-candle/intraday/...` (public), Yahoo 1d/5m | Available |
| NIFTY 50 and sector indices, 5-min | Upstox `NSE_INDEX|Nifty 50`, `Nifty Bank`, `Nifty IT`, `Nifty Auto`, … | Available |
| Daily bars, 10 years | Yahoo (already used) | Available |
| Delivery % | NSE bhavcopy (already used) | Available |
| Results dates, announcements, insider/bulk deals history | NSE APIs via existing skills | Available locally; NSE needs cookies and is flaky from cloud IPs |
| Historical general news | Google News RSS | **Recent only** — cannot backtest "news-driven" beyond NSE filings and results dates |
| Bid-ask spread, market depth | Upstox/Kite quote APIs | **Live only, needs login**; history unavailable → use bar-based estimates (High-Low spread estimator, Amihud illiquidity, turnover) |
| Historical index constituents | niftyindices change notices | **Not automated** → survivorship bias remains (documented on every report) |
| FII/DII per stock | Not published per stock | Unavailable; only market-level FII/DII and bulk/block deals |
| Global markets | Yahoo daily (S&P 500 futures, Nasdaq, DXY, crude) | Available daily; intraday overlap with NSE is minimal |

## 3. Design principles

- **Order is fixed:** select stock → profile behaviour → discover strategy → validate → generate call. A call can
  only come from a strategy that is *currently validated for that stock*.
- **Stdlib-first, like `public-web`.** Research code may use numpy for speed if needed; the web app stays light
  (Render free tier: 512 MB RAM, no persistent disk).
- **Research runs offline** (locally or a nightly GitHub Action); the website only reads the small outputs
  (profiles, strategy registry, today's ranking, calls). Raw bars never ship to Render.
- **Everything versioned and logged:** every backtest run, parameter set, data period and result is written to a
  registry; strategy changes create a new version and keep the old one for rollback.
- **No look-ahead:** signals use closed bars only; entries at the next bar's open plus slippage; indicators
  computed incrementally; walk-forward parameters are chosen only from past data.

## 4. Target architecture

New package `public-web/intraday/` (one module per service in the request):

| Module | Responsibility | Reuses |
|---|---|---|
| `universe.py` | NIFTY 100 list, sectors, Upstox instrument keys, sector index map | `momentum_engine.load_universe`, `upstox_client.ensure_symbol_map` |
| `store.py` | Download + cache 5-min bars per symbol-month (gzip CSV), resample to 15/30-min, data-quality checks (gaps, zero volume, bad ticks), holiday calendar | new |
| `indicators.py` | One implementation of EMA, Wilder RSI, ATR, ADX, MACD, Bollinger, Supertrend, session VWAP, CPR, pivots (R1–R3/S1–S3), ORB, relative volume, BB width | moved from `momentum_engine`, `index_signals` |
| `costs.py` | Zerodha intraday charges + slippage model (2 / 3 / 5 bps a side by median 5-minute turnover, ×1.5 in the first 15 minutes and on stop exits) | `timemachine.charges` |
| `suitability.py` | Phase 1 daily scanner: volatility, liquidity, momentum, RS, volume, trend, news, setup readiness → score, rank, exclusion reasons | `momentum_engine` rank |
| `profile.py` | Phase 2 per-stock profile: volatility stats, beta/correlation to NIFTY and sector, gap behaviour, MFE/MAE, indicator predictive value, driver classification | new |
| `catalysts.py` | Event calendar (results dates, filings, bulk/block deals) and live news flags; event-day performance split | `india-news`, `india-analyst`, `india-insiders` |
| `strategies/` | The 17 strategy families as pure functions `signal(bars, i, params) -> Entry|None`, each with a small declared parameter grid | patterns from `index_signals` |
| `backtest.py` | Bar-by-bar intraday engine: next-bar entry, stop/target/trail, time exit 15:15, costs, slippage, MFE/MAE per trade, one position per stock | new |
| `discovery.py` | Phase 3/4: walk-forward search per stock × strategy × timeframe × side, selection rules, registry writes | new |
| `registry.py` | JSON-lines store of runs, versions, promotions, rollbacks | new |
| `levels.py` | Phase 5 daily levels + intraday updates with an audit log (reason, timestamp) | `index_signals._levels`, `_cpr` |
| `signals.py` | Phase 6 call generation from validated strategies, correlation/sector caps, call card | new |
| `monitor.py` | Phase 7 trade tracking (entry hit/missed, MFE/MAE, exits, slippage) + failure classification | `paper.py`, `tracker.py` |
| `learning.py` | Phase 8 decay detection, challenger strategies, promotion with sample-size and confidence rules | new |

Endpoints: `/api/intraday/scan`, `/api/intraday/stock/{symbol}`, `/api/intraday/strategies/{symbol}`,
`/api/intraday/calls`, `/api/intraday/failures`. Dashboard: new **Equity Intraday** tab with the five
sections from the request.

Storage: raw bars in `public-web/workspace/bars/` (gitignored, ≈100 MB compressed for 100 stocks × 5 years).
Outputs (`profiles.json`, `registry.jsonl`, `selected_strategies.json`, daily `rank_YYYY-MM-DD.json`) on a
`research-data` branch, read by the app like the existing `paper-data` journal.

## 5. Strategy library (Phase 3)

Each family gets 4–12 parameter combinations, fixed before testing (no open-ended optimisation):

1. VWAP breakout · 2. VWAP reclaim / rejection · 3. EMA 9/20 pullback · 4. EMA 20/50 continuation ·
5. Opening range breakout (15/30 min) · 6. Previous-day high/low breakout · 7. CPR breakout ·
8. Supertrend · 9. RSI momentum continuation · 10. MACD confirmation · 11. Bollinger squeeze breakout ·
12. Volume expansion breakout · 13. Breakout and retest · 14. Liquidity sweep reversal ·
15. Support/resistance reversal · 16. Mean reversion to VWAP · 17. News-driven momentum (event days only).

Common exit grammar for all: structural stop bounded by 0.5–2 × 15-min ATR, targets at 1R/2R/3R, optional
breakeven and trail, forced exit 15:15. Long and short evaluated separately. Timeframes 5, 15, 30 min.

## 6. Validation rules (Phases 3–4)

- Data: Feb 2022 → today (≈4.8 years). **Final holdout: the most recent 6 months, never used for selection.**
- Walk-forward: train 12 months → validate next 3 months, rolled every 3 months (≈12 folds before the holdout).
  Parameters are picked on train, scored on validate.
- A stock-strategy is **VALIDATED** only if all hold (after costs and slippage):
  - ≥ 60 trades in walk-forward validation folds, ≥ 15 in the holdout;
  - expectancy > 0 with the lower bound of a bootstrap 90 % confidence interval > 0;
  - profit factor ≥ 1.2 in validation and ≥ 1.1 in holdout;
  - positive in ≥ 60 % of folds and in both bullish and bearish NIFTY regimes (or explicitly restricted to one);
  - max drawdown and worst losing streak within limits set from the stock's own trade distribution;
  - beats two baselines: same entries at random times of day, and the universe-wide version of the strategy.
- Multiple-testing control: the number of combinations tried per stock is recorded and the required
  confidence is raised accordingly (Bonferroni-style on the bootstrap lower bound).
- If per-stock samples are too small, a strategy may be validated at **sector or universe level** and applied
  to the stock only if the stock's own results are not significantly worse.
- Otherwise the stock is **NO TRADE**.

## 7. Phased delivery

Each phase ends with tests, a written results note in `docs/`, and a review before the next phase.

| Phase | Deliverable | Acceptance |
|---|---|---|
| 0. Hygiene | Remove duplicate `india-entry/india-exit`, fix hard-coded paths, add 2027 holidays, shared `costs.py` + `indicators.py` with unit tests | Existing 365 tests pass; indicator tests vs. known values |
| 1. Data + daily scanner | `universe.py`, `store.py` (2022→today 5-min for 100 stocks + indices), `suitability.py`, `/api/intraday/scan`, scanner section of the tab | Data-quality report per stock; ranking reproducible from cached data; exclusion reasons shown |
| 2. Profiles | `profile.py`, `catalysts.py`, stock page (levels, indicators, dependency, driver class) | Every profile field computed from data with sample sizes; no hand-filled values |
| 3. Backtester + library | `backtest.py`, 17 strategies, costs/slippage; tests on synthetic bars with known outcomes | Engine reproduces hand-computed trades; no look-ahead test passes |
| 4. Discovery + validation | `discovery.py`, `registry.py`, strategy comparison section | Per-stock VALIDATED / NO TRADE list with full run log; results note with honest aggregate numbers |
| 5. Levels | `levels.py` with change log | Levels match manual calculation on sample days |
| 6. Calls | `signals.py`, call cards, correlation/sector caps | Calls only from validated strategies; paper journal books them |
| 7. Monitoring | `monitor.py`, failure classifier, failure section | Every closed call has MFE/MAE, exit reason and failure class |
| 8. Learning | `learning.py`, versioning, promotion/rollback | Promotions only with min samples + CI; history kept |

Live calls (Phase 6) start in **paper mode only**, run alongside the current engines for at least 4 weeks,
and are compared before anything replaces the existing equity calls.

## 8. Decisions (agreed 2026-12-23)

1. Costs: Zerodha intraday rates. Typical order size up to ₹1 lakh (slippage model sized for this).
2. Both BUY and SELL (intraday MIS shorts), always tested and reported separately.
3. Research runs locally on this PC; outputs are committed for the website to read.
4. Storage: plain gzip CSV + JSON, no DuckDB.
5. Phase 0 clean-up approved, then Phase 1.
