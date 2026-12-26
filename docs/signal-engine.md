# Signal engine and position sizing (swing)

Part of the New Equity Strategy Builder, Phase 6. It covers Part M (signal generation) and Part N (capital and
position sizing) of the master prompt, for long-only swing trades in cash delivery.

**Today every NIFTY 100 stock is NO TRADE.** No swing strategy passed out-of-sample validation
(`docs/stock-strategy-discovery.md`). The engine is built and tested so that a strategy that later passes, on new
data, produces cards without new code.

- Code: `public-web/builder/signals.py`; tests: `public-web/tests/test_builder_signals.py` (25 tests, together
  with the level tests).
- Run after each close: `py -m builder.signals`. It runs the swing scan first if the scan is older than the
  latest session. It writes `workspace/builder/signals/signals_<date>.json` and `signals_latest.json`, published
  under `builder/signals/`.
- API:
  - `GET /api/builder/signals`: the cards.
  - `GET /api/builder/levels/{symbol}`: one stock's levels and card.
  - `GET /api/builder/size?entry=&stop=&capital=&risk_pct=&symbol=`: a position size.
- UI: Equity → New Equity Strategy Builder → Swing levels, signal cards and position sizing.

No orders are placed. BUY cards are for paper trading only (Phase 7).

## The card

One card per stock per session. Its fields:

- **Identity:** id (`SW-<date>-<symbol>-<strategy>`), stock, style, direction.
- **Status and reasons.**
- **Strategy:** strategy, strategy version, strategy state from the walk-forward validation.
- **Plan:** entry type, entry, stop, target 1 (2R), target 2 (3R), exit rule.
- **Context:** timeframe and regime.
- **Expiry:** the next session.
- **Scores:** scanner suitability score, momentum (the relative-strength part), liquidity (20-day median traded
  value).
- **Strength and volume:** relative strength vs NIFTY and sector, relative volume (20 vs 60 days).
- **Out-of-sample results:** per idea for this stock.
- **News:** last results, NSE announcements in the last 5 sessions.
- **Evidence score.**
- **Data freshness.**

There is no Target 3. Nothing in the validation justified one.

### Statuses

| Status | When |
|---|---|
| BUY | The stock's strategy is at least a candidate, it fired on the latest close, and no rejection rule applies (paper only) |
| WAIT FOR CONFIRMATION | It fired, but a risk or regulatory NSE filing came in the last 5 sessions: read it first |
| WATCH | The strategy is a candidate, but there is no signal today |
| NO TRADE | Any rejection rule below applies |
| EXPIRED / INVALIDATED | A BUY card whose next open was at or below the stop, or more than 1 ATR above the signal close, is recorded as "missed" in the paper journal (Phase 7). The stored card is not edited. |

### Rejection rules (NO TRADE)

1. **Stale data:** the stock's last bar is not the latest session.
2. **Unsuitable stock:** it fails the scanner's eligibility (history, price, liquidity, unreliable data).
3. **Unvalidated strategy:** no strategy for this stock reached at least "candidate". This is why every card is
   NO TRADE today.
4. **Avoid list or corporate action:** the stock is on the scanner's avoid list, or had a corporate action in the
   last 10 sessions.
5. **Undefined stop:** the stop is missing or not below the entry.
6. **Insufficient reward:** under 2R of room to the nearest daily resistance.
7. **Regime conflict:** the strategy lost money on test in today's regime, with 30 or more trades.
8. **Excessive risk:** a stop wider than 3 ATR (5.5 ATR for the dip baseline) never becomes a signal, the same as
   in the backtests.
9. **Duplicate or correlated exposure:** at most 3 new positions and 1 per sector, highest evidence score first.

Rules from Part M that cannot be checked are named here rather than assumed:

- **Spread:** there is no bid / ask history. Slippage is assumed by liquidity tier, and results are also tested at
  2× and 3× that slippage.
- **Entry already missed:** checked at the next open in paper tracking. A long is skipped when the open is more
  than 1 ATR above the signal close, or at or below the stop.

### Evidence score

The score is a 0–100 research confidence score built from the weighted parts below. **It is not a probability of
success**: nothing has been calibrated.

| Part | Weight | Scoring |
|---|---|---|
| Data completeness | 15 % | Fresh bar and eligible 100, fresh but excluded 50, stale 0 |
| Validation quality | 25 % | Validated 100, candidate 60, otherwise 0 |
| Sample size | 10 % | Test trades ÷ 3, capped at 100 |
| Regime match | 10 % | Test result in today's regime: positive 100, negative 0, under 30 trades 50 |
| Setup confirmation | 15 % | The strategy fired today 100, otherwise 0 |
| Execution quality | 10 % | 20-day median value ≥ ₹200 crore 100, ≥ ₹50 crore 70, else 40 |
| Reward / risk | 10 % | Room to resistance ≥ 3R 100, ≥ 2R 70, else 30 |
| News evidence | 5 % | No risk filing 100, a risk or regulatory filing 0, no filings stored 50 |

Parts that do not apply are left out, and the weights are re-normalised.

## Position sizing (Part N)

Defaults are research settings, and each can be changed per request.

- **Capital:** the UI uses the capital saved in Trade history → Position sizing, else ₹1,00,000.
- **Risk:** 0.5 % per trade.

```
Risk amount   = capital × risk %
Risk per share = entry − stop
Quantity      = floor((risk amount − estimated costs) / risk per share)
```

- **Estimated costs:** Zerodha delivery charges plus slippage at the entry and at a stop exit (1.5× slippage on
  stops). They are calculated at the largest quantity the other limits allow.
- **Caps on the quantity:**
  - Cash: delivery is paid in full, with no leverage.
  - The notional limit (100 % of capital by default).
  - 1 % of the stock's 20-day median traded value.
- **Output:** quantity, notional, risk budget, price risk, estimated costs, estimated loss at the stop, the limit
  that set the size, and warnings.
- **Estimated versus actual:** the estimated risk is shown separately from the actual risk. The actual risk is
  only known after the fills, and a gap through the stop loses more.

Example: RELIANCE with a reference entry of 1,228.80 and a stop of 1,204.70, ₹1 lakh capital and 0.5 % risk.

| Item | Value |
|---|---|
| Quantity | 17 shares |
| Notional | ₹20,890 |
| Price risk | ₹410 |
| Estimated costs | ₹77 |
| Estimated loss at the stop | ₹487, within the ₹500 budget |

At this size, the fixed DP charge (₹15.34 per sell) is a noticeable part of the cost.

Portfolio limits from Part N:

- At most 3 positions and 1 per sector. These are applied to the day's cards.
- Daily loss limit of 1 % and a pause after 3 losses in a row. These are enforced in paper trading (Phase 7),
  where open positions are known.
- No averaging down, no martingale, no duplicate positions.

## Limits

- **Long only:** cash-equity shorts cannot be carried overnight.
- **News:** the news check reads stored NSE filings and results dates only. A filing's tags are not proof of its
  effect.
- **Strategies:** a strategy must reach "candidate" in `builder.swing_walkforward` before any card can say BUY.
  Strategy 15 (gap + volume) stays rejected. It failed one pre-registered gate, and on the user's decision it is
  not tracked further.
