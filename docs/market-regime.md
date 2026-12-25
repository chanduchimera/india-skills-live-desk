# New Equity Strategy Builder, Phase 2: market regime engine

Built 25 December 2026. Code: `public-web/builder/regime.py` (version `regime-v1 2026-12-25`), tests in
`tests/test_builder_regime.py` (9, including a no-look-ahead test). Endpoint `/api/builder/regime`; shown in
Equity → New Equity Strategy Builder → Market regime.

## What it does

Every session gets labels computed from data up to that session's close only (NIFTY 50, India VIX and the daily
bars of the NIFTY 100 from Phase 1). A decision at the close or the next open may use them. The labels describe
the market; they predict nothing. In the next phases each strategy declares the regimes it is allowed in, and a day
whose regime fits no validated strategy is NO TRADE.

## Rules (fixed before any strategy test)

| Label | Rule |
|---|---|
| Sideways | ADX(14) below 20 and the 50-day average moved less than 1 % in 20 sessions |
| Bull / bear side | Bull if at least 2 of: close > SMA 50, close > SMA 200, SMA 50 rising over 20 sessions |
| Strong bullish | Bull side, close > SMA 50 > SMA 200, ADX ≥ 25, at least 60 % of NIFTY 100 stocks above their SMA 50 |
| Strong bearish | Bear side, close < SMA 50 < SMA 200, ADX ≥ 25, at most 40 % of stocks above their SMA 50 |
| Weak bullish / bearish | The rest of each side |
| Volatility low / normal / high | Mean of the 1-year percentiles of ATR(14) % and India VIX: ≤ 25 / between / ≥ 75 |
| Gap-driven (flag) | In at least 5 of the last 10 sessions NIFTY opened ≥ 0.5 × ATR(14) from the previous close |
| Choppy (flag) | 20-session efficiency ratio (net move ÷ path) below 0.2, volatility not low |

Also stored per session: EMA 20, SMA 50 / 200, ADX, ATR %, VIX, % of stocks above their 50- and 200-day averages,
advancers / decliners, and sector dispersion (spread of the sector indices' 20-day returns). Sector table per day:
each sector index's trend side and 20-day return relative to NIFTY (for strategies that need a strong sector).

Unavailable, reported rather than filled in:
- Index VWAP: index candles carry no volume.
- Event-driven market: no verified historical calendar of market-wide events (budget, RBI, elections). Stock-level
  events (results dates, NSE filings) come in with the event strategy.

## Results, October 2010 to 24 December 2026 (4,014 labelled sessions)

| Regime | Share of sessions | Typical spell | NIFTY next 20 sessions, mean / median | Up afterwards |
|---|---|---|---|---|
| Strong bullish | 17.2 % | 9 sessions | +0.86 % / +1.10 % | 62.4 % |
| Weak bullish | 43.7 % | 6 | +0.75 % / +0.81 % | 59.1 % |
| Sideways | 11.2 % | 10 | −1.12 % / +0.47 % | 54.8 % |
| Weak bearish | 22.2 % | 6 | +1.59 % / +1.69 % | 63.4 % |
| Strong bearish | 5.7 % | 6 | +2.32 % / +1.32 % | 59.2 % |

Volatility: low 28 %, normal 49 %, high 23 %. Gap-driven 4.4 %, choppy 34.7 % of sessions.

The forward columns are descriptive only. Overlapping 20-session windows make the sessions far from independent,
and the labels were not tuned on them. Two observations to test later, not to act on: NIFTY has tended to rise
after bearish labels (rebounds after sell-offs, 2010–2026), and sideways spells include the run-up to the
March 2020 crash, which pulls their mean below the median.

## Checks

- Known periods: August 2017 strong bullish / low volatility; 23 March 2020 strong bearish, high volatility,
  gap-driven (VIX 72, 1 % of stocks above their 50-day average); February 2020 sideways and choppy; June 2022 weak
  bearish; January 2026 strong bearish (the sell-off that hurt the dip-buy v1).
- No look-ahead: labels built on a history cut at any day are identical to the labels of the full history up to
  that day (unit test on synthetic data).
- 24 December 2026: weak bullish, normal volatility, no flags; ADX 24.8, 50 % of stocks above their 50-day average,
  VIX 12.7.

## Limits

- Breadth uses today's NIFTY 100 members for the whole history (survivorship): past breadth is slightly flattered.
- The first labels start in October 2010 (200-day average and 1-year percentiles need history).
- Thresholds (ADX 20 / 25, breadth 40 / 60, percentile 25 / 75) are conventional values chosen up front, not fitted.
  Strategy tests will report results per regime, so a poor threshold shows up as no difference between regimes.

## Publishing

`py -m builder.regime build` writes `workspace/builder/regime/` (`regime.json.gz` with every session,
`summary.json`, `recent.json` for the dashboard). The research publish step copies `summary.json` and `recent.json`
to the `research-data` branch under `builder/regime/`, where the deployed site reads them.
