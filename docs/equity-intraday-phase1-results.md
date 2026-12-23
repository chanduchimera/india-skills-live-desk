# Equity intraday engine: Phase 0 and Phase 1 results

Status on 2026-12-23. Plan and validation rules: `equity-intraday-audit-and-plan.md`.

## Phase 0: clean-up

- Removed the byte-identical copy `india-entry/india-exit/`.
- The phone desk orchestrator and `scripts/plan_watchlist_exits.py` now find the skills inside the repo instead of `C:\Users\...\.cursor\skills`.
- Two date-dependent tests made hermetic: `test_entry` froze the clock at its simulated session, and `test_scanner` no longer reads the real `trader-in/universe.txt`. All 365 skill tests pass from the repo root and from `tests/`.
- 2027 NSE holidays: NSE's holiday API still lists only 2026 (checked 2026-12-23). Nothing is hard-coded. The skills fetch the list live, so 2027 is picked up when NSE publishes it.
- New shared core in `public-web/intraday/`:
  - `bars.py`: one `Bar` type, session grouping and 15/30-minute resampling anchored at 09:15.
  - `costs.py`: Zerodha MIS charges, matching `timemachine.charges`, plus slippage per side of 2 / 3 / 5 bps by median 5-minute turnover (≥ ₹2 cr / ≥ ₹50 lakh / less). Slippage is ×1.5 in the first 15 minutes and ×1.5 again on stop exits.
  - `indicators.py`: one definition each of EMA, Wilder RSI/ATR/ADX, MACD, Bollinger, Supertrend, session VWAP, pivots/CPR, the 15-minute opening range (three 5-minute bars) and same-slot relative volume.
  - Tests check the charges against a hand calculation, RSI against a hand calculation, and that no indicator changes its past values when later bars are added (no look-ahead).

## Phase 1: data

Source: the Upstox v3 historical candle API (public, no login, split/bonus adjusted). `py -m intraday.store sync` fetches 5-minute bars into `public-web/workspace/bars/5m/SYMBOL/YYYY-MM.csv.gz` (gitignored, 135 MB). A full first sync takes about 7 minutes; after that only the current month is re-fetched. Once the session has closed, the sync also adds the day's bars from Upstox's intraday endpoint.

| Item | Result |
|---|---|
| Symbols | 100 NIFTY 100 stocks + 23 indices (Nifty 50/100, Bank, VIX, 19 sector indices) |
| History | 2022-01-03 to 2026-12-23: 1,226 normal sessions |
| Quality (`py -m intraday.store quality` → `quality.json`) | 123 of 123 usable. 0 missing sessions after each stock's listing date |
| Later listings | JIOFIN 2023-08, HYUNDAI 2024-10, ENRIN 2025-06, TATACAP 2025-10, TMCV 2025-11, VAML 2026-06 |

Findings that the backtests (Phase 3) must respect:

1. **Closing auction from August 2026.** The 15:15 and 15:20 bars of F&O stocks are flat with no volume (16,360 such bars), because continuous trading stops at 15:15. `store.load` drops them. Backtests square off by 15:10 on every day, so old and new sessions follow the same rule.
2. **Special sessions skipped:** 2024-03-02 and 2024-05-18 (Saturday DR drills), and 2025-10-21 and 2026-11-08 (Muhurat trading).
3. **Vendor glitch on 2024-06-25 at 09:15:** 11 stocks have the open outside the bar's high-low range. The raw files are kept as received; `load` widens the high/low to fit.
4. **Gaps over 10% are real events:** the Adani sell-off (Jan to Feb 2023), the election-result days (2024-06-03 and 2024-06-04), the Adani indictment (2024-11-21), the tariff crash (2025-04-07) and demerger re-listings (TMPV 2025-10-14). Phase 2's catalyst tagging should label these days rather than drop them.
5. **ISIN changes:** BOSCHLTD's ISIN in the cached NSE list is stale. The universe keeps the listed ISIN while Upstox still has it, and otherwise uses Upstox's current key for the symbol.
6. **Survivorship bias:** the universe is today's NIFTY 100 applied back to 2022. Stocks that left the index are missing, which slightly flatters any universe-wide baseline.

## Phase 1: daily suitability scanner

`intraday/suitability.py` reads only completed sessions before the scan date, so any past date's ranking can be reproduced with `py -m intraday.suitability YYYY-MM-DD`.

- **Excluded:** fewer than 60 sessions; no bars last session; price under ₹50; median 5-minute turnover under ₹25 lakh; median day range under 8× the round-trip cost; daily ATR outside 0.8 to 7%; a 10%+ move or gap last session.
- **Score (0 to 100):** weighted percentile ranks among eligible stocks:

| Factor | Weight |
|---|---|
| Day range ÷ cost | 25% |
| Directional efficiency | 20% |
| Liquidity | 15% |
| Strength vs Nifty over 20 and 5 sessions (either direction) | 15% |
| Relative volume | 10% |
| Readiness (inside day, NR7, near the 20-day high or low) | 10% |
| Smoothness | 5% |

- **Bias:** LONG when the daily trend is up and the stock beats Nifty over 20 sessions, SHORT for the mirror case, BOTH otherwise.
- **Not checked yet:** news and results dates. They arrive with `catalysts.py` in Phase 2.

Scan for the 2026-12-24 session, with bars through 2026-12-23: 96 eligible, 4 excluded.

| Excluded | Reason |
|---|---|
| BOSCHLTD | +15.8% on 2026-12-23 (opened flat, rallied on 4× volume): event-driven |
| IDEA | price under ₹50 |
| ONGC | day range 7.9× cost |
| TATACAP | median ₹19.9 lakh per 5-minute bar |

Top 15: TMCV, BSE, VAML, ADANIGREEN, BANKBARODA, SUNPHARMA, CIPLA, DIVISLAB, ETERNAL, SHRIRAMFIN, HCLTECH, ADANIENSOL, BHARTIARTL, TCS, INFY.

The score has not been checked against outcomes yet. Phase 3 will test whether high-ranked stocks actually give better intraday results than low-ranked ones, and the weights will change if they don't.

## Website

There is a new "Equity intraday (research)" tab, backed by `GET /api/intraday/scan` (`?force=true` rebuilds). The server builds the scan once per session date in a background thread: it syncs the last 7 months of bars, then scans (about 30 s when warm, 1 to 2 minutes on a fresh server). Before 15:30 IST the scan is for today; after 15:30 it is for the next weekday. The tab shows the shortlist, all eligible stocks, and the excluded stocks with their reasons. No calls are generated here.

## Tests

- `public-web/tests`: 26 tests (costs, indicators, no look-ahead, resampling, store, quality, universe keys, scanner exclusions, ranking and reproducibility). Run with `py -m unittest discover -s tests` from `public-web`.
- `india-day-trader-skill/tests`: 365 tests, all passing.

## Next: Phase 2

Per-stock profiles in `profile.py`: volatility, gap behaviour, beta and correlation to Nifty and its sector index, time-of-day behaviour, MFE/MAE distributions and driver classification. Every field is computed from the stored bars and shown with its sample size. `catalysts.py` adds results dates and corporate events, so event days can be tagged and split out.
