# Trade failure intelligence (swing)

Part of the New Equity Strategy Builder, Phase 7. It covers Part P of the master prompt: a structured review of
each losing swing trade, and a check for whether any repeated reason actually separates losers from winners.

**Nothing known at entry separated the losers from the winners of either rejected idea.** The review explains how
the test-period trades lost. It does not rescue a rejected strategy, and it changes no rule.

- Code: `public-web/builder/review.py`.
- Tests: `public-web/tests/test_builder_paper.py`, class `Review`.
- Run: `py -m builder.review` (loads the daily panels, about 20 s). It reviews the frozen Phase 5 picks on the
  test period (1 Jul 2023 to 24 Dec 2026).
- Output: `workspace/builder/review/backtest_review.json`, published under `builder/review/`.
- Paper trades: a closed paper loss is reviewed by the same code (`builder.paper.simulate`). The journal is empty
  today, so the numbers below are backtest trades, not paper trades.
- UI: Equity → New Equity Strategy Builder → How the rejected ideas lost.

## What one review stores

For a trade with `net_r` ≤ 0:

- trade id (paper) or symbol and signal date (backtest);
- primary and secondary category (first match in the order below, then the next);
- supporting evidence (the measured facts);
- confidence: high for a mechanical cause (data, slippage, costs), medium when there are two pieces of evidence
  or two categories, otherwise low;
- an alternative explanation: "normal variance" when the loss is no worse than 1.3R and the cause is not
  mechanical;
- a proposed improvement, marked "hypothesis, not applied";
- the validation required before any rule change.

When no category matches and the loss is within 1.3R, the reason is **Normal statistical loss**. When no category
matches and the loss is worse than that, the reason is **Unknown**. No story is invented.

## Categories and the facts that trigger them

Categories are tried in this order. The review may read up to 10 sessions after the exit, so every category is
hindsight.

| Category | Evidence required |
| --- | --- |
| Data-quality issue | a corporate action or an unreliable bar inside the trade |
| Slippage | the exit opened more than 0.1R below the stop |
| Excessive transaction cost | the trade made money before costs and lost after them |
| News impact | a non-routine NSE filing on a session that closed at least 1.5 ATR down |
| Market-regime mismatch | the regime turned bearish during the trade, or NIFTY fell 1% or more while it was open |
| False breakout | a breakout idea, stopped out, best move under +0.5R, and a close back below the breakout level within 3 sessions |
| Late entry | the entry open was more than 0.5 ATR above the signal close |
| Incorrect stop placement | stopped out with the stop under 1.5 ATR from the fill, and the target reached within 10 sessions after the exit |
| Incorrect exit | the trade was at least +1R, then lost |
| Sector mismatch | the sector lagged NIFTY by 1% or more while the trade was open |
| Stock-selection error | the stock lagged NIFTY by 2% or more while NIFTY was flat or up |
| Weak volume | signal-day volume below its 20-day average |
| Poor entry timing | the signal close was more than 2.5 ATR above EMA 20, or the target was reached within 10 sessions after a stop-out whose stop was not tight |

Master-prompt categories that the daily bars cannot support are not assigned: Indicator lag and Pattern
misclassification. "Was the target unrealistic?" and "Was the strategy unsuitable?" are answered by the Phase 5
validation, not by this review.

Routine filings tagged only `management` or `rating` do not count as news impact. A gap smaller than 0.1R is
treated as ordinary stop slippage, not as a gap through the stop.

## Patterns

A category is a recurring pattern only when all of these hold:

1. It is the primary reason for at least 5 losses and at least 30% of that strategy's losers.
2. It is at least 10 percentage points more common among losers than among winners. Slippage, costs, false
   breakouts, tight stops and gave-back exits are measured only on losses, so they have no winner rate.
3. If the category is measured while the trade is open, an entry-time check for the same idea must also be at
   least 10 points more common among losers. Otherwise the row is kept as **"descriptive only"** and has no
   hypothesis.

A reason that is common in both losers and winners describes the period. It does not explain the losses.
Hypotheses found on the test period cannot be validated on it. They need data after today, then the improvement
loop: backtest against the original version on train data, out-of-sample test, 2× and 3× slippage, then paper.
Nothing here creates a strategy version or changes a production rule. One or two losing trades never do.

Entry-time checks used for that comparison:

- bearish regime at entry;
- NIFTY below its 50-day and 200-day averages at entry;
- sector lagging NIFTY over 20 days at entry;
- stock lagging NIFTY over 60 days at entry;
- signal-day volume below its 20-day average;
- signal close more than 2.5 ATR above EMA 20;
- entry open more than 0.5 ATR above the signal close.

## Results on the test period

Generated 25 Dec 2026 from the frozen Phase 5 picks. Both ideas stay rejected.

### Support reversal (Strategy 14, exit `trail_3ATR`)

298 trades, 217 losers, −222.7R lost. Confidence of the loser reviews: 12 high, 156 medium, 49 low. No loser
was left as Unknown.

| Main reason | Losers | R lost |
| --- | ---: | ---: |
| Market-regime mismatch | 85 | −86.8 |
| Stock-selection error | 26 | −28.8 |
| Incorrect exit | 18 | −13.4 |
| Weak volume | 17 | −19.5 |
| Incorrect stop placement | 17 | −19.2 |
| Sector mismatch | 15 | −15.7 |
| Normal statistical loss | 13 | −13.4 |
| Slippage | 9 | −12.2 |
| News impact | 7 | −7.4 |
| Late entry | 6 | −5.0 |
| Excessive transaction cost | 3 | −0.2 |
| Poor entry timing | 1 | −1.1 |

Market-regime mismatch was the primary reason for 39% of the losers, and as any match it was 20 points more
common among losers (42.4%) than winners (22.2%). That still does not support a rule. A bearish regime **at
entry** was more common among winners (55.6%) than losers (42.4%). NIFTY below its averages at entry was the
same in both groups (about 77%). The pattern is recorded as descriptive only: the regime label during the trade
is partly a restatement of the loss.

Sector mismatch (33.6% of losers vs 22.2% of winners) and stock-selection error (31.3% vs 17.3%) were also more
common among losers while the trade was open. At entry, a lagging sector (67.3% vs 60.5%) and lagging 60-day
relative strength (87.1% vs 82.7%) did not separate them by 10 points. Weak volume was slightly more common
among winners.

### Gap + volume (Strategy 15, technical variant, exit `rule`)

312 trades, 200 losers, −193.3R lost. Confidence: 7 high, 155 medium, 38 low. No loser was left as Unknown.

| Main reason | Losers | R lost |
| --- | ---: | ---: |
| Market-regime mismatch | 54 | −52.8 |
| False breakout | 50 | −54.0 |
| Incorrect exit | 25 | −18.6 |
| Sector mismatch | 18 | −15.7 |
| Stock-selection error | 15 | −12.0 |
| Incorrect stop placement | 10 | −11.4 |
| Poor entry timing | 8 | −8.7 |
| Normal statistical loss | 7 | −7.6 |
| Slippage | 5 | −7.6 |
| News impact | 4 | −4.2 |
| Late entry | 2 | −0.6 |
| Excessive transaction cost | 2 | 0.0 |

False breakout was the main reason for 50 losers (25% of losers) and matched 38% of losers. It is a loss-only
category: a winner, by definition, did not stop out under those conditions. It describes how the losers lost.
It is not evidence that a tighter breakout rule would have helped, and it did not reach the 30% primary-reason
bar for a pattern.

Stock-selection error matched 43.0% of losers and 10.7% of winners while the trades were open. At entry, the
stock was lagging NIFTY over 60 days in 37.5% of losers and 38.4% of winners. The during-trade gap is mostly
the loss itself.

No entry-time check was at least 10 points more common among losers for either idea. Several were more common
among winners, including a bearish regime at entry.

## What this does not do

- It does not change Strategy 14 or Strategy 15. Both remain rejected. Strategy 15 is not paper-tracked, and no
  v2 is pre-registered.
- It does not claim that avoiding the listed situations would have made the ideas profitable. The entry-time
  checks did not support that.
- Paper reviews will use the same rules once a strategy reaches "candidate" and produces closed losses. Until
  then there are no paper losses to review.
