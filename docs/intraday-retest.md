# Intraday re-test of pre-registered ideas (Phase 8)

Part of the New Equity Strategy Builder. The audit (`docs/equity-strategy-audit.md`) left three intraday
hypotheses untested: a regime filter, wider stops on fewer trades, and sector confirmation. This phase tests
them on the existing intraday engine. The rules were fixed in `builder/intraday_retest.py` before the run.

**Result: no book passed. All 100 NIFTY 100 stocks stay NO TRADE for intraday.** The filters reduced some
losses. None produced a positive research-period result whose 90% interval cleared zero.

- Code: `public-web/builder/intraday_retest.py`, reusing `intraday/backtest.py`.
- Tests: `public-web/tests/test_builder_intraday_retest.py` (8 tests).
- Run: `py -m builder.intraday_retest` (about 5 minutes on 6 processes).
- Output: `workspace/builder/intraday_retest/summary.json`, published under `builder/intraday_retest/`.
- API: `GET /api/builder/intraday-retest`.
- UI: Equity → New Equity Strategy Builder → Intraday re-test.

A pass would have been a research candidate only. Nothing here changes the production intraday engine or
generates calls.

## What was frozen

The Phase 3 screen found a small before-cost edge in the momentum families and none in mean reversion. This
re-test does not search those families again. It takes five families and the first parameter set of each, in
the library's own order:

| Family | Kind | Parameter set |
| --- | --- | --- |
| Volume expansion breakout | trend | relative volume 2, lookback 6 bars |
| Supertrend | trend | multiplier 2, no VWAP filter |
| CPR breakout | trend | any CPR width, no volume filter |
| EMA 20/50 continuation | trend | 3-bar break, no ADX filter |
| Mean reversion to VWAP | range | 1.5 ATR from VWAP, RSI 30 |

Every book uses 30-minute signals, both sides, and the hold-to-close exit (flat at 15:10). Costs and fills are
the engine's own.

Five books per family, 25 in all:

| Book | Rule |
| --- | --- |
| baseline | no new filter; stop floor 0.5 × 15-minute ATR, skip above 2 ATR |
| regime | previous session's regime only. Trend families: long after bull, short after bear, nothing after sideways. Mean reversion: only after sideways |
| wide stop | stop floor 1.0 × 15-minute ATR, skip above 3 ATR |
| sector | the stock's sector index has moved with the side from the open to the last 5-minute bar closed by the signal. A missing sector bar does not confirm |
| all three | regime, wide stop and sector together |

The regime label is the builder's Phase 2 label for the previous session. The session's own close is not used.

## Gates

A book is a candidate only if every gate passes. The research period is 3 Jan 2022 to 21 Jun 2026. The hold-out
starts 22 Jun 2026.

- at least 60 research-period trades;
- research expectancy above 0, with the day-clustered bootstrap 90% lower bound above 0;
- research profit factor at least 1.2;
- research expectancy still above 0 at 2× slippage;
- at least 15 hold-out trades, hold-out expectancy above 0, and hold-out profit factor at least 1.1.

Trades are pooled across stocks. Same-day trades count as one bootstrap cluster. 25 books were judged. The
hold-out window was already seen in the Phase 4 study of other configurations; these filtered books were not
fitted on it.

## Result

97 stocks had at least 300 sessions. TATACAP, TMCV and VAML were skipped, the same three as Phase 4.

No book passed. Every research-period expectancy is negative, and every research-period 90% interval except
one lies entirely below zero. The exception is Supertrend with the regime filter: −0.148R, interval −0.312 to
+0.009, 111 trades. The interval includes zero, and the book fails the other gates.

Research period, net R a trade after costs:

| Family | Baseline | Regime | Wide stop | Sector | All three |
| --- | ---: | ---: | ---: | ---: | ---: |
| Volume breakout | −0.118 (7,947) | −0.120 (3,710) | −0.096 (10,892) | −0.105 (5,867) | −0.075 (3,712) |
| Supertrend | −0.652 (259) | −0.148 (111) | −0.100 (6,986) | −0.183 (173) | −0.066 (1,905) |
| CPR breakout | −0.180 (39,095) | −0.198 (15,341) | −0.163 (50,378) | −0.166 (27,099) | −0.169 (13,857) |
| EMA continuation | −0.168 (19,899) | −0.145 (9,197) | −0.134 (42,466) | −0.156 (12,961) | −0.104 (12,912) |
| Mean reversion | −0.306 (7,107) | −0.277 (875) | −0.295 (7,170) | −0.252 (1,174) | −0.222 (162) |

The least negative research book is Supertrend with all three filters, at −0.066R (interval −0.106 to −0.025).
Its hold-out was +0.052R over 180 trades, profit factor 1.13. That hold-out does not pass the book: the
research period lost money, and the 2× slippage check failed (−0.110R). A good half-year after a losing
research period is not evidence.

Before costs, the trend families are slightly positive in most books (Supertrend's baseline and sector books
are the exceptions). Mean reversion is negative before costs except the all-three book, at +0.005R. The earlier
finding stands: the before-cost edge is smaller than the cost of the trade.

Wider stops admitted trades the 2 ATR cap had skipped. Supertrend's baseline has only 259 research trades;
the wide-stop book has 6,986. The extra trades did not make the family profitable.

## Limits

- Today's NIFTY 100 list is used for the past (survivorship bias).
- One parameter set per family. A different set might differ, but choosing it after this run would be a new
  search, and Phase 4 already showed that in-sample winners decay.
- Sector confirmation uses the sector index's 5-minute bars. It is not order-flow confirmation.
- Session levels (opening range, VWAP) stay on the existing Intraday research tab. This phase did not add a
  second levels engine.
