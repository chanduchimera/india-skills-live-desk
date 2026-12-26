# Swing paper trading (journal and limits)

Part of the New Equity Strategy Builder, Phase 7. It covers Part O (signal tracking and paper trading) of the
master prompt for long-only swing trades in cash delivery.

**The journal is empty today, by design.** A card says BUY (or WAIT FOR CONFIRMATION) only when its strategy has
reached "candidate" or "validated" in the out-of-sample validation (`docs/stock-strategy-discovery.md`). Both
swing ideas that reached Phase 5 were rejected, so all 100 cards are NO TRADE and nothing is recorded. The journal
fills itself, without new code, once a strategy passes on new data.

- Code: `public-web/builder/paper.py`; after-close runner: `public-web/builder/after_close.py`.
- Tests: `public-web/tests/test_builder_paper.py` (17 tests: lifecycle, limits and review). The full suite is
  195 tests.
- Run after each close: `py -m builder.after_close`. It syncs daily bars, rebuilds the regime, builds the signal
  cards, then updates the journal. Publishing (`py -m intraday.profile publish --push`) stays a separate step.
- The backtest review is a separate command: `py -m builder.review`. It is not part of the daily runner.
- Files: `workspace/builder/paper/journal.json` (every recorded signal and its events) and `summary.json`,
  published under `builder/paper/`.
- API: `GET /api/builder/paper` (summary, trades and the backtest review).
- UI: Equity → New Equity Strategy Builder → Paper trading and failure review.

No orders are placed. The Render server has no daily bar store, so the journal is updated offline after the
close and published, like the other builder data.

## Recording

- Each BUY and WAIT card is stored once, keyed by its card id (`SW-<date>-<symbol>-<strategy>`), with the card
  exactly as generated, the strategy version, the frozen parameters and the exit rule.
- A stored card is never overwritten. Trade states are recomputed from the stored cards and the daily bars on
  every run. A status change is appended to the event log with a timestamp, so the original signal stays intact.
- WAIT cards are kept for audit. They are not simulated: their status is "not entered".

## Simulation (daily bars, after the close)

A BUY card is managed by `swing_backtest.walk`, the same trade manager as the backtest.

| Status | Meaning |
| --- | --- |
| not entered | WAIT card |
| pending | the next session has not traded yet |
| missed | the open was at or below the stop, or more than 1 ATR above the signal close, or the size was 0 |
| open | filled at the next open; marked to the latest close |
| closed | stop, target, trailing stop, rule exit or time exit |
| skipped | blocked by a portfolio limit (below); its simulated result is dropped |
| error | no bar on the signal date, or no daily data for the stock |

- Entry at the next session's open. Risk is measured from that open to the card's stop.
- An open through the stop fills at the open. A low through the stop fills at the stop. A day that touches both
  the stop and the target counts as the stop, including the entry day. Trailing stops and rule exits use the
  close and act from the next open. Time exits fill at the open.
- Size: `signals.size()` at the actual fill, with the builder defaults (₹1,00,000 paper capital, 0.5% risk,
  cash, notional and liquidity caps). The dashboard sizing calculator is separate and does not change the journal.
- Costs: Zerodha delivery charges plus slippage of 3, 5 or 10 bps a side by liquidity, ×1.5 on a stop exit.
- Closed trades store the original plan, fill, quantity, charges, slippage, gross and net (₹ and R), holding
  days, maximum favourable and adverse excursion, exit reason, regime, news available at entry, and the NIFTY
  and sector moves over the trade.
- Losing trades (`net_r` ≤ 0) get a failure review (`docs/trade-failure-intelligence.md`).
- Missed entries are counted separately from losing trades.

A missed open is the paper equivalent of an expired card. The stored card itself is not edited.

## Portfolio limits

Applied in entry-date order. A blocked trade becomes "skipped" with the reason:

- duplicate: the same stock is already open;
- at most 3 open positions;
- at most 1 open position per sector;
- daily loss: no new entry when the previous session's realised losses reached 1% of capital;
- pause: after 3 consecutive closed trades that did not make money, no new entries for 5 sessions.

Cash-equity positions are long only. No short is carried overnight.

## Summary and strategy health

- Counts by status, plus the failure summary shared with the intraday monitor
  (`intraday/monitor.failure_summary`) over entered and missed trades.
- Per strategy version: closed trades, net R a trade and a 90% bootstrap interval that resamples whole days
  (`intraday/learning.bootstrap_ci`). Below 20 closed trades the verdict is "too few trades". A version is
  flagged only when the interval lies entirely below zero, and the flag changes nothing.
- Recurring loss patterns use the same rules as the backtest review.

## Limits

- Daily bars only. The order of the high and the low within a day is unknown, so the stop is assumed first,
  and intraday liquidity is not modelled.
- Fills are simulated. There is no order book.
- The journal uses the builder's fixed paper risk settings, not the capital set in Trade history.
- A paper result is not a factual performance record until it has enough closed trades and is reported with
  its interval.
