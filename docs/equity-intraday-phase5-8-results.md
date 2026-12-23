# Equity intraday, Phases 5–8: levels, calls, monitoring, learning

Built on 23 December 2026. Code in `public-web/intraday/` (`levels.py`, `signals.py`, `monitor.py`,
`learning.py`, `journal.py`), tests in `tests/test_intraday_live.py`, dashboard "Steps 4–6" and the levels panel on
each stock page.

## Current state

Phase 4 left every NIFTY 100 stock as NO TRADE, so **no strategy is active and no calls are generated**. The
machinery below runs every 5 minutes in market hours and records that nothing is active. It produces calls the
day a strategy passes validation, without any code change.

## Phase 5: levels (`levels.py`)

- Before the open: previous-day high / low / close, classic pivots R1–R3 / S1–S3, CPR (from the previous
  session).
- During the session, from closed 5-minute bars only: 15- and 30-minute opening ranges (set when the window
  completes), session VWAP, day high / low.
- Change log with bar time and reason: ranges set, new day highs / lows, closes across each pre-open level, the
  opening ranges and VWAP.
- Check against hand calculation: RELIANCE on 23 December 2026 (previous session 22 December) gave PDH 1237.5,
  PDL 1219.2, PDC 1234.0, pivot 1230.23, R1 1241.27, S1 1222.97, 15-minute range 1235.8 / 1226.4, day range
  1235.8 / 1223.4. All match a manual calculation from the stored bars. Unit tests cover the pivots and the log.
- Endpoint `/api/intraday/levels/{symbol}`. Outside market hours it shows the last stored session.

## Phase 6: calls (`signals.py`, `journal.py`)

- Source: only strategies ACTIVE in the learning state (validated, not retired or demoted).
- The live check runs the backtest's rule on the latest closed bar: the same strategy function, session context
  and stop bounds. A test confirms that, for signals found in the backtest, the live check fires on the same bar
  with the same structural stop. A bar closed more than 10 minutes ago is not called.
- Entry: the open of the next 5-minute bar, as in the backtest. The card shows the signal close, the stop and
  target, the quantity for ₹1 lakh, the rupees at risk, and the validation figures it came from.
- Caps: 5 calls a day, 2 per sector, 1 open call per stock (2 a day at most), none whose stock's 60-session
  daily returns correlate above 0.7 with an open call. Rejected candidates are logged with the reason.
- Paper only. The GitHub Action `paper-trader` runs `python -m intraday.journal` every 5 minutes and keeps
  `intraday.json` on the `paper-data` branch. The server reads it, because Render has no persistent disk.
- Endpoint `/api/intraday/calls`.

## Phase 7: monitoring (`monitor.py`)

- Fill at the entry bar's open. The risk is re-measured from the fill with the backtest's bounds. Missed if the
  open is already through the stop or the gap leaves the stop too wide, as the backtest would skip it too.
- Management uses `backtest.walk`, which the backtest itself now uses, so a paper trade and a backtest trade on
  the same bars are identical. A test checks the exit, the time, the net rupees and the net R.
- Every closed call records the fill versus the signal close (slippage, in basis points), MFE / MAE in R, exit
  reason, and the net result after Zerodha costs.
- Failure classes for losing calls: gap through stop, costs, gave back (+1 R first), no follow-through (never
  +0.3 R), stopped mid-move, time exit without a move. Tags: market against (NIFTY 50 moved over 0.3 % the
  other way), event day, late entry (14:00 or later), slippage (over 10 bps).
- Endpoint `/api/intraday/failures`.

## Phase 8: learning (`learning.py`)

- Promote only from Phase 4 validation (own or a group strategy that applies to the stock).
- A different validated setting replaces an active one only if its walk-forward 90 % lower bound is higher.
- Retire when a stock stops validating.
- Demote after at least 20 closed paper trades if the day-clustered bootstrap 90 % interval of the paper
  expectancy lies wholly below zero. A demoted setting is never promoted again automatically. The paper runner
  applies the same rule and stops calling a demoted setting at once.
- Rollback by hand (`py -m intraday.learning rollback SYM`) to the previous version, unless that version was
  demoted.
- Every change is a new version with a timestamped event. The state is published to `research-data/learning/`.
  Endpoint `/api/intraday/learning`.

## Operating cycle

```
py -m intraday.store sync               # bars
py -m intraday.discovery                # walk-forward validation (about an hour)
py -m intraday.discovery pooled
py -m intraday.learning sync            # promote / replace / retire from the new validation
py -m intraday.profile publish --push   # profiles, strategies, learning state to research-data
```

The paper runner and the decay rule then run on GitHub every 5 minutes. Nothing here places an order.
