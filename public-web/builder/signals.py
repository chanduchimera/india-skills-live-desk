"""Swing signal engine (Part M) and position sizing (Part N) for the NIFTY 100, long only, delivery.

A signal card exists for every stock every day; most say NO TRADE with the reasons. BUY needs a strategy that is a
candidate or better in the walk-forward validation (builder.swing_walkforward), firing on the latest close, with
no rejection rule triggered. Candidates are paper trading only (Phase 7). No orders are ever placed.

    py -m builder.signals            # latest stored session (runs the scan first if it is older)
"""

from __future__ import annotations

import datetime as _dt
import json
import math
import sys
from pathlib import Path

from intraday import costs, universe

from . import daily, regime, swing_levels
from . import swing_backtest as B
from . import swing_scan as SC
from . import swing_strategies as S

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "workspace" / "builder" / "signals"
WF = HERE.parent / "workspace" / "builder" / "walkforward" / "summary.json"
VERSION = "swing-signals-v1 2026-12-25"

# Research defaults (Part N); every value can be overridden per request.
RISK = {"capital": 100_000.0, "risk_pct": 0.5, "max_daily_loss_pct": 1.0, "max_positions": 3,
        "max_per_sector": 1, "max_notional_pct": 100.0, "max_value_share_pct": 1.0, "pause_after_losses": 3}
MIN_REWARD_R = 2.0          # room to the nearest resistance, in R
TRADABLE_STATES = ("candidate", "validated")
RISK_TAGS = {"risk", "regulatory"}

EVIDENCE_WEIGHTS = {"data": 0.15, "validation": 0.25, "sample": 0.10, "regime": 0.10, "setup": 0.15,
                    "execution": 0.10, "reward_risk": 0.10, "news": 0.05}


def _r(x, n: int = 2):
    return None if x is None else round(x, n)


# ---------------------------------------------------------------- sizing

def size(entry: float, stop: float, capital: float = RISK["capital"], risk_pct: float = RISK["risk_pct"],
         value20: float | None = None, max_notional_pct: float = RISK["max_notional_pct"],
         max_value_share_pct: float = RISK["max_value_share_pct"]) -> dict:
    """Long delivery position size.

    Quantity = floor((capital x risk % - estimated costs) / (entry - stop)), then capped by the cash available
    (no leverage for delivery), the notional limit and a share of the 20-day median traded value. Estimated
    costs are Zerodha delivery charges plus slippage at entry and at a stop exit."""
    if not (entry > 0 and stop > 0 and capital > 0 and risk_pct > 0):
        return {"ok": False, "error": "entry, stop, capital and risk % must be positive"}
    rps = entry - stop
    if rps <= 0:
        return {"ok": False, "error": "the stop must be below the entry (long only)"}
    risk_amt = capital * risk_pct / 100
    es, xs = costs.daily_slippage_bps(value20), costs.daily_slippage_bps(value20, stop=True)

    def cost_at(q: int) -> float:
        rt = costs.delivery_round_trip(entry, stop, q, es, xs)
        return rt["charges"] + rt["slippage"]

    caps = {"cash": int(math.floor(capital / entry)),
            "notional": int(math.floor(capital * max_notional_pct / 100 / entry))}
    if value20:
        caps["liquidity"] = int(math.floor(value20 * max_value_share_pct / 100 / entry))
    q0 = min(int(math.floor(risk_amt / rps)), *caps.values())
    caps = {"risk": max(0, int(math.floor((risk_amt - cost_at(q0)) / rps))) if q0 else 0, **caps}
    qty = min(caps.values())
    binding = min(caps, key=lambda k: caps[k])
    rt = costs.delivery_round_trip(entry, stop, qty, es, xs) if qty else None
    warn = []
    if qty == 0:
        warn.append("risk budget is smaller than one share's risk plus costs" if binding == "risk"
                    else "position limit (%s) allows no shares" % binding)
    elif binding != "risk":
        warn.append("size capped by the %s limit, so the risk taken is below the budget" % binding)
    return {
        "ok": True, "entry": _r(entry), "stop": _r(stop), "risk_per_share": _r(rps), "quantity": qty,
        "binding_limit": binding, "limits": caps, "notional": _r(qty * entry),
        "risk_budget": _r(risk_amt), "price_risk": _r(qty * rps),
        "estimated_costs": _r(rt["charges"] + rt["slippage"]) if rt else 0.0,
        "estimated_loss_at_stop": _r(-rt["net"]) if rt else 0.0,
        "slippage_bps": {"entry": es, "stop_exit": xs},
        "margin": "cash delivery: the full notional is paid, no leverage",
        "warnings": warn,
        "note": "estimated risk; the actual risk is known only after the fills (a gap through the stop loses more)",
    }


# ---------------------------------------------------------------- evidence score

def evidence(parts: dict) -> dict:
    """Weighted 0-100 research confidence score from component scores (None = not applicable, left out)."""
    have = {k: v for k, v in parts.items() if v is not None}
    den = sum(EVIDENCE_WEIGHTS[k] for k in have)
    score = sum(EVIDENCE_WEIGHTS[k] * v for k, v in have.items()) / den if den else 0.0
    return {"score": round(score, 1), "parts": {k: _r(v, 0) for k, v in parts.items()},
            "label": "research confidence score (evidence quality), not a probability of success"}


def evidence_parts(idea: dict | None, fired: bool, lv: dict, row: dict | None, fresh: bool, reg: str | None) -> dict:
    state = (idea or {}).get("state")
    test = (idea or {}).get("test") or {}
    cat = (row or {}).get("catalysts") or {}
    by_reg = (test.get("by_regime") or {}).get(reg or "") or {}
    value = ((row or {}).get("value20_cr") or 0) * 1e7
    room = (lv.get("reference") or {}).get("room_to_resistance_r")
    news_risk = any(set(a.get("tags", [])) & RISK_TAGS for a in cat.get("announcements", []))
    return {
        "data": 100.0 if fresh and row else (50.0 if fresh else 0.0),
        "validation": {"validated": 100.0, "candidate": 60.0}.get(state, 0.0),
        "sample": min(100.0, test.get("n", 0) / 3.0) if idea else 0.0,
        "regime": (None if not idea else 50.0 if by_reg.get("n", 0) < 30 else
                   100.0 if by_reg.get("expectancy_r", 0) > 0 else 0.0),
        "setup": 100.0 if fired else 0.0,
        "execution": 100.0 if value >= 2e9 else 70.0 if value >= 5e8 else 40.0,
        "reward_risk": 100.0 if room is None or room >= 3 else 70.0 if room >= MIN_REWARD_R else 30.0,
        "news": 50.0 if not cat.get("available") else (0.0 if news_risk else 100.0),
    }


# ---------------------------------------------------------------- cards

def strategy_fires(P: B.Panel, sid: str, params: dict) -> float | None:
    """Stop of the strategy's signal on the panel's last bar (same bounds as the backtest), else None."""
    st = S.STRATEGIES[sid]
    i = len(P.c) - 1
    if not P.ready[i] or P.blocked[i]:
        return None
    s = st["fn"](P, i, params)
    if s is None or s >= P.c[i]:
        return None
    a = P.atr[i]
    s = min(s, P.c[i] - B.MIN_STOP_ATR * a)
    return None if P.c[i] - s > st.get("max_atr", B.MAX_STOP_ATR) * a else s


def card(sym: str, name: str, lv: dict, row: dict | None, excluded: str | None, profile: dict | None,
         ideas: dict, reg_row: dict | None, latest: str, stop: float | None = None) -> dict:
    """One signal card. stop: the primary strategy's stop when it fired on the latest close (else None)."""
    sid = (profile or {}).get("primary_strategy")
    idea = ideas.get(sid) if sid else None
    reg = (reg_row or {}).get("trend")
    fresh = lv.get("asof") == latest
    fired = stop is not None
    reasons, waits = [], []
    if not fresh:
        reasons.append("data is stale (last bar %s, latest session %s)" % (lv.get("asof"), latest))
    if excluded:
        reasons.append("stock is unsuitable: %s" % excluded)
    if not sid or not idea or idea.get("state") not in TRADABLE_STATES:
        reasons.append((profile or {}).get("reason") or "no validated strategy for this stock")
    if row and "avoid" in row.get("lists", []):
        reasons.append("on the scanner's avoid list")
    if row and row.get("corporate_action"):
        reasons.append("corporate action in the last %d sessions" % SC.CA_LOOKBACK)
    ref = lv.get("reference") or {}
    entry, plan = lv.get("close"), None
    if idea and idea.get("state") in TRADABLE_STATES and not reasons:
        if not fired:
            waits.append("%s has no signal on the latest close" % S.STRATEGIES[sid]["name"])
        else:
            risk = entry - stop
            res = ref.get("nearest_resistance")
            room = (res - entry) / risk if res is not None and risk > 0 else None
            if risk <= 0:
                reasons.append("stop loss is undefined")
            elif room is not None and room < MIN_REWARD_R:
                reasons.append("reward is insufficient (%.1fR to resistance, %.0fR needed)" % (room, MIN_REWARD_R))
            by_reg = ((idea.get("test") or {}).get("by_regime") or {}).get(reg or "") or {}
            if by_reg.get("n", 0) >= 30 and by_reg.get("expectancy_r", 0) <= 0:
                reasons.append("market regime conflicts (%s: %+.2fR a trade on test)" % (reg, by_reg["expectancy_r"]))
            cat = (row or {}).get("catalysts") or {}
            if any(set(a.get("tags", [])) & RISK_TAGS for a in cat.get("announcements", [])):
                waits.append("risk / regulatory filing in the last %d sessions: read it first" % SC.EVENT_LOOKBACK)
            plan = {"entry_type": "next open (skip if it opens more than %.0f ATR above the close or at / below the "
                                  "stop)" % B.GAP_AWAY_ATR,
                    "entry": _r(entry), "stop": _r(stop),
                    "target_1": _r(entry + 2 * risk), "target_2": _r(entry + 3 * risk),
                    "exit_rule": idea.get("picked_exit"), "risk_reward": "1:2 / 1:3"}
    status = "NO TRADE" if reasons else ("WAIT FOR CONFIRMATION" if waits and fired else
                                         "WATCH" if waits else "BUY")
    ev = evidence(evidence_parts(idea, fired, lv, row, fresh, reg))
    cat = (row or {}).get("catalysts") or {}
    return {
        "id": "SW-%s-%s-%s" % (lv.get("asof"), sym, sid or "none"), "symbol": sym, "name": name,
        "style": "swing (delivery, long only)", "direction": "LONG" if status in ("BUY", "WAIT FOR CONFIRMATION") else None,
        "status": status, "reasons": reasons + waits, "paper_only": True,
        "strategy": sid, "strategy_name": S.STRATEGIES[sid]["name"] if sid in S.STRATEGIES else None,
        "strategy_version": S.VERSION, "strategy_state": (idea or {}).get("state"), "plan": plan,
        "timeframe": "daily", "regime": reg, "asof": lv.get("asof"),
        "expires": "next session: at the open if it opens beyond the entry rules, else at its close",
        "scores": {"suitability": (row or {}).get("score"), "momentum": ((row or {}).get("parts") or {}).get("relative_strength"),
                   "liquidity_cr": (row or {}).get("value20_cr")},
        "relative_strength": {"rs20": (row or {}).get("rs20"), "rs60": (row or {}).get("rs60"),
                              "sector_rs20": (row or {}).get("sector_rs20")},
        "relative_volume": (row or {}).get("vol20_60"),
        "out_of_sample": (profile or {}).get("out_of_sample"),
        "news": {"available": cat.get("available", False), "recent_results": cat.get("recent_results", []),
                 "days_since_results": cat.get("days_since_results"), "announcements": cat.get("announcements", [])},
        "evidence": ev, "data_fresh": fresh,
    }


def portfolio_filter(cards: list[dict], limits: dict = RISK) -> None:
    """Keep at most max_positions BUY cards and max_per_sector per sector (highest evidence first); the rest
    become NO TRADE with the reason (duplicate / correlated exposure)."""
    buys = sorted((c for c in cards if c["status"] == "BUY"), key=lambda c: -c["evidence"]["score"])
    per_sector: dict[str, int] = {}
    kept = 0
    for c in buys:
        sec = c.get("sector") or ""
        if kept >= limits["max_positions"]:
            c["status"], c["direction"] = "NO TRADE", None
            c["reasons"].append("maximum of %d new positions reached" % limits["max_positions"])
        elif per_sector.get(sec, 0) >= limits["max_per_sector"]:
            c["status"], c["direction"] = "NO TRADE", None
            c["reasons"].append("sector exposure limit (%d per sector)" % limits["max_per_sector"])
        else:
            kept += 1
            per_sector[sec] = per_sector.get(sec, 0) + 1


# ---------------------------------------------------------------- build

def build(root: Path = daily.ROOT, wf_path: Path = WF, log=print) -> dict:
    nifty = daily.load("NIFTY50", root)
    if not nifty:
        raise RuntimeError("no daily data: run py -m builder.daily sync")
    latest = nifty[-1].d
    scan_p = SC.OUT / "scan_latest.json"
    scan = json.loads(scan_p.read_text(encoding="utf-8")) if scan_p.exists() else None
    if not scan or scan.get("asof") != latest.isoformat():
        log("running the swing scan for %s" % latest)
        scan = SC.scan(latest, root)
        SC.save(scan)
    wf = json.loads(wf_path.read_text(encoding="utf-8")) if wf_path.exists() else {"ideas": {}, "profiles": []}
    ideas, profiles = wf.get("ideas", {}), {p["symbol"]: p for p in wf.get("profiles", [])}
    rows = {r["symbol"]: r for r in scan["rows"]}
    excl = {e["symbol"]: e["reason"] for e in scan["excluded"]}
    try:
        reg_row = regime.load().at(latest)
    except (OSError, ValueError):
        reg_row = None
    stops: dict[str, float] = {}
    live = {s for s, p in profiles.items() if p.get("primary_strategy") and
            (ideas.get(p["primary_strategy"]) or {}).get("state") in TRADABLE_STATES}
    if live:
        log("checking today's signals of %d stocks with a candidate strategy" % len(live))
        for P in B.load_panels(root, log=log):
            if P.sym in live and P.d[-1] == latest:
                sid = profiles[P.sym]["primary_strategy"]
                s = strategy_fires(P, sid, ideas[sid]["params"])
                if s is not None:
                    stops[P.sym] = s
    ev = daily.events(root)
    out_levels, cards = {}, []
    for s in universe.stocks():
        sym = s["symbol"]
        bars = daily.load(sym, root, end=latest)
        lv = swing_levels.levels(bars, events=ev.get(sym, set())) if len(bars) > 60 else \
            {"ok": False, "error": "under 60 sessions of history", "asof": bars[-1].d.isoformat() if bars else None}
        out_levels[sym] = lv
        if not lv.get("ok"):
            cards.append({"id": "SW-%s-%s-none" % (latest, sym), "symbol": sym, "name": s["name"], "status": "NO TRADE",
                          "reasons": [lv.get("error")], "evidence": evidence({}), "sector": s["sector_index"],
                          "paper_only": True})
            continue
        c = card(sym, s["name"], lv, rows.get(sym), excl.get(sym), profiles.get(sym), ideas, reg_row,
                 latest.isoformat(), stops.get(sym))
        c["sector"] = s["sector_index"]
        cards.append(c)
    portfolio_filter(cards)
    counts: dict[str, int] = {}
    for c in cards:
        counts[c["status"]] = counts.get(c["status"], 0) + 1
    return {
        "version": VERSION, "levels_version": swing_levels.VERSION, "asof": latest.isoformat(),
        "generated": _dt.datetime.now().isoformat(timespec="seconds"),
        "regime": {k: reg_row.get(k) for k in ("d", "trend", "volatility")} if reg_row else None,
        "risk_defaults": RISK, "min_reward_r": MIN_REWARD_R, "evidence_weights": EVIDENCE_WEIGHTS,
        "tradable_strategies": sorted({profiles[s]["primary_strategy"] for s in live}),
        "counts": counts, "cards": cards, "levels": out_levels,
        "notes": ["Long only, delivery. Paper trading and education only; no orders are placed.",
                  "BUY needs a strategy that reached at least 'candidate' in the walk-forward validation. "
                  "None has, so every card is NO TRADE today.",
                  "Reference levels describe the chart; projected targets are not expected outcomes.",
                  "Next results dates are not available (only past NSE filings); check the company's calendar."],
    }


def save(res: dict, out: Path = OUT) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    (out / ("signals_%s.json" % res["asof"])).write_text(json.dumps(res), encoding="utf-8")
    p = out / "signals_latest.json"
    p.write_text(json.dumps(res), encoding="utf-8")
    return p


def main(argv: list[str]) -> int:
    res = build()
    p = save(res)
    print("%s: %s -> %s" % (res["asof"], res["counts"], p))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
