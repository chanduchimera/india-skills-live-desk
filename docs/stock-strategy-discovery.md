# Stock strategy discovery: out-of-sample validation (Phase 5)

Part of the New Equity Strategy Builder. The two ideas shortlisted on the train period in Phase 4
(`docs/backtesting-results.md`) were tested on data they were not chosen on, following Part J of the master
prompt.

**Result: no swing strategy reached "candidate". Every NIFTY 100 stock is NO TRADE for swing.**

- **Support reversal (Strategy 14):** rejected. It was flat on test (+0.04R a trade, profit factor 1.05), 93 % of
  the profit came from one stock, and it did no better than random entries.
- **Gap + volume (Strategy 15, technical variant):** rejected on a single gate. 29 % of its test profit came from
  one month (January 2024), against a 25 % limit. On every other measure it passed (see below). The gates were
  fixed before the test, so the rejection stands.

- Code: `public-web/builder/swing_walkforward.py`; tests: `public-web/tests/test_builder_wf.py` (8 tests).
- Run: `py -m builder.swing_walkforward` (about 25 s).
- Output: `workspace/builder/walkforward/summary.json`, published under `builder/walkforward/`. It includes a
  profile for every stock.
- API: `GET /api/builder/walkforward`.
- UI: Equity → New Equity Strategy Builder → Out-of-sample validation.

## Procedure (fixed before the validation and test periods were run)

1. **Validation (1 Jul 2020 → 30 Jun 2023):**
   - Each idea keeps its train-period parameter set.
   - One exit is picked among the exits that passed the Phase 4 screen, by highest net R.
   - The pick must still earn more than zero and more than random entries with the same exit, or it is rejected
     without being tested.
2. **Test (1 Jul 2023 → 24 Dec 2026):** the frozen pick runs once. Trades still open on the last day are left out.
3. **Rolling walk-forward:**
   - Each year's exit is chosen on the 3 years before it, then traded for that year.
   - Years before July 2020 overlap the period the ideas were found in. They are shown but do not count.
4. **Sensitivity (validation + test):**
   - Each threshold is moved down and up, one at a time.
   - Each component is switched off or added (attribution).
   - Strategy 15's news variants run on 2021 → today, as exploratory only (the NSE calendar starts in 2021).
5. **Levels:**
   - Universe (pooled), sector and stock.
   - Fewer than 30 trades is labelled insufficient evidence and never ranked.
6. **Promotion gates on test:**
   - At least 100 trades.
   - Net expectancy above 0.
   - Profit factor (R) above 1.3.
   - Positive at 2× slippage.
   - Recovery factor (total R ÷ maximum drawdown in R) of at least 1.
   - More than half of the counted walk-forward years positive.
   - No stock and no month above 25 % of profit.
   - At least 75 % of nearby settings profitable.
   - Better than random entries with the same exit.

   Paper trading is required before "validated research", so the best state here is **candidate**.

The same engine, costs and fill rules as Phase 4 are used: Zerodha delivery charges, 3–10 bps slippage a side
(1.5× on stops), next-open fills, stop-first on ambiguous days, and corporate-action exclusions.

## The validation period lifted everything

The post-COVID rally made random long entries earn +0.38R (3R target) to +0.43R (trailing stop) a trade in
validation, against +0.09R to +0.10R on test. Both ideas passed validation only narrowly:

- Support reversal: +0.64R against a random +0.43R.
- Gap + volume: +0.47R against a best random of +0.43R.

## Strategy 14: support reversal (RSI-14 below 30 near a swing low, reversal day)

| Period / exit | Trades | Net R | Profit factor (R) | At 3× slippage | Random, same exit |
|---|---|---|---|---|---|
| Validation, 3R target | 174 | +0.248 | 1.39 | +0.197 | +0.384 |
| Validation, 3 ATR trail (picked) | 174 | +0.638 | 2.06 | +0.582 | +0.433 |
| **Test, 3 ATR trail (frozen)** | **298** | **+0.036** | **1.05** | **−0.021** | **+0.100** |

**Rejected.** The test result fails these gates:

- Profit factor 1.05.
- A drawdown of 92R against a total of 10.6R.
- 93 % of the profit came from BSE, and one month earned more than the total.
- No better than random entries.

Walk-forward: 5 of 7 out-of-sample years were positive, but the swings are large (+1.85R in 2023–24, −0.54R in
2024–25 and −0.55R in the latest half-year).

## Strategy 15: gap ≥ 2 % on 2× volume, holding the gap (technical variant)

| Period / exit | Trades | Net R | Profit factor (R) | At 3× slippage | Random, same exit |
|---|---|---|---|---|---|
| Validation, 3R target | 236 | +0.140 | 1.20 | | +0.384 |
| Validation, 3 ATR trail | 226 | +0.315 | 1.48 | | +0.433 |
| Validation, rule exit (picked: close below the 10-day low) | 227 | +0.472 | 1.75 | | +0.433* |
| **Test, rule exit (frozen)** | **312** | **+0.338** | **1.55** | **+0.296** | **+0.109*** |

\* Rule exits are compared with the best random exit.

The test-period details:

- Win rate 35.9 %; average hold 17 sessions.
- 90 % interval +0.04 to +0.63R.
- Total +105R against a maximum drawdown of 31R (recovery factor 3.4).
- Top stock IRFC at 19 % of profit.
- **Top month 28.8 % (January 2024): the only failed gate.** Without that month the other 302 trades average
  +0.25R.
- Walk-forward: 5 of 7 out-of-sample years positive (−0.05R in 2021–22, −0.29R in 2024–25).
- Every nearby setting was profitable: gap 1.5 % / 3 % gives +0.37 / +0.31R; volume 1.5× / 3× gives +0.41 / +0.50R.
- It beat the simple baselines on test: SMA 50 trend +0.18R, 20-day breakout +0.04R, monthly relative strength
  +0.14R, dip-buy v2 +0.06R.
- Context, not a reason to relax the gate: the SMA 50 baseline took 47 % of its test profit from one month, so
  month concentration is common in this 3.5-year test. Across validation and test together (538 trades, partly
  the period the exit was picked on), the top month was 17 % and the 90 % interval was +0.13 to +0.66R.

Attribution on validation + test:

| Variant | Trades | Net R | Reading |
|---|---|---|---|
| Frozen rule (gap + volume) | 538 | +0.397 | |
| Gap only (no volume condition) | 992 | +0.564 | The volume condition did not add value out of sample |
| Volume spike only (no gap) | 3,002 | +0.032 | The gap is the active ingredient |
| + sector beating NIFTY | 338 | +0.351 | No improvement |

News variants (exploratory, 2021 → today):

| Variant | Trades | Net R | Profit factor (R) |
|---|---|---|---|
| Technical only (the frozen rule) | 487 | +0.384 | 1.61 |
| Catalyst only (results or a tagged NSE announcement) | 3,809 | +0.167 | 1.22 |
| Catalyst + gap and volume | 162 | +0.055 | 1.09 |
| Catalyst + gap and volume + sector | 92 | +0.173 | 1.30 |

On this data, knowing there was news did not improve the gap rule. Gaps with a filed catalyst did worse than
gaps overall. The sample is short (2021 onwards) and there are no earnings-surprise figures, so Strategy 15
stays **insufficiently validated** as a news strategy.

By regime on test (hypotheses, not filters):

| Regime | Trades | Net R a trade |
|---|---|---|
| Strong bull | 32 | +0.85 |
| Weak bear | 80 | +0.57 |
| Strong bear | 46 | +0.61 |
| Weak bull | 96 | +0.08 |
| Sideways | 58 | −0.06 |

By sector (validation + test): auto, energy, metal and financials were positive with 40+ trades each;
healthcare, IT and oil & gas were negative with 30–45 trades each. These are descriptions only.

## Levels: market, sector, stock

- **Level 1 (universe, pooled):** the only level with enough trades to judge.
- **Level 2 (sector):** reported above. No sector rule was fitted, because it would be chosen on the same data it
  is judged on.
- **Level 3 (stock):** no stock has 30 or more out-of-sample trades for either idea. Stock-specific selection is
  therefore not supported, and the master prompt says to prefer pooled strategies in that case.

## Stock profiles

`summary.json` holds one profile per stock with these fields:

- Symbol, sector and style (swing, delivery, long only).
- Primary and secondary strategy, and status.
- Out-of-sample trades per idea.
- Data coverage, evidence level and strategy version.

Today **all 99 profiles are NO TRADE**, with the reason "no swing strategy passed out-of-sample validation". No
unverified performance is stored as a result.

## What this means

- **Verified on this data:**
  - Large-cap swing rules that look good on 2011–2020 mostly track the market's drift.
  - Breakouts, pullbacks and support reversals did not beat random entries reliably once tested on later data.
- **Promising but not validated:** buying a gap-up (≥ 2 %) that holds, and exiting on a close below the 10-day
  low. It earned about +0.3 to +0.4R a trade out of sample after costs. It failed one concentration gate, so it
  is not a candidate.
- **Not supported:** adding news, volume or sector conditions to that rule.

Any change to the rule (for example dropping the volume condition, which looked better out of sample) would be a
new version. It could only be judged on data that arrives after today, through forward paper tracking. The
results above cannot be used to re-select it.

**Decision (25 Dec 2026, by the user):** Strategy 15 stays strictly rejected. It is not paper-tracked, and no v2
is pre-registered.

## Limits

- Survivorship bias: today's NIFTY 100 members only. IRFC, for example, listed in 2021.
- No portfolio limits. Trades overlap, and each is one ₹1 lakh order.
- Slippage is an assumption. For a gap-up rule, the real fill at the next open could be worse than 3–10 bps, so
  3× slippage is shown: +0.30R.
- The test period is 3.5 years. One-month concentration is exactly the risk a short period carries.
