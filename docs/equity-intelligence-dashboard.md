# Equity intelligence dashboards (Phase 9)

Part of the New Equity Strategy Builder. This phase does not rebuild the page. It adds nine views that read
the research files from Phases 2–8, and a daily report that restates those files.

**No active calls.** No swing strategy reached candidate, and no intraday re-test book passed. The dashboards
say NO TRADE and leave the call list empty.

- Code: `public-web/builder/report.py`.
- Tests: `public-web/tests/test_builder_report.py` (4 tests).
- Run: `py -m builder.report`. `py -m builder.after_close` now ends with this step.
- Output: `workspace/builder/report/report_latest.json`, `intraday_scan.json`, `candles.json`.
- Publish path: `builder/report/` on the research-data branch. Daily bar files stay local; the candle file
  holds the last 260 stored sessions so the live site can draw a chart.
- API: `GET /api/builder/report`, `GET /api/builder/candles/{symbol}`.
- UI: Equity → New Equity Strategy Builder → Dashboards.

Prices on the dashboards are the last stored session. They are not a live quote.

## What the 24 Dec 2026 report says

The report was built from the research files already on disk. It does not add a forecast.

| Item | Value |
| --- | --- |
| Session | 2026-12-24 |
| Regime | weak bull, normal volatility |
| NIFTY close | 25,280.4 |
| India VIX | 12.66 |
| Breadth above the 50-day average | 50% |
| Strongest sector, 20-day vs NIFTY | NIFTYHEALTH +9.31% |
| Weakest sector | NIFTYREALTY −3.54% |
| Swing scan | 98 eligible, 2 excluded |
| Signal cards | 100 NO TRADE, 0 BUY |
| Paper journal | 0 closed, 0 open, 0 missed |
| Intraday re-test | 97 stocks, 25 books, 0 candidates |

The most common swing rejection reason is "no swing strategy passed out-of-sample validation" (99 cards).
25 cards are also on the scanner's avoid list. A card can carry more than one reason.

Shortlists at that close: strong bullish 11, breakout 0, pullback 24, event-driven 19, avoid 25.

The intraday scan stored with the report is data through 2026-12-23. Its first row is TMCV, score 82.2,
bias SHORT. That rank is a suitability score, not a trade.

## The nine views

1. **Overview.** Regime, VIX, breadth, strong and weak sectors, provider, and the date of each research file.
   There is no forward event calendar. The page says so.
2. **Intraday scanner.** Rank, last close, last-session change, ATR, relative volume, liquidity, 20-day
   relative strength, sector side, and suitability score. Filters: sector, bias, minimum score, maximum ATR.
   Strategy is "none validated". Status is NO TRADE.
3. **Swing scanner.** Sector, 20- and 60-day relative strength, trend, 20-day traded value, distance to the
   20-day high, ATR, support, resistance, and the card status. Holding is multi-day, long only. Cash shorts
   are not shown.
4. **Stock.** Daily candles with EMA 20, 50 and 200, plus support, resistance, CPR pivot, previous-day high
   and low. VWAP and the opening range are intraday and stay on the Intraday research tab. Market correlation
   was not stored. Historical signals on this page are the latest card only.
5. **Strategy lab.** Published test results, slippage at 2× and 3×, rejection reasons, and the 25 intraday
   books. Equity curve, drawdown curve and monthly returns were not published, because the trade lists stay
   local. The page says they are unavailable.
6. **Daily levels.** Previous close, previous-day high and low, CPR, support, resistance, breakout zone,
   reference stop and targets. VWAP and opening range are marked unavailable until the session. The reference
   stop is not a call.
7. **Active calls.** Empty. There is no live price and no open paper trade.
8. **Failures.** The paper journal has no completed calls, so win rate and expectancy stay blank. The review
   of the rejected ideas' test trades is shown separately and labelled as backtest trades, not calls.
   Validated improvements: none. Suspended strategies: none.
9. **Daily report.** Regime, stocks scanned, shortlists, signals, rejection reasons, paper counts,
   investigation notes and data warnings.

## Limits

- Today's NIFTY 100 list is used for the past.
- The failure-reason counts add the primary category of both rejected swing ideas. They describe those
  backtests. The earlier review found that the regime pattern did not separate losers from winners at entry,
  so it stays descriptive.
- A missing research file is listed as missing. The report does not fill the gap.
