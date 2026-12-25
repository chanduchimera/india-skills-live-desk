# Daily level engine (swing)

Part of the New Equity Strategy Builder, Phase 6. It covers:

- Part L of the master prompt (swing levels).
- The previous-session and CPR part of Part K.

Levels are calculated after each close, for planning the next session. They describe the chart. They are not
calls and not forecasts.

- Code: `public-web/builder/swing_levels.py` (`levels(bars, i)` uses bars up to and including `i` only).
- Built for all NIFTY 100 stocks by `py -m builder.signals`.
- Output: `workspace/builder/signals/signals_latest.json` (key `levels`), published under `builder/signals/`.
- API: `GET /api/builder/levels/{symbol}`.
- UI: Equity → New Equity Strategy Builder → Swing levels, signal cards and position sizing. Pick a stock.
- Tests: `public-web/tests/test_builder_signals.py` (class `Levels`).

## What is calculated

| Group | Levels |
|---|---|
| Previous session | Open, high, low, close of the session just closed |
| Pivots | Pivot, CPR (BC and TC sorted), R1–R3, S1–S3, from `intraday.indicators.pivots` (the same function the intraday desk uses). Pivot = (H + L + C) / 3, BC = (H + L) / 2, TC = 2 × pivot − BC |
| Calendar | Previous complete week's high / low, this week so far, previous month's high / low |
| Ranges | 20-day, 50-day and 52-week (250-session) high / low |
| Daily support / resistance | Swing highs and lows (5 bars each side, so a pivot is only known 5 sessions later). Points within 0.5 ATR merge into one zone. Up to 3 zones each side, nearest first |
| Weekly support / resistance | Weekly swing points (2 weeks each side, last 2 years), merged within 1 ATR |
| Consolidation | The 20-session range, when it is no wider than 4 ATR |
| Breakout zone | Prior 20-day high to 0.5 ATR above it (further above is chasing) |
| Pullback zone | The EMA 20–50 band, only when the close is above EMA 200 and EMA 20 is above EMA 50 |
| Averages, volatility | EMA 20 / 50 / 200, ATR(14) in rupees and % |
| Reference stop | 0.25 ATR below the nearest support zone, kept between 1 and 3 ATR below the close. These are the same bounds as every backtest |
| Reference targets | 2R and 3R from the close, flagged when they lie beyond the nearest resistance; room to resistance in R |
| Invalidation | Structure: a close below the reference stop. Trend: a close below EMA 50 |
| Typical move | ±1 ATR a day, ±ATR × √10 over 10 days. This describes size, not direction |
| Gaps | How often a 1 %+ opening gap traded back to the previous close the same day, up and down separately, from the stock's own history. Corporate-action days are left out. **Fewer than 30 gaps: no rate is shown** |
| Events | Days since the last results filing and NSE announcements in the last 5 sessions (from the scanner). **Next results dates are not available** |

The reference entry is the last close. A real long would fill at the next open, and the signal rules skip opens
more than 1 ATR above the close or at or below the stop.

## Example (RELIANCE, close of 24 Dec 2026)

| Item | Value |
|---|---|
| Close | 1,228.80 |
| ATR | 24.10 (1.96 %) |
| CPR | 1,228.97 – 1,229.30 (narrow, 0.03 %) |
| Pivot | 1,229.13 |
| R1 / S1 | 1,235.27 / 1,222.67 |
| Nearest daily support | 1,220.80 |
| Nearest daily resistance | 1,234.30, then 1,249.80–1,253.20 |
| Pullback zone | None: below EMA 200, and EMA 20 below EMA 50 |
| Reference stop | 1,204.70. The support was closer than 1 ATR, so the stop was widened to 1 ATR |
| Room to resistance | 0.2R: no room for a 2R trade |
| Gap history | Gaps of 1 % or more filled the same day 41 % of the time up (271 gaps) and 38 % down (186 gaps) |

## Not covered here

- **Current-session intraday levels:** opening range, live VWAP, intraday high / low and dynamic levels need
  5-minute bars during the session. The existing intraday research tab already calculates them from the same
  indicator functions. They come back with the intraday re-test (roadmap Phase 8).
- **Global market context in the gap analysis:** there is no historical global data in the store, so it is not
  used.
- **Gap-fill probability for the next session:** the stored rate is a historical frequency. It is not
  conditioned on today's setup, and it is not a calibrated probability.
- **Versioning:** each day's file is kept (`signals_<date>.json`), so earlier levels are never overwritten.
  Levels do not change during the session, because they come from completed daily bars.
