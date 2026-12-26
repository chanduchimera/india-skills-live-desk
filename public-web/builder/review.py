"""Failure intelligence for swing trades (Part P): a structured review of every losing trade, from facts the daily
bars can show. When the facts do not point anywhere, the reason is "Normal statistical loss" (a small loss inside
the strategy's usual range) or "Unknown"; no story is invented.

The review is hindsight by design (it reads bars up to 10 sessions after the exit), so it can only suggest
hypotheses. Each one must be backtested against the original version, tested out of sample and at higher costs,
and paper traded before any rule changes; nothing here changes a strategy.

    py -m builder.review          # review the losing test-period trades of the Phase 5 ideas
"""

from __future__ import annotations

import collections
import datetime as _dt
import json
import sys
from pathlib import Path

from intraday import monitor

from . import swing_backtest as B
from . import swing_strategies as S

OUT = B.HERE.parent / "workspace" / "builder" / "review"
VERSION = "swing-review-v1 2026-12-25"
AFTER = 10                  # sessions after the exit that the review may read
BREAKOUT_IDEAS = {"11_breakout_volume", "12_breakout_retest", "13_continuation", "15_catalyst", "base_breakout20"}
CHASE_ATR = 0.5             # entry open this far above the signal close counts as chasing
OVEREXTENDED_ATR = 2.5      # signal close this far above EMA 20
TIGHT_STOP_ATR = 1.5
SECTOR_LAG_PCT = 1.0
STOCK_LAG_PCT = 2.0
MARKET_AGAINST_PCT = 1.0    # NIFTY fell this much while the trade was open
NORMAL_LOSS_R = 1.3         # a loss no worse than this (after costs) is a normal stop-out
GAP_MIN_R = 0.1             # a stop fill this much worse than the stop counts as a gap through it
EVENT_MOVE_ATR = 1.5        # a filing counts only when its session closed this far down
ROUTINE_TAGS = {"management", "rating"}
PATTERN_MIN = 5
PATTERN_SHARE = 0.30
BEARISH = {"weak_bear", "strong_bear"}

ORDER = ["Data-quality issue", "Slippage", "Excessive transaction cost", "News impact", "Market-regime mismatch",
         "False breakout", "Late entry", "Incorrect stop placement", "Incorrect exit", "Sector mismatch",
         "Stock-selection error", "Weak volume", "Poor entry timing"]
MECHANICAL = {"Data-quality issue", "Slippage", "Excessive transaction cost"}
LOSS_ONLY = {"Slippage", "Excessive transaction cost", "False breakout", "Incorrect stop placement", "Incorrect exit"}
# measured while the trade was open, so partly a restatement of the loss; a rule needs an entry-time proxy
ENTRY_PROXY = {"Market-regime mismatch": ("bearish regime at entry", "NIFTY below its 50 / 200-day averages at entry"),
               "Sector mismatch": ("sector lagging NIFTY over 20 days at entry",),
               "Stock-selection error": ("stock lagging NIFTY over 60 days at entry",),
               "News impact": ()}
ENTRY_CHECKS = {
    "bearish regime at entry": lambda f: f["regime_entry"] in BEARISH,
    "NIFTY below its 50 / 200-day averages at entry": lambda f: f["market_ok_entry"] is False,
    "sector lagging NIFTY over 20 days at entry": lambda f: f["sector_rs20_entry"] is not None and f["sector_rs20_entry"] < 0,
    "stock lagging NIFTY over 60 days at entry": lambda f: f["rs60_entry"] is not None and f["rs60_entry"] < 0,
    "signal-day volume below its 20-day average": lambda f: f["signal_volume_ratio"] is not None and f["signal_volume_ratio"] < 1,
    "signal close over 2.5 ATR above EMA 20": lambda f: f["stretch_atr"] is not None and f["stretch_atr"] > OVEREXTENDED_ATR,
    "entry open over 0.5 ATR above the signal close": lambda f: f["chase_atr"] is not None and f["chase_atr"] > CHASE_ATR,
}

IMPROVE = {
    "Data-quality issue": "Exclude the affected sessions or fix the data, then re-run the backtest.",
    "Slippage": "Model gap risk explicitly: skip entries when overnight event risk is known, or size for a gap "
                "beyond the stop.",
    "Excessive transaction cost": "Require a larger expected move (a wider target or a higher ATR floor) so costs "
                                  "are a smaller share of the risk.",
    "News impact": "Skip or reduce entries with results or tagged filings due inside the holding period.",
    "Market-regime mismatch": "Block new entries when the market regime turns bearish (pre-register the rule).",
    "False breakout": "Require the breakout to hold for 2 closes, or volume of 2x the 50-day average, before entry.",
    "Late entry": "Tighten the gap-away rule (skip opens more than 0.5 ATR above the signal close).",
    "Incorrect stop placement": "Test a wider structural stop (below the next swing low) with a smaller size.",
    "Incorrect exit": "Test a breakeven or trailing stop once the trade is +1R.",
    "Sector mismatch": "Require the sector index to beat NIFTY over 20 days at entry.",
    "Stock-selection error": "Require positive 60-day relative strength vs NIFTY at entry.",
    "Weak volume": "Require signal-day volume above its 20-day average.",
    "Poor entry timing": "Skip entries more than 2.5 ATR above EMA 20 (overextended).",
    "Normal statistical loss": "None: a normal stop-out for this strategy. Change nothing.",
    "Unknown": "Collect more trades; no hypothesis is supported yet.",
}
VALIDATION = "backtest vs the original version on train data, out-of-sample test, 2x and 3x slippage, then paper"


def _pct(a: float | None, b: float | None) -> float | None:
    return (b / a - 1) * 100 if a and b else None


def _r(x, n: int = 2):
    return None if x is None else round(x, n)


def facts(P: B.Panel, i: int, e: int, j: int, stop: float, target: float | None, nifty: dict, sector: dict | None,
          sid: str | None = None) -> dict:
    """Facts about one long trade: signal bar i, entry bar e (open), exit bar j. Reads bars up to j + AFTER."""
    atr = P.atr[i] or 0.0
    d_e, d_j = P.d[e], P.d[j]
    risk = P.o[e] - stop
    nmove = _pct(nifty.get(d_e), nifty.get(d_j))
    smove = _pct(P.o[e], P.c[j])
    secmove = _pct(sector.get(d_e), sector.get(d_j)) if sector else None
    later = range(j + 1, min(len(P.c), j + 1 + AFTER))
    hit_target_after = bool(target is not None and any(P.h[k] >= target for k in later))
    level = P.hh[20][i]
    back_below = any(P.c[k] < level for k in range(e, min(j + 1, e + 3))) if level else False
    return {
        "nifty_move_pct": _r(nmove), "stock_move_pct": _r(smove), "sector_move_pct": _r(secmove),
        "stock_vs_nifty_pct": _r(smove - nmove) if smove is not None and nmove is not None else None,
        "sector_vs_nifty_pct": _r(secmove - nmove) if secmove is not None and nmove is not None else None,
        "regime_entry": P.regime[i], "regime_exit": P.regime[j], "market_ok_entry": P.market_ok[i],
        "sector_rs20_entry": _r(P.srs[20][i]), "rs60_entry": _r(P.rs[60][i]),
        "adverse_events": [{"d": P.d[k].isoformat(), "tags": sorted(P.cat[k] - ROUTINE_TAGS),
                            "move_atr": _r((P.c[k] - P.c[k - 1]) / P.atr[k - 1])}
                           for k in range(e, j + 1) if P.cat[k] - ROUTINE_TAGS and P.atr[k - 1]
                           and P.c[k] - P.c[k - 1] <= -EVENT_MOVE_ATR * P.atr[k - 1]],
        "bad_data_in_trade": any(k in P.bad_days for k in range(e, j + 1)),
        "chase_atr": _r((P.o[e] - P.c[i]) / atr) if atr else None,
        "stretch_atr": _r((P.c[i] - P.ema[20][i]) / atr) if atr and P.ema[20][i] else None,
        "stop_atr": _r(risk / atr) if atr else None,
        "signal_volume_ratio": _r(P.v[i] / P.vavg20[i]) if P.vavg20[i] else None,
        "target_hit_within_10_after_exit": hit_target_after,
        "breakout_idea": sid in BREAKOUT_IDEAS, "closed_back_below_breakout_level": back_below,
    }


def review(t: dict, f: dict) -> dict:
    """Primary / secondary failure category with evidence, from trade t (net_r, gross_r, mfe_r, reason, exit,
    stop, risk, fill_vs_signal_bps) and facts f. Meant for losing trades (net_r <= 0); on a winner the matched
    categories serve as the base rate."""
    hits, mech = _hits(t, f)
    cats = [c for c in ORDER if hits.get(c)]
    if cats:
        primary = cats[0]
        n_ev = len(hits[primary])
        conf = "high" if primary in MECHANICAL else ("medium" if n_ev >= 2 or len(cats) >= 2 else "low")
        if t["net_r"] >= -NORMAL_LOSS_R and primary not in MECHANICAL:
            alt = "normal variance: one losing trade cannot separate a flaw from bad luck"
        else:
            alt = cats[1].lower() if len(cats) > 1 else "none identified"
    elif t["net_r"] >= -NORMAL_LOSS_R:
        primary, conf, alt = "Normal statistical loss", "medium", "unknown factors the daily bars do not show"
    else:
        primary, conf, alt = "Unknown", "low", "normal variance"
    return {"primary": primary, "secondary": cats[1] if len(cats) > 1 else None, "matched": cats,
            "evidence": [x for c in cats for x in hits[c]], "mechanical_class": mech, "confidence": conf,
            "alternative": alt, "improvement": IMPROVE[primary], "validation_required": VALIDATION,
            "status": "hypothesis, not applied"}


def _hits(t: dict, f: dict) -> tuple[dict[str, list[str]], str]:
    gap_r = (t["stop"] - t["exit"]) / t["risk"] if t["reason"] == "stop" and t.get("risk") else 0.0
    stop = t["stop"] if gap_r > GAP_MIN_R else min(t["stop"], t["exit"])     # rounding-size gaps are not gaps
    mech, _ = monitor.classify({**t, "fill_vs_signal_bps": t.get("fill_vs_signal_bps", 0.0)}, 1, stop,
                               _dt.datetime(2000, 1, 1, 9, 15), None, False)
    hits: dict[str, list[str]] = collections.defaultdict(list)
    if f["bad_data_in_trade"]:
        hits["Data-quality issue"].append("a corporate action or unreliable data inside the trade")
    if mech == "gap_through_stop":
        hits["Slippage"].append("opened below the stop: exit %.2f vs stop %.2f (%.2fR worse)" % (
            t["exit"], t["stop"], gap_r))
    if mech == "costs":
        hits["Excessive transaction cost"].append("made %.2fR before costs, lost after them" % t["gross_r"])
    for ev in f["adverse_events"]:
        hits["News impact"].append("%s on %s, a %.1f ATR down day" % (", ".join(ev["tags"]), ev["d"], -ev["move_atr"]))
    if f["regime_exit"] in BEARISH and f["regime_entry"] not in BEARISH:
        hits["Market-regime mismatch"].append("regime turned %s from %s" % (f["regime_exit"], f["regime_entry"]))
    if f["nifty_move_pct"] is not None and f["nifty_move_pct"] <= -MARKET_AGAINST_PCT:
        hits["Market-regime mismatch"].append("NIFTY %.1f%% while open" % f["nifty_move_pct"])
    if f["breakout_idea"] and t["reason"] == "stop" and t["mfe_r"] < 0.5 and f["closed_back_below_breakout_level"]:
        hits["False breakout"].append("closed back below the breakout level within 3 sessions, best +%.2fR" % t["mfe_r"])
    if f["chase_atr"] is not None and f["chase_atr"] > CHASE_ATR:
        hits["Late entry"].append("entry open %.2f ATR above the signal close" % f["chase_atr"])
    if t["reason"] == "stop" and f["target_hit_within_10_after_exit"]:
        if f["stop_atr"] is not None and f["stop_atr"] < TIGHT_STOP_ATR:
            hits["Incorrect stop placement"].append("stop %.2f ATR; the target was reached within %d sessions "
                                                    "after the stop-out" % (f["stop_atr"], AFTER))
        else:
            hits["Poor entry timing"].append("target reached within %d sessions after the stop-out (premature "
                                             "entry)" % AFTER)
    if mech == "gave_back":
        hits["Incorrect exit"].append("was +%.2fR, then lost" % t["mfe_r"])
    if f["sector_vs_nifty_pct"] is not None and f["sector_vs_nifty_pct"] <= -SECTOR_LAG_PCT:
        hits["Sector mismatch"].append("sector %.1f%% vs NIFTY while open" % f["sector_vs_nifty_pct"])
    if f["stock_vs_nifty_pct"] is not None and f["stock_vs_nifty_pct"] <= -STOCK_LAG_PCT \
            and (f["nifty_move_pct"] or 0) >= 0:
        hits["Stock-selection error"].append("stock %.1f%% vs NIFTY while the market rose" % f["stock_vs_nifty_pct"])
    if f["signal_volume_ratio"] is not None and f["signal_volume_ratio"] < 1.0:
        hits["Weak volume"].append("signal-day volume %.2fx its 20-day average" % f["signal_volume_ratio"])
    if f["stretch_atr"] is not None and f["stretch_atr"] > OVEREXTENDED_ATR:
        hits["Poor entry timing"].append("signal close %.1f ATR above EMA 20 (overextended)" % f["stretch_atr"])
    return hits, mech


def _share(rows: list, pred) -> float | None:
    return sum(1 for r in rows if pred(r)) / len(rows) * 100 if rows else None


def _cmp(lo: float | None, wi: float | None) -> dict:
    return {"losers_pct": _r(lo, 1), "winners_pct": _r(wi, 1),
            "difference_pts": _r(lo - wi, 1) if lo is not None and wi is not None else None}


def base_rates(losers: list[dict], winners: list[dict]) -> dict:
    """Share of losers vs winners matching each category (any match, not only the primary) and each entry-time
    check. Loss-only categories have no winner rate. A category as common among winners does not explain the
    losses."""
    cats = {c: _cmp(_share(losers, lambda r: c in r["matched"]),
                    None if c in LOSS_ONLY else _share(winners, lambda r: c in r["matched"])) for c in ORDER}
    entry = {k: _cmp(_share(losers, lambda r: fn(r["facts"])), _share(winners, lambda r: fn(r["facts"])))
             for k, fn in ENTRY_CHECKS.items()}
    return {"categories": cats, "entry_checks": entry}


def patterns(reviews: list[dict], rates: dict[str, dict] | None = None, group_key: str = "strategy",
             min_diff: float = 10.0) -> list[dict]:
    """Recurring failure categories: at least PATTERN_MIN losses and PATTERN_SHARE of a group's losers as the
    primary reason. With base rates, a category must also be min_diff points more common among losers than
    winners, and a category measured during the trade needs an entry-time check that separates them too;
    otherwise it is kept as 'descriptive only'."""
    by: dict[str, list[str]] = collections.defaultdict(list)
    for r in reviews:
        by[r.get(group_key) or "-"].append(r["primary"])
    out = []
    for g, cats in by.items():
        n = len(cats)
        br_g = (rates or {}).get(g) or {}
        for c, k in collections.Counter(cats).most_common():
            if c in ("Normal statistical loss", "Unknown") or k < PATTERN_MIN or k / n < PATTERN_SHARE:
                continue
            row = {group_key: g, "category": c, "losses": k, "share_pct": round(k / n * 100, 1),
                   "hypothesis": IMPROVE[c], "validation_required": VALIDATION, "status": "needs testing"}
            if br_g:
                br = br_g["categories"][c]
                row["base_rate"] = br
                if br["difference_pts"] is not None and br["difference_pts"] < min_diff:
                    continue
                if c in ENTRY_PROXY:
                    proxies = {p: br_g["entry_checks"][p] for p in ENTRY_PROXY[c]}
                    row["entry_proxies"] = proxies
                    if not any((v["difference_pts"] or 0) >= min_diff for v in proxies.values()):
                        row.update(status="descriptive only: nothing known at entry separates these losers",
                                   hypothesis=None)
            out.append(row)
    return out


# ---------------------------------------------------------------- backtest review (Phase 5 test trades)

def review_trades(panels: list[B.Panel], trades: list[dict], sid: str, nifty: dict, sectors: dict) -> list[dict]:
    """Review every trade (losers for the report, winners for the base rates)."""
    by_sym = {P.sym: P for P in panels}
    out = []
    for t in trades:
        P = by_sym[t["symbol"]]
        i, e, j = P._index(_dt.date.fromisoformat(t["date"])), P._index(_dt.date.fromisoformat(t["entry_date"])), \
            P._index(_dt.date.fromisoformat(t["exit_date"]))
        target_r = B.EXITS[t["exit_name"]][0] if t.get("exit_name") else None
        target = t["entry"] + target_r * t["risk"] if target_r else t["entry"] + 2 * t["risk"]
        f = facts(P, i, e, j, t["stop"], target, nifty, sectors.get(P.sector_name), sid)
        tt = dict(t, fill_vs_signal_bps=0.0)
        rv = review(tt, f)
        out.append({"symbol": t["symbol"], "strategy": sid, "date": t["date"], "exit_date": t["exit_date"],
                    "net_r": round(t["net_r"], 3), "reason": t["reason"], "mfe_r": round(t["mfe_r"], 3),
                    **rv, "facts": f})
    return out


def run(log=print) -> dict:
    from . import daily
    from . import swing_walkforward as W
    wf = json.loads((W.OUT / "summary.json").read_text(encoding="utf-8"))
    panels = B.load_panels(log=log)
    nifty = {b.d: b.c for b in daily.load("NIFTY50")}
    sectors = {P.sector_name: {b.d: b.c for b in daily.load(P.sector_name)} for P in panels}
    start, end = (_dt.date.fromisoformat(x) for x in wf["periods"]["test"])
    out = {"version": VERSION, "generated": _dt.datetime.now().isoformat(timespec="seconds"),
           "period": [start.isoformat(), end.isoformat()], "ideas": {}}
    allrev, rates = [], {}
    for sid, idea in wf["ideas"].items():
        ex = idea["picked_exit"]
        trades = W.evaluate(panels, sid, idea["params"], ex, start, end)
        for t in trades:
            t["exit_name"] = ex
        both = review_trades(panels, trades, sid, nifty, sectors)
        rev = [r for r in both if r["net_r"] <= 0]
        rates[sid] = base_rates(rev, [r for r in both if r["net_r"] > 0])
        allrev += rev
        cnt = collections.Counter(r["primary"] for r in rev)
        sec = collections.Counter(r["secondary"] for r in rev if r["secondary"])
        out["ideas"][sid] = {
            "name": S.STRATEGIES[sid]["name"], "exit": ex, "state": idea["state"], "trades": len(trades),
            "losers": len(rev), "loss_r": round(sum(r["net_r"] for r in rev), 1),
            "primary": dict(cnt.most_common()), "secondary": dict(sec.most_common()),
            "loss_r_by_primary": {c: round(sum(r["net_r"] for r in rev if r["primary"] == c), 1) for c in cnt},
            "confidence": dict(collections.Counter(r["confidence"] for r in rev)),
            "base_rates": rates[sid],
            "examples": sorted(rev, key=lambda r: r["net_r"])[:8],
        }
        log("%s: %d trades, %d losers: %s" % (sid, len(trades), len(rev), dict(cnt.most_common(6))))
        log("  categories, losers vs winners %%: %s" % {c: (v["losers_pct"], v["winners_pct"])
                                                       for c, v in rates[sid]["categories"].items() if v["losers_pct"]})
        log("  at entry, losers vs winners %%: %s" % {c: (v["losers_pct"], v["winners_pct"])
                                                     for c, v in rates[sid]["entry_checks"].items()})
    out["patterns"] = patterns(allrev, rates)
    out["notes"] = ["Backtest trades of the frozen Phase 5 picks on the test period (Jul 2023 onward), not paper trades.",
                    "The review reads up to %d sessions after each exit (hindsight); categories are evidence-based "
                    "hypotheses, never applied automatically." % AFTER,
                    "A category counts as a pattern only when it is at least 10 points more common among losers than "
                    "winners; otherwise it describes the period, not the losses.",
                    "Hypotheses found on the test period cannot be validated on it: they need data after today.",
                    "Both ideas stay rejected (Phase 5); this report explains how they lost, not how to rescue them."]
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "backtest_review.json").write_text(json.dumps(out), encoding="utf-8")
    return out


def main(argv: list[str]) -> int:
    res = run()
    for p in res["patterns"]:
        print("pattern", p)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
