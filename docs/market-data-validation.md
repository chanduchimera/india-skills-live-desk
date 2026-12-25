# New Equity Strategy Builder, Phase 1: daily data and delivery costs

Built 25 December 2026. Code: `public-web/builder/daily.py`, delivery costs in `public-web/intraday/costs.py`,
tests in `tests/test_builder_daily.py` (19). Data in `workspace/builder/daily/` (not committed, rebuilt by sync).

## What is stored

| Item | Value |
|---|---|
| Source | Upstox v3 daily candles (public, no login), split / bonus adjusted |
| Symbols | 100 NIFTY 100 stocks + 23 indices (NIFTY 50, NIFTY 100, Bank Nifty, India VIX, 19 sector indices) |
| Period | 4 January 2010 to 24 December 2026, 4,200 normal sessions |
| Stocks with history from 2010 | 76; 6 have under 5 years (ENRIN, HYUNDAI, JIOFIN, TATACAP, TMCV, VAML) |
| Weekly bars | Built from daily (`daily.weekly`) |
| Refresh | `py -m builder.daily sync` (whole history re-fetched, since vendors re-adjust old prices after splits) |

Upstox serves at most about 10 years per daily request, so history is fetched in 5-year pieces. It answers HTTP 429
to bursts; the sync runs 3 workers with a pause and keeps files already fetched that day.

## Checks and results

`py -m builder.daily quality` writes `quality.json` and `events.json`.

**Calendar.** The reference is NIFTY 50 sessions traded by at least half the stocks listed at the time. 13 special
sessions (weekend budget days, DR drills, Muhurat) appear for only a few stocks at the vendor and are not counted
as normal sessions. Against this calendar **all 100 stocks have no missing sessions**. 118 of 123 symbols pass all
checks; the 5 that fail are indices with 8 to 12 missing days (India VIX, Nifty IT, Nifty Healthcare,
Nifty Oil & Gas, Nifty PSU Bank). Nifty Infra and Nifty Services have a vendor gap in December 2018 and are used
from February 2019 only.

**Bar integrity.** 0 bars with high / low not containing open / close; 12 zero-volume stock days in 16 years.
MAZDOCK has 8 monthly rows from 2017 before its 2020 listing; they are trimmed on load.

**Adjustment cross-check against Yahoo** (an independent split-adjusted series). For each stock the ratio of the
two closes is followed day by day. A lasting change (step) means one source missed a corporate action; the source
with the large price move that day is the unadjusted one. A change that reverts within 5 days (spike) is a one-day
bad print.

- 82 of 100 stocks agree with Yahoo within 0.1 % on the median day (median stock: 0.0 %).
- 125 one-day spikes, 20 of them on 18 March 2025 in one source; they do not affect multi-day returns.
- 15 steps lie in the Yahoo series (Upstox correct).
- Steps in the Upstox series match known corporate actions, e.g. RELIANCE 20 Jul 2023 (Jio Financial demerger),
  ITC 6 Jan 2025 (ITC Hotels), SIEMENS 7 Apr 2025 (Siemens Energy), ABB 20 Dec 2019 (ABB Power).
- Neither source adjusts some demergers: TMPV 14 Oct 2025 and VEDL 30 Apr 2026 appear only as 20 %+ jumps.

**Events (`events.json`).** 23 days in 20 stocks: Upstox steps plus close-to-open moves over 20 %. Backtests will
not enter on or hold across them. This also removes a few real gaps (it cannot tell a crash from a corporate action
without a corporate-action feed), so every backtest will report how many trades it skipped for this reason.

**Unreliable periods, excluded from research.** BAJFINANCE 21 Jan 2010 – 31 May 2012 and VEDL Oct 2015 – Feb 2016,
Mar – May 2020: dozens of small disagreements with Yahoo, source of truth unknown.

**Daily vs the 5-minute store.** Daily high / low match the 5-minute bars within 0.2 % on 99 % of days for the median
stock. For 9 stocks (BANKBARODA, BPCL, CANBK, IOC, TATACONSUM, TATASTEEL, TECHM, UNIONBANK, VEDL) the 5-minute
history before mid-2024 sits 1.5–13 % away from the daily series: the two Upstox products use a different
adjustment basis for older dividends / corporate actions. Each series is internally consistent, so same-day intraday
research is unaffected. Rule: never mix the two series in one calculation without rebasing.

## Delivery costs (swing trades)

Zerodha delivery rates, checked on zerodha.com/charges on 25 December 2026, stored as a versioned dict
(`DELIVERY_RATES`, version `zerodha-delivery-2026-12-25`):

| Charge | Rate | On ₹1 lakh in and out |
|---|---|---|
| Brokerage | 0 | 0 |
| STT | 0.1 % buy and sell | ₹200.00 |
| NSE transaction | 0.00307 % | ₹6.14 |
| SEBI | ₹10 a crore | ₹0.20 |
| Stamp duty | 0.015 % buy | ₹15.00 |
| GST | 18 % of transaction + SEBI | ₹1.14 |
| DP charge | ₹15.34 per sell | ₹15.34 |
| **Total** | | **₹237.82 (0.24 %)** |

Slippage (assumption, no spread history): 3 / 5 / 10 bps a side by 20-day median daily traded value
(≥ ₹200 crore / ≥ ₹50 crore / below), 1.5× on stop exits. Backtests also report 2× and 3× slippage. A typical
round trip is therefore about 0.30–0.44 %. The current Nifty 50 dip-buy deducts a flat 0.25 %, which leaves out
slippage; the builder will re-test it with these costs.

The intraday model keeps the NSE rate 0.00297 % used in the December research (now 0.00307 %, a ₹0.10 difference per
₹1 lakh), so its published results stay reproducible.

Cash equity cannot be held short overnight, so swing trades are long only; short swing ideas would need futures and
are out of scope.

## Limits carried forward

- Survivorship: today's NIFTY 100 list is used for the whole history.
- No corporate-action feed: discontinuities are inferred by comparing two vendors.
- No historical bid / ask: slippage is modelled.
- Dividends: prices are split-adjusted, not total-return; holding periods of days to weeks make this small, and
  ex-dividend drops count as price moves (slightly conservative for long trades).
