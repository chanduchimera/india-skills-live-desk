# Equity intraday, Phase 2: per-stock behaviour profiles

Research tool, education and paper trading only.

## What was built

| Piece | File | What it does |
| --- | --- | --- |
| Event calendar | `public-web/intraday/catalysts.py` | NSE results dates (legacy and integrated filings, plus the "Financial Result Updates" announcement category, which is the only source for insurers before 2025) and tagged announcements 2022 to date: results, dividend / split, buyback, deal, order win, rating, management, regulatory, capital, risk. An event after 15:30 belongs to the next session. Cached per stock in `workspace/catalysts/`, refreshed weekly. |
| Pattern detectors | `public-web/intraday/patterns.py` | 11 patterns, both sides: opening range breakout, previous day high / low break, breakout and retest, false breakout, support / resistance rejection, liquidity sweep, engulfing, inside bar breakout, higher-high / lower-low structure, VWAP reclaim, VWAP rejection. A signal fires at the close of a bar using only that bar and earlier ones (tested); entry is the next bar's open. |
| Statistics | `public-web/intraday/stats.py` | Day-clustered means and intervals, Bonferroni correction, correlation, beta, two-factor R-squared. |
| Profiles | `public-web/intraday/profile.py` | Behaviour, dependency, indicators, patterns, catalysts and the driver class for each stock; `py -m intraday.profile` for all, `py -m intraday.profile publish` to commit them to the data-only `research-data` branch. |
| Web | `/api/intraday/profiles`, `/api/intraday/stock/{symbol}`, the "Step 2" section of the Equity intraday tab | Profile table for all stocks and a page per stock, with next-session levels (previous day high / low, pivots, CPR) and current 5-minute indicator readings. |

Research period: 2022-01-03 to 2026-06-19 (1,100 sessions for a stock listed throughout). The six months from
2026-06-22 are a hold-out and were not used for anything in this phase. Moves are measured in units of the
previous day's daily ATR so stocks can be compared; costs are the Phase 0 Zerodha model, a median of 0.052 ATR per
round trip (range 0.023 to 0.083).

99 of 100 stocks profiled. VAML was skipped: 5 sessions of history.

## Findings

### 1. No pattern has an edge after costs on its own

2,178 tests (99 stocks, 11 patterns, both sides), each entered at the next bar's open and held to 15:10:

- 0 have a significant edge after costs (Bonferroni across the 22 tests of each stock).
- 1,048 lose significantly after costs; the rest are indistinguishable from zero after costs.
- Averaged over stocks, every long pattern nets between −0.035 and −0.049 ATR and every short pattern between −0.054
  and −0.079 ATR. Before costs that is roughly zero for longs (the 2022–2026 up-drift) and slightly negative for
  shorts: the patterns as defined carry almost no information about the rest of the day.

This is the baseline for Phase 3. A pattern can still work with a stop, a target, a filter or a better exit, which is
what the backtester tests next, but nothing here should be traded as a "setup" yet.

### 2. Indicators: weak, short-lived follow-through in some stocks

Twelve readings sampled every 15 minutes from 09:45 to 14:30, signed by the indicator's direction, with each
stock's own average drift removed, tested at 30 minutes and to the close (24 tests per stock, corrected):

- 35 stocks have at least one statistically significant indicator. The common ones are price above / below VWAP
  (19 stocks follow over the next 30 minutes), EMA 9 vs 20 (17), RSI above 60 / below 40 (13).
- Almost all of these are tiny: 17 stocks have an indicator whose edge is at least half the round-trip cost, and only
  BSE has more than four. No single indicator pays its costs alone in any stock.
- Fades (mean reversion against the indicator) are rare: at most 2 stocks for any reading.

### 3. Driver classes

| Class | Stocks | Rule that decides it |
| --- | --- | --- |
| Sector-driven | 42 | correlation with the sector index beyond NIFTY 50 ≥ 0.40 |
| Mixed-driven (no single driver measured) | 44 | none of the rules passes |
| Indicator-driven | 6: ADANIENT, BSE, ETERNAL, HAL, MAZDOCK, PFC | ≥ 2 indicators significant and at least half the cost |
| Mixed-driven | 6: ADANIENSOL and RELIANCE (sector + indicator); DLF, HDFCBANK, ICICIBANK, LT (market + sector) | several rules pass |
| Market-driven | 1: TMCV | R-squared of daily returns on NIFTY 50 ≥ 0.45 |
| News-driven, Pattern-driven, Technical-driven | 0 | see below |

The rules were written before the full run. One measure was changed after it: the news rule first used the
biggest raw daily moves, which are mostly market-wide days (no stock passed, best 25.5 %). It now uses the
biggest stock-specific moves (return minus beta × NIFTY 50), which is what "news-driven" means. The threshold was
kept at 35 %, and still no stock passes (best MOTHERSON 29 %, median 14.5 % against a 7.5 % base rate of event days).

So filings roughly double the chance of a big stock-specific day, but most such days have no NSE filing at all
(media reports, block deals, brokerage notes and sector news are not in this calendar). Results days themselves
move 1.8× or more than quiet days for 56 stocks (largest: MUTHOOTFIN 4.5×, DIVISLAB 4.2×, NESTLEIND 4.2×, TRENT 3.9×).
The practical use is a filter: avoid or treat separately the results session, rather than a "news strategy".

### 4. Behaviour common to almost every stock

- Character: 92 stocks behave like a random walk at 5-minute to 30-minute scales; 7 fade their moves (BOSCHLTD,
  GODREJCP, HYUNDAI, PIDILITIND, TORNTPHARM, VBL, IDEA); none is persistently trending.
- The first hour sets 70 % of the day's range (median) and the day's high in 53 % of sessions.
- Opening gaps over 0.5 % fill the same day 62 % of the time (median; 41 % to 79 % by stock).
- About a third of sessions are trend days (efficiency ≥ 0.6).
- The opening gap correlates 0.34 (median) with the previous S&P 500 session; NIFTY 50 itself correlates 0.54.
- Most independent of the market: MAXHEALTH, POWERINDIA, ENRIN, TORNTPHARM, DIVISLAB, SOLARINDS (R² under 0.09).
  Most tied to it: HDFCBANK, TMCV, ICICIBANK, DLF, LT, RELIANCE (R² about 0.45 to 0.50).

## What the profile fields contain now

Calculated from history: typical intraday volatility, preferred market regime (the regime with the largest median
open-to-close move), useful and significant single indicators, news sensitivity, average favourable / adverse move
(of the any-time entry baseline, since no pattern has an edge), driver class. Best setup, most effective timeframe,
best indicator combination, historical win rate and expected trade quality say "pending Phase 3 backtest": they need
a strategy with stops and exits, not an event study, and were not filled with assumptions.

## How to reproduce

```
cd public-web
py -m intraday.store sync            # 5-minute bars, 2022 to date
py -m intraday.catalysts sync        # NSE results and announcements (about 10 minutes)
py -m intraday.profile               # all profiles and _summary.json (about 4 minutes, 6 processes)
py -m intraday.profile publish       # commit to the research-data branch; add --push to upload
py -m unittest discover -s tests
```

## Limits

- Survivorship: today's NIFTY 100 list is used for the whole period.
- The event calendar only has NSE filings; news without a filing is invisible to it.
- Pattern and indicator tests hold to the close. Exits, stops and filters belong to Phase 3, and every result there
  will be checked on the untouched hold-out in Phase 4.
