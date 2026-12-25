# New Equity Strategy Builder — Phase 0 audit

Audit date: 25 December 2026. Scope: the master prompt "AI-native Indian equity intraday & swing strategy discovery
engine". Nothing in the live engines was changed for this audit. Everything new from this prompt will live under one
dashboard section, **Equity → New Equity Strategy Builder**, and under `public-web/builder/` in code.

Findings are marked **[verified]** (checked in code, data or trade history on the audit date) or **[hypothesis]**
(plausible, not yet tested).

## 1. Summary

- A large part of the prompt already exists for **intraday**: NIFTY 100 universe, 5-minute data from 2022, a
  scanner, stock profiles, 17 strategy families, a cost-aware backtester, walk-forward validation per stock with an
  untouched hold-out, levels, paper calls, failure classes and a learning loop (`public-web/intraday/`, December
  2026, docs `equity-intraday-*.md`). Its result: **all 100 stocks NO TRADE** [verified]. Rebuilding it would
  duplicate working code, which the prompt forbids.
- The **swing** side is thin: one validated rule (RSI-2 dip-buy, Nifty 50 only, v2 since 24 Dec 2026), a NIFTY 100
  momentum ranking whose setups lost money, a flat 0.25 % cost, no per-stock discovery, no swing levels [verified].
  This is where the prompt adds the most, and where the evidence so far is more encouraging (daily strategies have
  validated; intraday ones have not).
- The losing equity calls the user saw came from the **swing dip-buy v1** and the **momentum "calls"**, not from
  intraday (which makes no calls) [verified, section 4].
- Main constraints: intraday costs are large relative to intraday edges; no point-in-time index membership; no
  reliable historical news archive beyond NSE filings and results dates; no database (JSON/CSV by an earlier
  decision); the Kite MCP integration is broken [verified].

## 2. Existing capabilities and reusable modules

| Prompt area | Existing module | State |
|---|---|---|
| Web app, dashboard | `public-web/app.py`, `static/index.html` (FastAPI, single page) | Working; Equity tab has sub-tabs since 24 Dec |
| NIFTY 100 universe, sectors, sector indices | `intraday/universe.py` (`stocks`, `SECTOR_INDEX`, 20 sector indices) | Working |
| 5-min stock + index candles 2022→today | `intraday/store.py`, cache `workspace/bars/` (7,381 files, 135 MB) | Working, quality report per stock |
| 1-min candles | Upstox public API serves them (tested Jun and Dec 2026) | Not used yet |
| Daily candles | Yahoo (10 y) in `swing_signals.py`, `momentum_engine.py`; Upstox daily from 2000 (tested) | Working (Yahoo); Upstox daily unused |
| Indicators (EMA, Wilder RSI, ATR, ADX, MACD, Bollinger, Supertrend, session VWAP, CPR, pivots, time-of-day relative volume) | `intraday/indicators.py` (tested) | Working |
| Intraday costs (Zerodha, slippage by liquidity) | `intraday/costs.py` | Working; **position size = capital ÷ price, not risk-based** |
| Intraday scanner (eligibility + score + exclusions) | `intraday/suitability.py`, `/api/intraday/scan` | Working |
| Stock profiles (volatility, beta, gaps, MFE/MAE, indicator value, driver class) | `intraday/profile.py`, `catalysts.py` | Working |
| 17 intraday strategy families, backtester, no-look-ahead tests | `intraday/strategies.py`, `backtest.py` | Working |
| Walk-forward discovery, pooled sector/universe fallback, registry | `intraday/discovery.py` | Working, all NO TRADE |
| Levels, calls, monitoring, failure classes, learning | `intraday/levels.py`, `signals.py`, `monitor.py`, `learning.py`, `journal.py` | Working, idle (no active strategy) |
| Swing dip-buy (Nifty 50), portfolio caps, paper journal | `swing_signals.py`, `paper.py` | Working (v2) |
| NIFTY 100 momentum ranking | `momentum_engine.py` | Working; labelled study-only |
| Catalysts: NSE announcements, results dates, insider/bulk deals | skills `india-news`, `india-analyst`, `india-insiders` via `skill_runner` | Working locally; NSE flaky from cloud IPs |
| Paper runner every 5 min | `live_runner.py` (Render), `.github/workflows/paper.yml` | Working |
| Charts with trades | Lightweight Charts, `/api/chart/index/{name}` | Index only |

Skills installed and relevant: `india-scanner`, `india-analyst`, `india-news`, `india-insiders`, `india-risk`,
`india-budget`, `india-entry`, `india-exit`, `india-timemachine`, `india-alerts`, `india-broker` (paper). MCP:
`user-kite` is in error (tools unavailable); no other market-data MCP is installed. No new dependency is needed.

## 3. Data coverage and limitations

| Need | Status |
|---|---|
| 5-min OHLCV, NIFTY 100 + indices, Feb 2022→today | **Available, cached** [verified] |
| 1-min OHLCV | Available from Upstox for recent months; depth of history not yet measured |
| 15/30/60-min | Built from 5-min (exact) |
| Daily OHLCV | Yahoo 10 y; Upstox from 2000 [verified for RELIANCE]. Split/bonus adjustment verified in Phase 1 (`docs/market-data-validation.md`); some demergers are not adjusted |
| Weekly | Built from daily |
| Bid/ask, depth | Live only, needs broker login; **no history** — bar-based spread estimates only |
| Corporate actions | Upstox 5-min is adjusted [verified in Phase 1]; raw unadjusted series **not stored** |
| Results dates, NSE filings | Available via skills; historical depth limited and fetched from NSE (cookies, rate limits) |
| General news history | **Recent only** (Google News RSS) — no backtestable news archive |
| Point-in-time NIFTY 100 membership | **Not available** → every backtest uses today's constituents (survivorship bias, flagged) |
| India VIX | Daily from Upstox (used in the index day-type study) |
| Market breadth (advance/decline) | Not stored; can be computed from the 100 cached stocks (NIFTY 100 breadth only) |
| Holiday calendar | 2026 and 2027 tables exist in `intraday` code |

Raw vs adjusted: the cache holds **adjusted** prices only. Backtests execute on adjusted prices, which is exact for
returns and R but not for historical rupee price levels. Documented, not mixed.

## 4. Why the equity calls lost money

**[verified]** Sources of equity "calls" before 24 December 2026:

| Source | Record | Cause found |
|---|---|---|
| Swing dip-buy v1 (Nifty 50) | 40 closed paper trades, 57.5 % in profit, **−0.47 % a trade**, profit factor 0.75, 12 stop-outs; January 2026 alone 16 trades summing to −37 % | Bought every sharp dip while Nifty sold off (filter was only Nifty above its 200-day average); a 3 ATR stop cut dips that later recovered; no cap on simultaneous correlated buys |
| Momentum "calls" (NIFTY 100) | about +0.05 R a call in its own backtest; setups (breakout, retest, pullback, reversal) lost after costs in 2024–2026 | Edge too small for costs; presented like calls |
| Intraday engine | **No calls** — 0 of 100 stocks validated | — |

Fixes already shipped: dip-buy v2 (Nifty above 200- **and** 50-day averages, 5 ATR stop, max 10 open / 3 new a day;
last 12 months 19 trades, +0.67 % a trade, profit factor 1.75, 0 stops; chosen on 2016–2021, judged on 2022–2026);
momentum relabelled study-only.

**[verified] Why intraday found nothing** (Phases 3–4): a ₹1 lakh intraday round trip costs about 0.25 R even with
stops four round-trip costs wide, while the best families earn +0.02 to +0.06 R before costs. Out-of-sample over
15,343 walk-forward trades the chosen settings made −0.18 R, close to random entries (−0.26 R). Settings chosen on
12 months fell from +0.32 R to −0.18 R the next 3 months — selection noise.

**[hypothesis]** Not yet tested, candidates for the builder:
- Regime gating (trade a family only in its declared regime) could lift the intraday families, but must be
  pre-registered: Phase 4 already tested regimes as a pass/fail check, not as a filter.
- Risk-based sizing (0.25–0.5 % risk) with fewer, wider-stop trades lowers cost per R; Phase 4 suggested
  hold-to-close 30-minute signals.
- Swing strategies 09–15 on NIFTY 100 with daily data (5–15 years) are the most promising untested area.

## 5. Gaps against the master prompt

| Prompt part | Gap |
|---|---|
| B. Data | No raw (unadjusted) series; no 1-min execution check; no NIFTY 100 breadth; Upstox daily adjustment unverified |
| C. Intraday scanner | Exists; "sector alignment" and "setup readiness" weights differ from the prompt (configurable) |
| D. Swing scanner | **Missing** (no NIFTY 100 swing ranking, no breakout/pullback/event/avoid watchlists) |
| E. Stock intelligence | Intraday only; no swing-horizon profile; no comparative feature-family attribution |
| F. Strategies | Intraday 01–08: covered by the 17 families except the sector-confirmation and VWAP + RVOL variants. **Swing 09–15: missing** (only RSI-2 dip-buy) |
| G. Regime engine | Index-level filters only; no named regimes, no breadth / VIX percentile, no per-strategy eligibility |
| H. Discovery | Intraday: done (stock, sector, universe levels). Swing: **missing**. Feature-family attribution: missing |
| I. Backtest | Swing costs are a flat 0.25 %, **not itemised delivery charges**; no exit-model comparison for swing; no slippage sensitivity report |
| J. Validation | Intraday: done. Swing: one strategy only; no 60/20/20 + rolling walk-forward for swing |
| K/L. Levels | Intraday levels exist; **swing levels missing** |
| M. Signals | Intraday signal engine exists (idle). Swing signals are one rule; no evidence score; no common signal schema |
| N. Risk | **No risk-based quantity**, no daily loss limit or pause-after-3-losses for equity |
| O/P. Tracking, failure review | Intraday: done. Swing: tracked but no failure review |
| Q. Dashboards | 9 dashboards requested; intraday research steps exist, the rest missing |
| R. Database | JSON / gzip CSV by design (agreed 23 Dec 2026). The 28 entities map to JSON files (section 7) |

Duplicates to avoid: a second indicator library (use `intraday/indicators.py`), a second cost model (extend
`intraday/costs.py` with a delivery model), a second universe list (use `intraday/universe.py`).

## 6. Look-ahead and bias risks

| Risk | Status |
|---|---|
| Future candles | Intraday engine has a no-look-ahead test for every strategy [verified]; the builder's swing engine must have the same |
| Same-candle signal and fill | Intraday fills at the next bar open [verified]; swing dip-buy fills at the signal-day close (assumes a 15:15–15:25 order) — keep documented |
| Stop and target in one bar | Counted as stop everywhere [verified] |
| Survivorship | Today's constituents used everywhere — **unfixable with current data**, flagged on every report |
| Data snooping | Intraday registry logs every combination tried; swing v2 was chosen from 432 variants on 2016–2021 only |
| News leakage | No historical news used; catalyst tests limited to timestamped NSE filings and results dates |

## 7. Proposed architecture (builder)

New package `public-web/builder/`, reusing `intraday/` modules; outputs as JSON in `workspace/builder/` and published
like the existing research data. Mapping of the prompt's entities: candles → `workspace/bars` (existing);
stock_universe / sector_membership → `intraday/universe.py`; market_regimes → `builder/regime.json`;
strategy_definitions / versions / parameters → `builder/strategies.py` + registry JSON-lines;
backtest_runs / trades / metrics / walk_forward_results → `workspace/builder/runs/*.json`;
stock_strategy_profiles → `workspace/builder/profiles.json`; daily_trading_levels → `levels_YYYY-MM-DD.json`;
research_signals / signal_updates / paper_trades / trade_outcomes / trade_failure_reviews → paper journal sections
(append-only); strategy_improvement_hypotheses → `hypotheses.jsonl`; daily_intelligence_reports → `report_YYYY-MM-DD.json`.

| Module | Role | Reuses |
|---|---|---|
| `builder/daily.py` | Daily + weekly candles for NIFTY 100 and sector indices, quality checks, adjustment check | Upstox daily, `intraday/universe.py` |
| `builder/costs_delivery.py` → `intraday/costs.py` | Itemised delivery charges (STT both sides, stamp, exchange, SEBI, GST, DP charge) from a versioned config | existing charges |
| `builder/regime.py` | Named regimes from Nifty trend, ADX, ATR / VIX percentile, NIFTY 100 breadth | `intraday/indicators.py` |
| `builder/swing_scan.py` | Swing eligibility + score + watchlists | momentum ranking features |
| `builder/swing_strategies.py` | Strategies 09–15 + the dip-buy as a baseline, common interface | `swing_signals.candidates` |
| `builder/swing_backtest.py` | Daily engine: next-open entry, gap-aware stops, delivery costs, exit models | — |
| `builder/discovery.py` | 60/20/20 + rolling walk-forward; universe, sector, stock levels; feature-family comparison; promotion gates | `intraday/discovery.py` statistics |
| `builder/levels.py` | Swing levels (weekly/monthly, 20/50/52-week, EMAs, consolidation, invalidation) | `intraday/levels.py` |
| `builder/risk.py` | Risk-based quantity, daily loss, pause after 3 losses, sector/correlation caps | `intraday/costs.py` |
| `builder/signals.py`, `review.py` | Common signal schema with evidence score; failure review for swing | `intraday/signals.py`, `monitor.py` |

## 8. Roadmap

Each phase ends with tests, a results note in `docs/`, and a review before the next one. Strategy states follow the
prompt (research → backtesting → candidate → paper → validated research / suspended / rejected). No live orders.

| Phase | Work | Deliverable |
|---|---|---|
| 1 | Daily data layer (NIFTY 100 + sectors, 2010→today), adjustment check vs Yahoo, quality report; itemised delivery costs | `docs/market-data-validation.md` |
| 2 | Regime engine (named regimes, history from 2010) | part of `docs/swing-scanner.md` |
| 3 | Swing scanner + watchlists | `docs/swing-scanner.md` |
| 4 | Swing strategies 09–15 + baselines; daily backtester; no-look-ahead tests | `docs/strategy-library.md` |
| 5 | Swing walk-forward discovery (universe → sector → stock), feature-family comparison, cost / slippage sensitivity | `docs/backtesting-results.md`, `docs/stock-strategy-discovery.md` |
| 6 | Swing levels + risk engine + signal schema with evidence score | `docs/daily-level-engine.md`, `docs/signal-engine.md` |
| 7 | Paper trading and failure review for builder signals | `docs/paper-trading.md`, `docs/trade-failure-intelligence.md` |
| 8 | Intraday re-test of pre-registered hypotheses (regime gating, risk-based wide-stop variants, sector confirmation) on the existing engine | addendum to `docs/backtesting-results.md` |
| 9 | Builder dashboards (overview, scanners, stock page with chart, strategy lab, levels, active calls, failures, daily report) | `docs/equity-intelligence-dashboard.md` |

Order rationale: swing first, because intraday already ran the full pipeline and nothing validated, while the
daily-bar dip-buy did validate.

## 9. Dependencies and blockers

- **Historical news:** no archive → Strategy 15 can only use NSE filings and results dates; if their history is too
  thin it is marked "insufficiently validated".
- **Survivorship bias:** no point-in-time membership.
- **Spread / depth history:** none; bar-based estimates only.
- **Kite MCP:** broken; not needed (Upstox public data covers the research).
- **Compute:** swing research is light (daily bars); intraday re-tests take about an hour per run locally.
- **Render free tier:** research runs locally; the site reads published JSON, as today.
