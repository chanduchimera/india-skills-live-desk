# Equity intraday, Phase 3: backtest engine and strategy library

Research tool, education and paper trading only.

## What was built

| Piece | File | What it does |
| --- | --- | --- |
| Engine | `public-web/intraday/backtest.py` | Signals on 5, 15 or 30-minute bars, execution on 5-minute bars, costs, slippage, trade log, metrics, random-entry baseline, in-sample grid runner (`py -m intraday.backtest grid [SYMBOL ...]`) |
| Strategy library | `public-web/intraday/strategies.py` | The 17 families of the master prompt, 4 parameter sets each, fixed before any test |
| Tests | `public-web/tests/test_intraday_backtest.py` | Hand-computed trades and a no-look-ahead test for every strategy, timeframe and side |

### Execution rules

- A signal uses bars up to the close of signal bar i; the entry is the open of the 5-minute bar starting at that
  moment, plus slippage. Signals close from 09:30; the last entry is 14:30; anything open exits at the open of the
  15:10 bar (the closing auction makes later bars flat since August 2026).
- While in a trade, every 5-minute bar is checked. A gap through the stop fills at the open. A bar touching both
  stop and target counts as the stop. Breakeven and trailing stops move only from the next bar.
- Stop: the strategy's structural level, at least 0.5 × the 15-minute ATR and at least 4 round-trip costs away; a
  structural stop wider than 2 × the 15-minute ATR (or the cost floor, if larger) skips the trade.
- Exits, each tested separately: target 2R; target 3R with breakeven after +1R; trailing stop 1.5 × 15-minute ATR
  after +1R; hold to 15:10.
- At most 2 trades a stock a day, one at a time. Long and short are separate tests.
- Costs: Zerodha charges (brokerage, STT, exchange, SEBI, stamp, GST) and slippage of 2, 3 or 5 bps a side by the
  median 5-minute traded value of the previous 20 sessions, 1.5× in the first 15 minutes and 1.5× on stop exits.
  Order size ₹1 lakh.
- Metrics per configuration: trades, win rate, average win and loss, payoff, expectancy (₹, % and R), profit
  factor, maximum drawdown, worst losing streak, Sharpe on daily P&L, positive years, MFE / MAE, exit reasons.

### Strategy library

| # | Family | Fires when (long; short is the mirror) | Parameters |
| --- | --- | --- | --- |
| 1 | VWAP breakout | close above VWAP after N closes below | N 3 / 6 × volume filter |
| 2 | VWAP reclaim and rejection | after N closes above VWAP, a bar dips to VWAP and closes up above it | N 3 / 6 × EMA 20/50 trend filter |
| 3 | EMA 9/20 pullback | EMA 9 > 20, a bar touches the EMA and closes up above EMA 9 | EMA 9 / 20 × ADX ≥ 20 |
| 4 | EMA 20/50 continuation | EMA 20 > 50, close above EMA 20 and the last N bars' high | N 3 / 6 × ADX ≥ 25 |
| 5 | Opening range breakout | first close above the 15 / 30-minute range | range × stop at mid / far side |
| 6 | Previous day high / low | first close above PDH (day opened below it) | buffer 0 / 0.1 daily ATR × volume |
| 7 | CPR breakout | first close above TC (day opened below it); stop BC | any / narrow CPR × volume |
| 8 | Supertrend | direction flips up; stop at the line | multiplier 2 / 3 × VWAP filter |
| 9 | RSI momentum | RSI crosses 60 / 65 with price above VWAP | level × ADX ≥ 20 |
| 10 | MACD confirmation | MACD crosses its signal, price above EMA 20 | above zero × EMA trend |
| 11 | Bollinger squeeze | width in its lowest 10 / 20 % of 60 bars, close above the upper band | percentile × volume |
| 12 | Volume expansion | relative volume ≥ 2 / 3, strong body, close above the last 6 / 12 bars | both |
| 13 | Breakout and retest | after the first close above the opening range high / PDH, the first touch back that holds | level × window 60 / 120 min |
| 14 | Liquidity sweep | takes out the day's / previous day's low and closes back in the upper part of the bar | reference × close strength |
| 15 | Support / resistance reversal | rejection wick at PDL or previous close / S1 or CPR | levels × wick size |
| 16 | Mean reversion | 1.5 / 2.5 × 15-minute ATR below VWAP, RSI ≤ 30 / 25, up bar | both |
| 17 | News-driven momentum | results or announcement day, gap over 0.3 % one way, first close beyond the opening range that way | range × results only / any event |

Per stock: 17 families × 4 parameter sets × 3 timeframes × 2 sides × 4 exits = 1,632 configurations.

## Engine checks

- Hand-computed trades reproduced exactly: target, stop, stop and target in one bar, gap through the stop,
  15:10 time exit, breakeven, stop widening and skipping, short side, one position at a time, two a day, metrics.
- No look-ahead: for every strategy, parameter set, timeframe and side, the signals on a history cut mid-session
  are identical to those on the full history up to the cut.
- Random entries (same engine) average +0.006 to +0.016 R before costs over 100 stocks, so the engine does not
  manufacture losses; the conservative fills cost little.

## One design change made during this phase

The first run used the plan's stop bounds only (0.5 to 2 × 15-minute ATR). Structural stops were then 0.17 % to
0.47 % of price on RELIANCE, against a round-trip cost of about 0.12 %: costs were 0.3 to 0.76 R per trade and no
rule could pay them. A cost floor was added (stop at least 4 round-trip costs away, so costs are at most 0.25 R),
chosen from that arithmetic, not by trying values. It is recorded here because it was decided after seeing results.

## In-sample screening (research period only, not a selection)

Every configuration was run on each stock from 2022-01-03 to 2026-06-19 (hold-out untouched). This shows the
landscape; it does not select anything, because the best of 1,632 configurations looks good by chance.

| | Before costs (median R per trade) | After costs |
| --- | --- | --- |
| Random entries | +0.006 to +0.016 | about −0.25 |
| Momentum / breakout families | +0.02 to +0.06 (volume expansion +0.056, Supertrend +0.034, CPR +0.031, EMA trend +0.031) | −0.18 to −0.21 |
| Pullback / retest families | +0.009 to +0.023 | −0.23 |
| Reversal families | sweep +0.006, S/R −0.003, mean reversion −0.056 | −0.24 to −0.31 |

- Breakouts and trend-following carry a small edge over random entries before costs, in line with the Phase 2
  finding that intraday moves continue slightly; reversals carry none, and mean reversion is worse than random.
- Timeframe and side barely matter in the median (5 / 15 / 30 minutes: +0.022 / +0.018 / +0.019 R; long +0.020,
  short +0.020). Holding to 15:10 is the best exit in the median (+0.025 R), targets the worst (+0.017 R).
- 2.4 % of the 92,362 configurations with at least 100 trades are profitable after costs. 202 of them in 31
  stocks also have a profit factor of at least 1.2 and at least 4 positive years of 5.
- 77 of 99 stocks have some configuration that is profitable in sample (best: VBL liquidity sweep long, 30
  minutes, +0.67 R, 226 trades). Most of these are expected to be luck from testing 1,632 configurations; Phase 4's
  walk-forward and the untouched hold-out decide which, if any, are real.

The economics are the main finding: a ₹1 lakh intraday order costs about a quarter of the risk per trade even
with a wide stop, and the average signal earns a few hundredths of R before costs. A validated strategy needs an
edge several times larger than the typical one here.

## How to reproduce

```
cd public-web
py -m unittest discover -s tests
py -m intraday.backtest grid RELIANCE          # one stock, about 1 minute
py -m intraday.backtest grid                   # all stocks, about 75 minutes on 6 processes
```

Outputs: `workspace/intraday/grid/SYMBOL.json` (every configuration's metrics and the random baseline).

## Next: Phase 4

Walk-forward per stock (train 12 months, validate the next 3, rolled every 3 months), parameters and exits chosen
on train only, the plan's validation rules (trades, bootstrap confidence with the multiple-testing count, profit
factor, fold consistency, both market regimes, beating the random-entry and universe baselines), then a single
check on the hold-out. Stocks with nothing that passes are NO TRADE.
