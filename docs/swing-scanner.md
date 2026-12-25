# Swing scanner (Phase 3)

Part of the New Equity Strategy Builder. It ranks the NIFTY 100 for multi-day, long-only (delivery) setups and
sorts stocks into five watchlists. It is a **shortlist to study, not a trade call**: no swing strategy has been
validated yet (that is Phases 4 and 5), so nothing here says "buy".

- Code: `public-web/builder/swing_scan.py`; tests: `public-web/tests/test_builder_scan.py` (12 tests).
- Run: `py -m builder.swing_scan` (latest session) or `py -m builder.swing_scan 2026-01-20` (any past session).
- Output: `workspace/builder/scan/scan_<date>.json` and `scan_latest.json`; published to the `research-data`
  branch under `builder/scan/` by `py -m intraday.profile publish`. Earlier scan files are kept, never rewritten.
- API: `GET /api/builder/scan`. UI: Equity → New Equity Strategy Builder → Swing scanner.

## Inputs

All from data up to the close of the scan date (Phase 1 daily bars, Phase 2 regime, NSE calendar):

| Input | How |
|---|---|
| Relative strength | 20, 60 and 120-day return minus NIFTY 50's |
| Sector momentum | Stock's sector index 20 and 60-day return minus NIFTY 50's |
| Trend | Close vs EMA 50 and 200, EMA 20 vs 50, EMA 50 rising over 10 sessions (4 points); 60-day efficiency ratio |
| Structure | Bollinger width rank over the past year (tightness); distance from the 20, 50 and 250-day highs in ATR |
| Volume | Up-day vs down-day volume over 20 sessions; 20 vs 60-day average volume |
| Support / resistance | Swing highs and lows confirmed by 5 bars on each side (so a pivot is only known 5 sessions later); nearest resistance above, nearest support below |
| Reward / risk | Room to resistance ÷ distance to support (risk at least 0.5 ATR; 3 ATR of room assumed when no swing high is overhead; capped at 5) |
| ATR % | 14-day ATR as % of price |
| Events | Results filings and tagged NSE announcements from `intraday/catalysts.py`; corporate-action days from the Phase 1 data check; gaps / big moves on heavy volume |

## Eligibility

250+ sessions of history, a bar on the scan date, price ≥ ₹50, 20-day median traded value ≥ ₹25 crore, and not
inside a period the Phase 1 check marked unreliable. On 24 Dec 2026: 98 eligible; VAML (134 sessions) and IDEA
(price) excluded.

The liquidity floor is a fixed ₹25 crore, so in older years it is stricter (in March 2016, 16 stocks fail it and 23
were not yet listed).

## Score (0–100)

Percentile ranks among the eligible stocks on that day, weighted as the master prompt asks:

| Part | Weight | From |
|---|---|---|
| Relative strength | 25 % | mean rank of 20 / 60 / 120-day relative strength |
| Sector momentum | 20 % | mean rank of sector 20 / 60-day relative strength |
| Trend quality | 20 % | trend points × 25 and the efficiency rank |
| Price structure | 15 % | tightness rank and closeness to the 50-day high |
| Volume | 10 % | up/down volume rank and 20/60 volume rank |
| Reward / risk | 10 % | reward / risk rank |

A part with no data is left out and the remaining weights are rescaled. The weights are the prompt's defaults and
have **not** been tuned on outcomes; whether a high score predicts anything is tested in Phase 4.

## Watchlists

| List | Rule |
|---|---|
| Strong bullish | score ≥ 70, all 4 trend points, 60 and 120-day relative strength positive |
| Breakout | close above EMA 50, from 1 ATR below to 0.5 ATR above the prior 20 or 50-day high, Bollinger width in the lowest 30 % of the past year |
| Pullback | close above EMA 200, EMA 20 above 50, at least 2 ATR off the 20-day high, within 1 ATR of EMA 20 or 50, RSI(14) 35–55 |
| Event-driven | in the last 5 sessions: results filed; an order, deal, regulatory, capital, buyback, dividend / bonus / split or risk announcement; or a 3 %+ gap or 2 ATR+ day on 2× the 50-day volume |
| Avoid | below EMA 200 with EMA 20 below 50 and 60-day relative strength in the bottom quarter, or a corporate-action price break in the last 10 sessions |

A stock can be on more than one list. Credit-rating and director notices do not count as events because they
are mostly routine filings (in the first run they put SUNPHARMA and SBIN on the event list for a rating notice).

**Avoid is not a short list.** Cash-equity shorts cannot be carried overnight; any short-side idea belongs to a
separate derivatives module, which is out of scope here.

## First results (close of 24 Dec 2026)

Regime: weak bullish, normal volatility.

| List | Count | First names |
|---|---|---|
| Strong bullish | 11 | KOTAKBANK, DIVISLAB, SUNPHARMA, BSE, HDFCBANK, BANKBARODA, ICICIBANK |
| Breakout | 0 | — |
| Pullback | 24 | KOTAKBANK, PNB, DLF, HINDUNILVR, AXISBANK, HDFCAMC, TRENT, SBIN |
| Event-driven | 19 | BOSCHLTD, M&M, LT, IOC, BEL, TECHM, TVSMOTOR, TCS |
| Avoid | 25 | SHRIRAMFIN, DMART, MUTHOOTFIN, BAJAJ-AUTO, COALINDIA, CGPOWER, TATAPOWER |

No breakouts and many pullbacks match the market: the median stock was 2.85 ATR below its 20-day high and only 2
stocks were within 1 ATR of it.

### Sanity check across history (last session of March and September)

| Date | Regime | Eligible | Strong | Breakout | Pullback | Event* | Avoid |
|---|---|---|---|---|---|---|---|
| 2016-03-31 | weak bear | 55 | 3 | 9 | 0 | 0 | 12 |
| 2018-09-28 | weak bull | 69 | 12 | 1 | 8 | 0 | 17 |
| 2020-03-31 | strong bear | 65 | 0 | 0 | 0 | 11 | 17 |
| 2021-03-31 | weak bull | 78 | 12 | 12 | 30 | 0 | 4 |
| 2022-09-30 | weak bull | 85 | 10 | 4 | 32 | 1 | 21 |
| 2024-09-30 | strong bull | 94 | 7 | 7 | 17 | 3 | 2 |
| 2025-03-28 | weak bear | 94 | 8 | 1 | 1 | 5 | 23 |
| 2026-09-30 | strong bear | 96 | 3 | 0 | 9 | 1 | 24 |

\* run without the NSE calendar (price / volume events only), so event counts are lower than a live scan.

The lists move the way they should: none strong or pulling back in the March 2020 crash, many breakouts and
pullbacks in 2021, avoid lists of 20+ in the 2025–2026 sell-offs. This only checks the rules behave sensibly; it is
not evidence that any list makes money.

## Tested in Phase 4: the score has no demonstrated selection value

`py -m builder.scan_eval` ran the scanner on every 5th session from 2011 to June 2020 and measured each stock's
next 20 sessions against the average eligible stock. The top score quintile beat the bottom by only 0.17 %, and
every interval included zero. The avoid list did not underperform (+0.18 %). See `docs/backtesting-results.md`.
The weights were not re-tuned on this result, since that would be fitting the train data. Use the scanner as a
filter for what to look at, not as an edge.

## No look-ahead

- `features(bars, i)` uses `bars[:i+1]` only; a test checks the full history and a cut history give identical
  features.
- Swing pivots need 5 later bars, so a test checks a spike on the last bar is not yet a resistance level.
- An announcement filed after 15:30 counts for the next session (an after-close filing on the scan date is not
  used). The mapping is `intraday.catalysts.reaction_session`, the same one the intraday engine uses.
- Percentile ranks compare stocks on the same day only.

## Limits

- **Next results dates are not in the data.** The NSE calendar holds past filings only, so "earnings proximity" is
  shown as days since the last results; the scanner does not guess the next date.
- **Survivorship bias:** today's NIFTY 100 list is used for every past date.
- **Announcement history** starts in 2022, and the stored results dates start in 2021 for 91 of 100 stocks.
  Event lists before 2021 rely on price and volume only.
- **Corporate actions:** 23 event days found by the Phase 1 check; ones neither data source caught could be missed.
- **Support / resistance** comes from simple swing pivots. Levels for trading (with stops and targets) come in
  Phase 6.
- The NSE calendar was last refreshed on 23 Dec 2026 (`py -m intraday.catalysts sync` refreshes after a week).
