# Equity intraday, Phase 4: walk-forward validation per stock

Run on 23 December 2026, code in `intraday/discovery.py`, outputs in `workspace/intraday/wf/` (published to the
`research-data` branch under `strategies/`). Shown in the dashboard under "Step 3" and on each stock's page.

## Result in one line

**No NIFTY 100 stock has a strategy that passes validation. All 100 are NO TRADE.** No sector group or
universe-wide strategy passes either, so the engine generates no intraday calls. This is the outcome the master
prompt asks for when nothing validates: "If no strategy passes validation, mark the stock as NO TRADE."

## Method

- Per stock, all 1,632 settings from Phase 3 (17 families × 4 parameter sets × 5/15/30-minute signals × long or
  short × 4 exits), simulated on 5-minute bars with Zerodha costs, slippage by liquidity and ₹1 lakh orders.
- Walk-forward: choose on 12 months, trade the next 3 months untouched, roll forward 3 months. 14 folds with
  validation windows from January 2023 to 22 June 2026. Per fold the setting with the highest mean net R minus one
  standard error on train is chosen (at least 30 trades, profit factor ≥ 1.1). The out-of-sample record is the
  chain of those choices, so the selection itself is being tested, not one lucky setting.
- Hold-out: 22 June to 23 December 2026, never used for any choice. The setting chosen on the 12 months before it is
  checked once.
- Checks (all must pass): ≥ 60 walk-forward trades; expectancy > 0 with the day-clustered bootstrap 90 % lower bound
  > 0; profit factor ≥ 1.2; positive in ≥ 60 % of folds; positive with Nifty both above and below its 50-day average;
  drawdown no worse than 95 % of random orderings; above random entries in the same engine; ≥ 15 hold-out trades with
  positive expectancy and profit factor ≥ 1.1; and, for a validated stock, a hold-out better than the same setting
  on all other stocks.
- Sector and universe fallback: trades of all stocks in a sector index (or all NIFTY 100) pooled, the same
  walk-forward on the pooled results, judged on the spread of fold results (same-day trades across stocks are
  correlated), then once on the hold-out. A stock would use a validated group strategy only if its own result with it
  is not significantly worse than the group's.

## Numbers

| Measure | Value |
|---|---|
| Stocks tested · with enough history | 100 · 97 (TATACAP, TMCV, VAML under 300 sessions) |
| Out-of-sample walk-forward trades | 15,343 (median 157 per stock) |
| Walk-forward expectancy, median stock · trade-weighted | −0.174 R · −0.183 R |
| Stocks with positive walk-forward expectancy · lower bound above zero | 8 · 0 |
| Random entries in the same engine (median stock) | −0.255 R |
| Fold choices: train mean → next 3 months | +0.320 R → −0.175 R (26.8 % of 1,291 choices positive) |
| Hold-out, final choice per stock: positive stocks · trade-weighted | 20 of 95 · −0.245 R over 2,391 trades |
| Pooled groups validated | 0 of 15 |

Checks failed (count of stocks): expectancy 97, profit factor 97, folds 96, regimes 95, hold-out result 82, beats
random 27, hold-out trades 19, drawdown 4.

Best walk-forward results, none significant: ENRIN +0.137 R (90 % CI −0.30 to +0.63, too few trades), IDEA +0.100 R,
HYUNDAI +0.076 R, BSE +0.047 R, POLYCAB +0.045 R.

The NIFTY 100 pooled group came closest on the hold-out: a CPR breakout setting made +0.22 R over 244 trades. But
its walk-forward fold average was −0.053 R with 17 % of folds positive. A single good half-year after a failing
walk-forward is not evidence, and the setting is not used.

## Reading

- The choices made on 12 months of history fall from +0.32 R to −0.18 R on the next three months. This decay is the
  usual sign that the in-sample winners were selected noise. The Phase 3 in-sample screen (77 stocks with a
  profitable best setting) was this noise.
- Out of sample, the chosen strategies do about as badly as random entries once costs are paid (−0.18 to −0.25 R
  versus −0.26 R). Before costs the momentum families were slightly positive (Phase 3, +0.02 to +0.06 R), far
  smaller than the up to 0.25 R a round trip costs (stops are at least four round-trip costs wide).
- Nothing here is tuned to pass. The rules were fixed before the run and are recorded in `registry.jsonl` with the
  code version.

## What this means for the next phases

Trade generation (Phase 5) has nothing to act on: every stock is NO TRADE, so the engine should show no calls.
Options that could change this, each needing its own validation rather than a loosening of these checks:

1. Lower costs per R: wider stops with fewer trades (e.g. hold-to-close only on 30-minute signals), or larger
   orders where fixed charges weigh less.
2. Different information: results-day and event-day setups (Phase 2 found results-day moves a median 1.9× quiet
   days), or
   pre-open and order-flow data that 5-minute OHLCV does not carry.
3. Multi-day holds (the swing engine already validates a daily-bar strategy) instead of intraday.

## Reproduce

```
py -m intraday.discovery            # all stocks, about an hour with 6 processes
py -m intraday.discovery pooled     # universe baseline, sector / universe pooling, summary
py -m intraday.profile publish      # copies profiles and strategies to the research-data branch
py -m unittest discover -s tests
```
