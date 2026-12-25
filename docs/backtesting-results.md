# Swing backtesting results (Phase 4, train period only)

Part of the New Equity Strategy Builder. Strategies 09–15 of the master prompt and five baselines were run on
the NIFTY 100 with daily data, after Zerodha delivery charges and slippage. **Only the train period (Jan 2011 →
June 2020) was looked at.** The validation (July 2020 → June 2023) and test (July 2023 → today) periods are
untouched until Phase 5, so nothing here is out-of-sample evidence.

**Headline: no swing strategy shows a reliable edge yet.** 5 of 162 configurations pass a train-period screen
and go to walk-forward testing. Each beats random entries by only 0.02–0.08R a trade, and every 90 %
interval (adjusted for testing 176 configurations) includes zero. The scanner score did not pick stocks that
beat the average either.

- Code:
  - `public-web/builder/swing_backtest.py`: Panel, fills, costs, summaries.
  - `public-web/builder/swing_strategies.py`: the rules, parameter sets, baselines and screen.
  - `public-web/builder/scan_eval.py`: the scanner-score test.
- Tests: `public-web/tests/test_builder_swing_bt.py` (18 tests).
- Run:
  - `py -m builder.swing_backtest run` (about 70 s).
  - `py -m builder.scan_eval` (about 10 min).
- Output:
  - `workspace/builder/backtest/summary.json` and `scan_eval.json`, both published under `builder/backtest/`.
  - `trades_train.json.gz` with every trade (30 MB), kept local.
- API: `GET /api/builder/backtest`.
- UI: Equity → New Equity Strategy Builder → Swing strategy backtest.

## Engine

The engine reuses the existing pieces instead of building new ones:

- `intraday.costs` for delivery charges and slippage.
- `intraday.backtest.metrics` for the core summary.
- `intraday.stats` for clustered intervals.
- `intraday.indicators` for the indicators.
- `intraday.catalysts` for event sessions.
- The Phase 1 daily bars, events and unreliable periods.
- The Phase 2 regime labels.

The intraday engine itself is built on 5-minute sessions with same-day square-off, so the daily walk is new.

**Fills:**

- **Entry:** the signal is taken at the close of day i, and the entry is the open of day i+1 plus slippage. A trade is
  skipped if that open is at or below the stop ("gap below stop"), or more than 1 ATR above the signal close ("gapped away").
- **Stop:** the strategy's structural level, widened to at least 1 ATR. If it is wider than 3 ATR (5.5 ATR for the
  dip-buy baseline, which uses a 5 ATR stop), the trade is skipped.
- **Stop fills:** an open through the stop fills at the open; a low through the stop fills at the stop.
- **Target fills:** at the target, or at the open if the price gapped above it. A day that touches both stop and target counts as the
  stop, including the entry day.
- **Other exits:** trailing stops (3 ATR below the highest close) and rule exits are decided on the close and act from the
  next open. Time exits fill at the open.

**Costs:**

- Zerodha delivery rates from zerodha.com/charges on 25 Dec 2026: STT 0.1 % on both sides, DP ₹15.34 per sell,
  stamp 0.015 %, exchange, SEBI and GST.
- Slippage of 3, 5 or 10 bps a side by 20-day median traded value, 1.5× on stop exits.
- Every result is also computed at 2× and 3× slippage.
- Each trade is one ₹1 lakh order.

**Corporate actions:**

- No signals for 60 sessions after a price break (the 23 Phase 1 events) or inside an unreliable data period.
- Trades whose life spans such a day are dropped and counted, never kept silently.

**Other rules:**

- One position per stock per configuration.
- No portfolio cap yet; that comes in Phases 6–7.

**Metrics:**

- Trades, win rate, average win and loss in R, net expectancy in R, and gross expectancy.
- Profit factor in rupees and in R.
- Expectancy at 2× and 3× slippage, cost-to-gross ratio, maximum drawdown and losing streak.
- Results by year and by regime, the top stock's share of profit, and the share of positive months.
- A 90 % interval clustered by entry month and Bonferroni-adjusted for all configurations.
- A daily Sharpe ratio is not reported, because positions overlap across stocks and it would mislead.

## Strategies and parameter sets

The parameter sets were fixed before any result was seen (3–4 per strategy). Each set runs with six exits:

- 2R target (20-day cap).
- 3R target (40-day cap).
- 3 ATR trailing stop (60-day cap).
- 10 or 20-day time exit.
- The strategy's own rule exit (40-day cap).

| # | Rule | Variants |
|---|---|---|
| 09 | Top 20 % (or 10 %) by 60-day strength vs NIFTY, sector beating NIFTY, close > EMA 50 > EMA 200, fresh 20-day breakout | volume on / off; absolute momentum (own 60-day return ≥ 10 %); rank-entry trigger without breakout |
| 10 | Close > EMA 200, EMA 20 > 50, low touched EMA 20 in the last 3 days, green day closing above EMA 20 | close above prior high or just green; volume contraction; sector |
| 11 | Fresh 10 / 20 / 50-day closing breakout on 1.5× volume, close in the top quarter of the day | room to the 52-week high |
| 12 | 20-day breakout 2–10 days ago, retest within 0.5 / 1 ATR that holds, continuation day | volume contraction on the retest |
| 13 | 60-day gain ≥ 10 / 20 %, 10-day box ≤ 2.5–3.5 ATR, breakout on volume, positive relative strength | sector, range expansion |
| 14 | Oversold (RSI-2 < 10 or RSI-14 < 30), stretched 1.5 ATR below EMA 20, strong reversal day | near a confirmed swing low; above EMA 200; NIFTY filter |
| 15 | Gap ≥ 2 % on 2× volume holding the gap (technical) | catalyst only; catalyst + technical; + sector |

Notes on Strategies 09 and 15:

- **Strategy 09:** a cross-sectional rank of "60-day return minus NIFTY" orders stocks exactly as a rank of raw
  returns does, because every stock subtracts the same NIFTY return. The "absolute" variant is therefore a
  time-series test (the stock's own return), not a second rank. The first run had that variant as a duplicate
  rank; it was fixed before the results were read.
- **Strategy 15: insufficiently validated.**
  - The NSE results calendar stored for 91 of 100 stocks starts in 2021, and tagged announcements start in 2022.
    (The catalysts module's docstring says results go back to 2007, but the stored files do not.)
  - There is no earnings-surprise data.
  - The catalyst variants therefore have no train-period trades. Only the technical variant (gap + volume) is
    tested, and it is not a news strategy.
  - No AI-generated history is substituted.

Baselines:

- Close crossing above SMA 50 (while above SMA 200).
- 20-day breakout with a 10-day-low exit.
- Monthly top 10 % by 120-day return.
- The existing dip-buy v2 rules.
- Random entries (2 % of days, 2 ATR stop, two seeds).
- NIFTY buy and hold.

## Results (train: 2011-01-03 → 2020-06-30)

NIFTY 50 rose 67 % (5.6 % a year, price only), with a worst fall of 38 %.

### Baselines

| Baseline | Trades | Win % | Net R / trade | Profit factor (R) |
|---|---|---|---|---|
| SMA 50 cross, exit below SMA 50 | 3,732 | 22.9 | +0.094 | 1.35 |
| 20-day breakout, 10-day-low exit | 1,615 | 34.9 | +0.042 | 1.09 |
| Monthly top 10 % by 120-day return | 447 | 47.0 | −0.023 | 0.94 |
| Dip-buy v2 rules | 1,325 | 65.3 | +0.034 | 1.34 |
| Random entries, 3R target (mean of 2 seeds) | ~2,575 | ~40 | +0.111 | ~1.18 |
| Random entries, 3 ATR trail | ~2,550 | ~35 | +0.072 | ~1.13 |
| Random entries, 10-day time exit | ~3,160 | ~47 | −0.019 | ~0.95 |

**Random long entries make money in this sample.** Today's NIFTY 100 members are the stocks that did well,
which is survivorship bias, and long trades with wide exits ride that drift. So "beats random entries with the
same exit" is the real test, and most strategies fail it.

### Best configuration of each strategy (by margin over random entries)

| Strategy | Variant, exit | Trades | Net R | Random, same exit | Screen |
|---|---|---|---|---|---|
| 09 RS + sector | top 10 %, rank trigger, 20-day exit | 559 | +0.029 | +0.029 | fail: profit factor, 2× slippage, 5 of 10 years, 66 % of profit from TVSMOTOR |
| 10 EMA pullback | prior-high confirm, volume, sector; 10-day exit | 2,306 | +0.022 | −0.019 | fail: profit factor, 2× slippage, 4 of 10 years, 52 % of profit from TVSMOTOR |
| 11 Breakout + volume | 10-day breakout, 3 ATR trail | 1,745 | +0.071 | +0.072 | fail: no better than random |
| 12 Breakout + retest | 1 ATR zone, 3 ATR trail | 2,241 | +0.007 | +0.072 | fail: worse than random, 89 % of profit from one stock |
| 13 Continuation | 3.5 ATR box, 10-day exit | 385 | +0.008 | −0.019 | fail: profit factor, 2× slippage, 3 of 10 years, BEL alone exceeds the total profit |
| **14 Support reversal** | RSI-14 < 30 near support, no trend filter; 3 ATR trail | 821 | **+0.146** | +0.072 | **shortlist** |
| **15 Gap + volume** | technical variant; 3 ATR trail | 478 | **+0.154** | +0.072 | **shortlist** |

### Shortlist for Phase 5 (train only, not validated)

| Configuration | Trades | Win % | Net R | At 2× / 3× slippage | Random, same exit | 90 % interval | Positive years |
|---|---|---|---|---|---|---|---|
| 14, set 2, 3R target | 820 | 35.5 | +0.140 | +0.104 / +0.068 | +0.111 | −0.17 to +0.45 | 7 / 10 |
| 14, set 2, 3 ATR trail | 821 | 31.3 | +0.146 | +0.108 / +0.070 | +0.072 | −0.27 to +0.56 | 6 / 10 |
| 15 technical, 3R target | 493 | 37.9 | +0.149 | +0.118 / +0.087 | +0.111 | −0.22 to +0.52 | 7 / 10 |
| 15 technical, 3 ATR trail | 478 | 32.8 | +0.154 | +0.122 / +0.089 | +0.072 | −0.26 to +0.57 | 7 / 10 |
| 15 technical, rule exit | 482 | 35.9 | +0.128 | +0.098 / +0.068 | +0.111* | −0.26 to +0.52 | 6 / 10 |

\* Rule exits have no random twin, so they are compared with the best random result of any exit.

By regime (train, net R a trade):

- **Support reversal (3 ATR trail):**
  - Worked in sideways (+0.22) and bearish markets (+0.24 to +0.25).
  - About zero in weak bull (+0.00) and negative in strong bull (−0.06).
- **Gap + volume (3 ATR trail):**
  - Strongest in sideways (+0.91) and strong bear (+0.46) markets.
  - Slightly negative in both bull regimes (−0.02 to −0.05).

These regime splits are small samples and are hypotheses for Phase 5, not filters.

### Why most ideas failed

These are verified on the train data:

- **Costs and slippage:** delivery costs are about 0.24 % a round trip plus slippage. Breakout-style ideas
  (11, 12, 13) earn too little per trade to clear 2× slippage.
- **Concentration:** several configurations owe more than half their profit to one stock (TVSMOTOR,
  ADANIGREEN, BEL, BAJFINANCE).
- **Exit choice:** short time exits (10 days) lose for almost everything, random entries included. Wide exits
  (3R target, trailing stop) are where the drift shows up.

Two hypotheses, not verified:

- Pullback and breakout rules on large caps may simply track the market's drift, with no edge of their own.
- Survivorship bias likely inflates every positive number here, including the shortlist.

## Does the scanner score pick better stocks?

The Phase 3 scanner was run on every 5th session of the train period (470 dates). For each stock, the test
measured its next-20-session return minus the average eligible stock's return, with no costs or stops.

| Group | Observations | Mean excess | 90 % interval | Beat the average |
|---|---|---|---|---|
| Score quintile 1 (lowest) | 5,110 | −0.08 % | −0.50 to +0.33 | 48.6 % |
| Quintile 2 | 4,929 | −0.08 % | −0.37 to +0.21 | 48.0 % |
| Quintile 3 | 4,906 | +0.07 % | −0.20 to +0.35 | 48.5 % |
| Quintile 4 | 4,929 | +0.00 % | −0.31 to +0.31 | 47.3 % |
| Quintile 5 (highest) | 4,729 | +0.09 % | −0.34 to +0.52 | 49.0 % |
| Strong bullish list | 2,945 | +0.14 % | −0.36 to +0.65 | 49.7 % |
| Breakout list | 1,525 | −0.36 % | −0.89 to +0.17 | 46.6 % |
| Pullback list | 3,028 | +0.15 % | −0.36 to +0.52 | 49.8 % |
| Event-driven list (price / volume only) | 745 | −0.51 % | −1.37 to +0.36 | 46.0 % |
| Avoid list | 4,663 | +0.18 % | −0.28 to +0.64 | 49.0 % |

**The score has no demonstrated selection value.** The top quintile beats the bottom by only 0.17 % over a
month, and every interval includes zero. The avoid list did not underperform either. The scanner stays a
filter for what to look at; the UI and the scan notes now say so. The weights were not re-tuned on this
result, since that would be fitting the train data.

## No look-ahead and bias controls

- **Tests:**
  - A Panel built on truncated bars gives identical series, and every strategy and parameter set gives
    identical signals.
  - Swing lows need 5 later bars before they count.
  - Rolling highs and lows exclude the current day.
  - Cross-sectional ranks use same-day values only.
- **Execution:** fills are never at the signal bar's close; a day touching both stop and target counts as the
  stop; gaps through the stop fill at the open.
- **Data snooping:**
  - Parameter sets and the screen were fixed in advance.
  - Validation and test periods have not been run.
  - Intervals are Bonferroni-adjusted for 176 configurations.
  - The "best per strategy" table is explicitly flagged as flattering.
- **Survivorship bias:** today's constituents are used throughout (flagged).

## Limits

- Survivorship bias, as above. Historical NIFTY 100 membership is not available.
- No portfolio constraints: trades overlap freely, and every trade is a ₹1 lakh order. Drawdowns are per-trade
  sums, not account drawdowns.
- Slippage is an assumption (no historical bid / ask data); 2× and 3× are shown.
- Trades that start in the train period may finish shortly after June 2020; the trade is selected on train data
  only, but its last days of prices are in July 2020.
- Strategy 15's catalyst variants are untested (no pre-2021 calendar). The technical variant is a price pattern,
  not news.
- Weekly-timeframe confirmation is not used yet.

## Next (Phase 5)

Walk-forward on validation and test:

1. Take only the 5 shortlisted configurations (plus the baselines) into the validation period, and pick at most
   one exit per idea there.
2. Freeze the choice, then run the untouched test period once.
3. Roll the windows and check stability under parameter perturbation and slippage.
4. Check per-sector and per-stock results only where samples are large enough; otherwise label them
   insufficient evidence.
5. Apply the master prompt's promotion gates there (out-of-sample profit factor > 1.3, 100+ trades, majority of
   windows profitable, positive at higher slippage).
