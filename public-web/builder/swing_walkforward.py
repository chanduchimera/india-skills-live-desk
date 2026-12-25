"""Phase 5: out-of-sample validation of the swing ideas shortlisted on the train period (builder.swing_backtest),
following Part J of the plan. Everything below was fixed before the validation or test periods were run:

1. Validation (Jul 2020 - Jun 2023): for each idea pick ONE exit among its shortlisted exits (highest net R).
   The pick must still earn more than zero and more than random entries with the same exit, else rejected.
2. Test (Jul 2023 - today): the frozen pick, run once.
3. Rolling walk-forward: each year's exit is chosen on the 3 years before it, then traded for that year. Windows
   ending before Jul 2020 overlap the period the ideas were found in and do not count towards the gate.
4. Sensitivity (validation + test): one threshold at a time moved down / up; ablations of each component.
5. Levels: universe (pooled), sector and stock; small samples are labelled insufficient, never ranked.
6. Promotion gates on the test period. The best possible state is "candidate": paper trading comes next.

    py -m builder.swing_walkforward
"""

from __future__ import annotations

import collections
import datetime as _dt
import json
import sys
import time
from pathlib import Path

from . import swing_backtest as B
from . import swing_strategies as S

OUT = B.HERE.parent / "workspace" / "builder" / "walkforward"
VERSION = "swing-wf-v1 2026-12-25"

IDEAS = {
    "14_support_reversal": {
        "param_set": 2, "exits": ["target_3R", "trail_3ATR"],
        "perturb": {"osc_max": (25, 35), "stretch": (1.0, 2.0), "support_tol": (0.75, 1.5)},
        "ablations": {"without the support condition": {"support": False},
                      "with a trend filter (close above EMA 200)": {"trend": True},
                      "with the NIFTY filter (above SMA 50 and 200)": {"market": True},
                      "RSI-2 below 10 instead of RSI-14 below 30": {"osc": "rsi2"}}},
    "15_catalyst": {
        "param_set": 0, "exits": ["target_3R", "trail_3ATR", "rule"],
        "perturb": {"gap_min": (1.5, 3.0), "vol_mult": (1.5, 3.0)},
        "ablations": {"gap only (no volume condition)": {"vol_mult": 0.0},
                      "volume spike only (no gap needed)": {"gap_min": -100.0},
                      "with sector beating NIFTY over 20 days": {"sector": True}},
        "exploratory": {"catalyst only (results / tagged NSE announcement)": {"variant": "catalyst"},
                        "catalyst + gap and volume": {"variant": "catalyst_technical"},
                        "catalyst + gap and volume + sector": {"variant": "catalyst_technical_sector"}},
        "exploratory_from": _dt.date(2021, 1, 1)},
}
DEFAULTS = {"osc_max": 30, "stretch": 1.5, "support_tol": 1.0, "gap_min": 2.0, "vol_mult": 2.0}  # as in the rules
BASELINES = ("base_sma_trend", "base_breakout20", "base_rs_monthly", "base_dip_buy")
WF_YEARS_IS = 3
WF_FIRST_OOS = _dt.date(2014, 7, 1)
MIN_SECTOR_TRADES = 30
MIN_STOCK_TRADES = 30

GATES = {"min_trades": 100, "min_expectancy_r": 0.0, "min_profit_factor_r": 1.3, "min_expectancy_r_2x_slip": 0.0,
         "min_recovery_factor": 1.0, "min_wf_positive_share": 0.5, "max_top_stock_share": 25.0,
         "max_top_month_share": 25.0, "min_perturbation_positive_share": 0.75, "beat_random_same_exit": True,
         "paper_trading": "required before 'validated research' (Phase 7)"}


def evaluate(panels, sid: str, params: dict, exit_name: str, start: _dt.date, end: _dt.date) -> list[dict]:
    st = S.STRATEGIES[sid]
    trades = []
    for P in panels:
        sigs = B.signals(P, st["fn"], params, start, end, st.get("max_atr", B.MAX_STOP_ATR))
        trades += B.simulate(P, sigs, exit_name, st.get("exit_rule"), params)
    trades.sort(key=lambda t: (t["exit_date"], t["symbol"]))
    return trades


def drawdown_r(trades: list[dict]) -> dict:
    """Peak-to-trough of cumulative net R in exit-date order, and total / drawdown (recovery factor)."""
    eq = peak = dd = 0.0
    for t in sorted(trades, key=lambda t: t["exit_date"]):
        eq += t["net_r"]
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {"total_r": round(eq, 2), "max_drawdown_r": round(dd, 2),
            "recovery_factor": round(eq / dd, 2) if dd > 0 else None}


def top_month_share(trades: list[dict]) -> float | None:
    by = collections.defaultdict(float)
    for t in trades:
        by[t["exit_date"][:7]] += t["net_r"]
    total = sum(by.values())
    return round(max(by.values()) / total * 100, 1) if by and total > 0 else None


def summary(trades: list[dict], tests: int = 1) -> dict:
    s = B.summarize(trades, tests)
    if s.get("n"):
        s.update(drawdown_r(trades), top_month_share=top_month_share(trades))
    return s


def windows(first_oos: _dt.date, last_day: _dt.date, is_years: int = WF_YEARS_IS) -> list[tuple]:
    """[(is_start, is_end, oos_start, oos_end)] yearly, the in-sample window right before each OOS year."""
    out, s = [], first_oos
    while s <= last_day:
        e = min(_dt.date(s.year + 1, s.month, s.day) - _dt.timedelta(days=1), last_day)
        out.append((_dt.date(s.year - is_years, s.month, s.day), s - _dt.timedelta(days=1), s, e))
        s = _dt.date(s.year + 1, s.month, s.day)
    return out


def pick_exit(results: dict[str, dict]) -> str | None:
    """Highest net expectancy (R) among exits with trades; ties keep the earlier (pre-registered order)."""
    best = None
    for ex, s in results.items():
        if s.get("n") and (best is None or s["expectancy_r"] > results[best]["expectancy_r"]):
            best = ex
    return best


def random_r(panels, exit_name: str, start, end, cache: dict) -> float | None:
    """Mean net R of random entries (2 seeds) with this exit; rule exits use the best random exit."""
    if exit_name not in B.EXITS or exit_name.startswith("rule"):
        vals = [random_r(panels, e, start, end, cache) for e in S.STRATEGIES["base_random"]["exits"]]
        vals = [v for v in vals if v is not None]
        return max(vals) if vals else None
    key = (exit_name, start, end)
    if key not in cache:
        rs = []
        for params in S.STRATEGIES["base_random"]["params"]:
            tr = evaluate(panels, "base_random", params, exit_name, start, end)
            if tr:
                rs.append(sum(t["net_r"] for t in tr) / len(tr))
        cache[key] = sum(rs) / len(rs) if rs else None
    return cache[key]


def apply_gates(test: dict, wf: list[dict], perturb: list[dict], rand: float | None) -> list[str]:
    """Reasons the frozen configuration fails promotion on the test period (empty: passes all but paper)."""
    g, why = GATES, []
    n = test.get("n", 0)
    if n < g["min_trades"]:
        why.append("only %d test trades (< %d)" % (n, g["min_trades"]))
    if not n:
        return why
    if test["expectancy_r"] <= g["min_expectancy_r"]:
        why.append("net expectancy %.3f R <= 0" % test["expectancy_r"])
    if (test.get("profit_factor_r") or 0) <= g["min_profit_factor_r"]:
        why.append("profit factor %.2f <= %.1f" % (test.get("profit_factor_r") or 0, g["min_profit_factor_r"]))
    if test["expectancy_r_2x_slip"] <= g["min_expectancy_r_2x_slip"]:
        why.append("loses at 2x slippage")
    if (test.get("recovery_factor") or 0) < g["min_recovery_factor"]:
        why.append("drawdown %.1f R larger than the total %.1f R" % (test["max_drawdown_r"], test["total_r"]))
    oos = [w for w in wf if w["counts"] and w["oos"].get("n")]
    if oos:
        pos = sum(1 for w in oos if w["oos"]["expectancy_r"] > 0)
        if pos / len(oos) <= g["min_wf_positive_share"]:
            why.append("positive in %d of %d walk-forward years" % (pos, len(oos)))
    if test.get("top_stock_share") is not None and test["top_stock_share"] > g["max_top_stock_share"]:
        why.append(("%s alone earned more than the total" % test["top_stock"]) if test["top_stock_share"] > 100
                   else "%.0f %% of profit from %s" % (test["top_stock_share"], test["top_stock"]))
    if test.get("top_month_share") is not None and test["top_month_share"] > g["max_top_month_share"]:
        why.append("one month earned more than the total" if test["top_month_share"] > 100
                   else "%.0f %% of profit from one month" % test["top_month_share"])
    if perturb:
        ok = sum(1 for p in perturb if p.get("n") and p["expectancy_r"] > 0)
        if ok / len(perturb) < g["min_perturbation_positive_share"]:
            why.append("only %d of %d nearby settings profitable" % (ok, len(perturb)))
    if g["beat_random_same_exit"] and rand is not None and test["expectancy_r"] <= rand:
        why.append("no better than random entries (%.3f R)" % rand)
    return why


def _slim(s: dict) -> dict:
    keep = ("n", "win_rate", "expectancy_r", "gross_r", "profit_factor_r", "expectancy_r_2x_slip",
            "expectancy_r_3x_slip", "ci_low_r", "ci_high_r", "avg_hold", "total_r", "max_drawdown_r",
            "recovery_factor", "top_stock", "top_stock_share", "top_month_share", "positive_years", "years",
            "by_regime", "avg_win_r", "avg_loss_r", "cost_to_gross", "exits")
    return {k: s.get(k) for k in keep if k in s}


def levels(trades: list[dict]) -> dict:
    by_sec, by_sym = collections.defaultdict(list), collections.defaultdict(list)
    for t in trades:
        by_sec[t["sector"]].append(t["net_r"])
        by_sym[t["symbol"]].append(t["net_r"])

    def row(v, min_n):
        e = sum(v) / len(v)
        return {"n": len(v), "expectancy_r": round(e, 3), "win_rate": round(sum(1 for x in v if x > 0) / len(v) * 100, 1),
                "evidence": "enough to report" if len(v) >= min_n else "insufficient (< %d trades)" % min_n}

    return {"sector": {k: row(v, MIN_SECTOR_TRADES) for k, v in sorted(by_sec.items())},
            "stock": {k: row(v, MIN_STOCK_TRADES) for k, v in sorted(by_sym.items())}}


def run(log=print) -> dict:
    t0 = time.time()
    panels = B.load_panels(log=log)
    vs, ve = B.SPLITS["validation"]
    ts, _ = B.SPLITS["test"]
    last = max(P.d[-1] for P in panels)
    te = last
    cache: dict = {}
    ideas_out = {}
    for sid, idea in IDEAS.items():
        base = dict(S.STRATEGIES[sid]["params"][idea["param_set"]])
        log("== %s %s" % (sid, base))
        val = {ex: summary(evaluate(panels, sid, base, ex, vs, ve)) for ex in idea["exits"]}
        pick = pick_exit(val)
        out = {"name": S.STRATEGIES[sid]["name"], "params": base, "exits_considered": idea["exits"],
               "validation": {ex: _slim(s) for ex, s in val.items()}, "picked_exit": pick}
        vrand = random_r(panels, pick, vs, ve, cache) if pick else None
        out["validation_random_r"] = round(vrand, 3) if vrand is not None else None
        v = val.get(pick, {}) if pick else {}
        val_fail = [] if pick else ["no validation trades"]
        if pick and v["expectancy_r"] <= 0:
            val_fail.append("net expectancy %.3f R <= 0 on validation" % v["expectancy_r"])
        if pick and vrand is not None and v["expectancy_r"] <= vrand:
            val_fail.append("no better than random entries on validation (%.3f R)" % vrand)
        out["validation_fail"] = val_fail
        log("validation pick %s: %s, random %s, fail %s" % (pick, v.get("expectancy_r"), vrand, val_fail))

        # rolling walk-forward (exit chosen on the 3 years before each OOS year)
        wf = []
        for a, b, c, d in windows(WF_FIRST_OOS, last):
            ins = {ex: summary(evaluate(panels, sid, base, ex, a, b)) for ex in idea["exits"]}
            ex = pick_exit(ins)
            oos = summary(evaluate(panels, sid, base, ex, c, d)) if ex else {"n": 0}
            wf.append({"in_sample": [a.isoformat(), b.isoformat()], "oos": _slim(oos), "oos_period": [c.isoformat(), d.isoformat()],
                       "exit": ex, "counts": c >= vs})
        out["walk_forward"] = wf

        oos_all = evaluate(panels, sid, base, pick, vs, te) if pick else []
        out["oos_combined"] = _slim(summary(oos_all)) if pick else {"n": 0}
        out["levels"] = levels(oos_all)
        perturb = []
        for k, vals in idea["perturb"].items():
            for x in vals:
                p = dict(base, **{k: x})
                s = summary(evaluate(panels, sid, p, pick, vs, te)) if pick else {"n": 0}
                perturb.append({"param": k, "value": x, "default": base.get(k, DEFAULTS.get(k)),
                                "n": s.get("n", 0), "expectancy_r": s.get("expectancy_r"), "profit_factor_r": s.get("profit_factor_r")})
        out["perturbation"] = perturb
        out["ablations"] = {}
        for label, change in idea["ablations"].items():
            s = summary(evaluate(panels, sid, dict(base, **change), pick, vs, te)) if pick else {"n": 0}
            out["ablations"][label] = {"change": change, "n": s.get("n", 0), "expectancy_r": s.get("expectancy_r"),
                                       "profit_factor_r": s.get("profit_factor_r")}
        if idea.get("exploratory"):
            fr = idea["exploratory_from"]
            out["exploratory_period"] = [fr.isoformat(), te.isoformat()]
            ex_rows = {"technical only (the frozen rule)": dict(base)}
            ex_rows.update({k: dict(base, **v) for k, v in idea["exploratory"].items()})
            out["exploratory"] = {}
            for label, p in ex_rows.items():
                s = summary(evaluate(panels, sid, p, pick, fr, te)) if pick else {"n": 0}
                out["exploratory"][label] = {"n": s.get("n", 0), "expectancy_r": s.get("expectancy_r"),
                                             "profit_factor_r": s.get("profit_factor_r"), "win_rate": s.get("win_rate")}

        if val_fail:
            out["test"] = None
            out["state"] = "rejected"
            out["reasons"] = val_fail
        else:
            test = summary(evaluate(panels, sid, base, pick, ts, te))
            trand = random_r(panels, pick, ts, te, cache)
            out["test"] = _slim(test)
            out["test_random_r"] = round(trand, 3) if trand is not None else None
            why = apply_gates(test, wf, perturb, trand)
            out["state"] = "candidate" if not why else "rejected"
            out["reasons"] = why or ["passes every gate except paper trading (next step)"]
        log("state %s: %s" % (out["state"], out["reasons"]))
        ideas_out[sid] = out

    base_rows = {}
    for sid in BASELINES:
        st = S.STRATEGIES[sid]
        ex = st["exits"][0]
        base_rows[sid] = {"name": st["name"], "exit": ex,
                          "validation": _slim(summary(evaluate(panels, sid, st["params"][0], ex, vs, ve))),
                          "test": _slim(summary(evaluate(panels, sid, st["params"][0], ex, ts, te)))}
    rand_rows = {ex: {"validation": random_r(panels, ex, vs, ve, cache), "test": random_r(panels, ex, ts, te, cache)}
                 for ex in S.STRATEGIES["base_random"]["exits"]}
    profiles = stock_profiles(panels, ideas_out)
    doc = {"version": VERSION, "backtest_version": B.VERSION, "strategies_version": S.VERSION,
           "generated": _dt.datetime.now().isoformat(timespec="seconds"),
           "periods": {"validation": [vs.isoformat(), ve.isoformat()], "test": [ts.isoformat(), te.isoformat()]},
           "ideas": ideas_out, "baselines": base_rows,
           "random": {k: {kk: (round(vv, 3) if vv is not None else None) for kk, vv in v.items()} for k, v in rand_rows.items()},
           "gates": GATES, "profiles": profiles,
           "notes": ["Ideas, parameter sets, exits to choose from, gates and walk-forward windows were fixed before "
                     "the validation and test periods were run.",
                     "Walk-forward years before Jul 2020 overlap the period the ideas were found in; they are shown "
                     "but do not count towards the gate.",
                     "Today's NIFTY 100 members only (survivorship bias).",
                     "Each trade is one Rs 1 lakh order; trades overlap; no portfolio limit yet.",
                     "Test trades still open on the last day are left out."]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps(doc), encoding="utf-8")
    log("done in %.0fs" % (time.time() - t0))
    return doc


def stock_profiles(panels, ideas: dict) -> list[dict]:
    """One swing profile per stock (Part H fields). Pooled (Level 1) strategies only: no stock has enough
    out-of-sample trades to justify a stock-specific choice."""
    cands = [sid for sid, o in ideas.items() if o["state"] == "candidate"]
    out = []
    for P in panels:
        rows = {sid: o["levels"]["stock"].get(P.sym) for sid, o in ideas.items()}
        prim = None
        reason = "no swing strategy passed out-of-sample validation" if not cands else None
        for sid in cands:
            r = rows.get(sid)
            if r and r["n"] >= MIN_STOCK_TRADES and r["expectancy_r"] <= 0:
                continue                               # enough own evidence against it
            prim = sid
            break
        if cands and not prim:
            reason = "candidate strategies lost money on this stock with enough trades"
        out.append({"symbol": P.sym, "sector": P.sector_name, "style": "swing (delivery, long only)",
                    "primary_strategy": prim, "secondary_strategy": None, "long_short": "long only",
                    "status": ("candidate (pooled) - paper trading next" if prim else "NO TRADE"),
                    "reason": reason, "out_of_sample": {sid: r for sid, r in rows.items() if r},
                    "data_from": P.d[0].isoformat(), "data_to": P.d[-1].isoformat(),
                    "evidence_level": "pooled (universe); stock-level samples are too small",
                    "strategy_version": S.VERSION})
    return out


def main(argv: list[str]) -> int:
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
