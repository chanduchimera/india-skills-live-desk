"""Swing paper trading (Part O) for the builder's signal cards: every BUY card is followed from the next open to
its exit with the backtest's own trade manager (swing_backtest.walk), sized by signals.size, costed with Zerodha
delivery charges and slippage, and limited by the Part N portfolio rules. Losing trades get a failure review
(builder.review). No orders are placed.

Original cards are stored once and never edited; trade states are recomputed from them and the daily bars on
every run, and each change is appended to an event log. Missed entries and trades skipped by a portfolio limit
are kept apart from losing trades.

    py -m builder.paper          # after py -m builder.signals, once per session
"""

from __future__ import annotations

import datetime as _dt
import json
import sys
from pathlib import Path

from intraday import costs, monitor
from intraday.learning import MIN_LIVE, bootstrap_ci

from . import daily, review, signals
from . import swing_backtest as B
from . import swing_strategies as S

OUT = B.HERE.parent / "workspace" / "builder" / "paper"
VERSION = "swing-paper-v1 2026-12-25"
PAUSE_SESSIONS = 5          # sessions without new entries after 3 straight losses
ENTERED = ("open", "closed")


def _r(x, n: int = 2):
    return None if x is None else round(x, n)


def load(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"version": VERSION, "signals": {}, "trades": {}, "events": [], "days": {}}


def save(j: dict, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(j, indent=1), encoding="utf-8")
    tmp.replace(path)


def record(j: dict, doc: dict, ideas: dict, now: str) -> int:
    """Store new BUY / WAIT cards from one signals file (never overwrites a stored card). -> number added."""
    j["days"][doc["asof"]] = doc.get("counts", {})
    n = 0
    for c in doc.get("cards", []):
        if c.get("status") not in ("BUY", "WAIT FOR CONFIRMATION") or c["id"] in j["signals"]:
            continue
        idea = ideas.get(c.get("strategy")) or {}
        j["signals"][c["id"]] = {"card": c, "params": idea.get("params", {}), "exit_name": (c.get("plan") or {}).get("exit_rule"),
                                 "recorded": now}
        j["events"].append({"t": now, "id": c["id"], "event": "signal recorded", "status": c["status"]})
        n += 1
    return n


def simulate(sig: dict, P: B.Panel, risk_cfg: dict = signals.RISK, nifty: dict | None = None,
             sector: dict | None = None) -> dict:
    """Lifecycle of one stored signal on the stock's daily panel."""
    c = sig["card"]
    plan = c.get("plan") or {}
    base = {"id": c["id"], "symbol": c["symbol"], "sector": c.get("sector"), "strategy": c.get("strategy"),
            "strategy_version": c.get("strategy_version"), "signal_date": c["asof"], "original": plan,
            "news_at_entry": c.get("news"), "regime": c.get("regime"), "key": c.get("strategy"),
            "version": c.get("strategy_version"), "date": c["asof"]}
    if c["status"] != "BUY":
        return dict(base, status="not entered", note="waiting for confirmation: not traded")
    d = _dt.date.fromisoformat(c["asof"])
    i = P._index(d)
    if i >= len(P.d) or P.d[i] != d:
        return dict(base, status="error", note="no bar on the signal date")
    e = i + 1
    if e >= len(P.d):
        return dict(base, status="pending", note="waiting for the next open")
    stop, fill, atr = plan["stop"], P.o[e], P.atr[i]
    base["entry_date"] = P.d[e].isoformat()
    if fill <= stop:
        return dict(base, status="missed", fill=_r(fill), note="opened at or below the stop")
    if fill - P.c[i] > B.GAP_AWAY_ATR * atr:
        return dict(base, status="missed", fill=_r(fill), note="opened more than %.0f ATR above the signal close" % B.GAP_AWAY_ATR)
    risk = fill - stop
    sz = signals.size(fill, stop, risk_cfg["capital"], risk_cfg["risk_pct"], P.value20[i],
                      risk_cfg["max_notional_pct"], risk_cfg["max_value_share_pct"])
    qty = sz.get("quantity", 0)
    if not qty:
        return dict(base, status="missed", fill=_r(fill), note="size 0: %s" % "; ".join(sz.get("warnings", [])))
    st = S.STRATEGIES.get(c.get("strategy")) or {}
    exit_name = sig.get("exit_name") or "target_2R"
    w = B.walk(P, e, stop, risk, exit_name, st.get("exit_rule"), sig.get("params") or {})
    slip = (fill - P.c[i]) / P.c[i] * 1e4
    t = dict(base, fill=_r(fill), stop=_r(stop), risk=risk, qty=qty, notional=_r(qty * fill),
             estimated_loss_at_stop=sz["estimated_loss_at_stop"], fill_vs_signal_bps=_r(slip, 1),
             mfe_r=_r(w["mfe"] / risk, 3), mae_r=_r(w["mae"] / risk, 3))
    es = costs.daily_slippage_bps(P.value20[i])
    if w["reason"] == "open":
        last = P.c[-1]
        rt = costs.delivery_round_trip(fill, last, qty, es, costs.daily_slippage_bps(P.value20[i]))
        return dict(t, status="open", last=_r(last), as_of=P.d[-1].isoformat(), open_r=_r((last - fill) / risk, 3),
                    open_net=_r(rt["net"]), held=len(P.d) - e)
    j = w["j"]
    xs = costs.daily_slippage_bps(P.value20[i], stop=w["reason"] == "stop")
    rt = costs.delivery_round_trip(fill, w["exit"], qty, es, xs)
    t.update(status="closed", exit=_r(w["exit"]), exit_date=P.d[j].isoformat(), reason=w["reason"], hold=j - e + 1,
             gross=rt["gross"], charges=rt["charges"], slippage=rt["slippage"], net=rt["net"],
             gross_r=_r((w["exit"] - fill) / risk, 3), net_r=_r(rt["net"] / (risk * qty), 3),
             outcome="win" if rt["net"] > 0 else "loss")
    if nifty:
        t["nifty_move_pct"] = _r(review._pct(nifty.get(P.d[e]), nifty.get(P.d[j])))
    if sector:
        t["sector_move_pct"] = _r(review._pct(sector.get(P.d[e]), sector.get(P.d[j])))
    if t["net_r"] <= 0:
        f = review.facts(P, i, e, j, stop, plan.get("target_1"), nifty or {}, sector, c.get("strategy"))
        rv = review.review(t, f)
        t.update(review=dict(rv, facts=f), failure=rv["primary"], tags=rv["matched"][1:])
    return t


def apply_limits(trades: list[dict], sessions: list[_dt.date], risk_cfg: dict = signals.RISK) -> None:
    """Part N limits in entry order: no duplicate symbol, at most max_positions open, max_per_sector per sector,
    no entries the session after realised losses reach the daily limit, a pause of PAUSE_SESSIONS sessions
    after 3 straight losses. Blocked trades become 'skipped' with the reason (their results are dropped)."""
    idx = {d: k for k, d in enumerate(sessions)}
    accepted: list[dict] = []
    limit = risk_cfg["capital"] * risk_cfg["max_daily_loss_pct"] / 100
    for t in sorted((t for t in trades if t["status"] in ENTERED), key=lambda t: (t["entry_date"], t["id"])):
        d = t["entry_date"]
        active = [a for a in accepted if a["entry_date"] <= d and (a["status"] == "open" or a["exit_date"] >= d)]
        closed = sorted((a for a in accepted if a["status"] == "closed" and a["exit_date"] < d),
                        key=lambda a: a["exit_date"])
        prev_loss = sum(a["net"] for a in closed if a["exit_date"] == t["signal_date"] and a["net"] < 0)
        last3 = closed[-3:]
        why = None
        if any(a["symbol"] == t["symbol"] for a in active):
            why = "duplicate: a position in this stock is already open"
        elif len(active) >= risk_cfg["max_positions"]:
            why = "maximum of %d open positions" % risk_cfg["max_positions"]
        elif sum(1 for a in active if a.get("sector") == t.get("sector")) >= risk_cfg["max_per_sector"]:
            why = "sector limit (%d open per sector)" % risk_cfg["max_per_sector"]
        elif prev_loss <= -limit:
            why = "daily loss limit: Rs %.0f realised on %s" % (-prev_loss, t["signal_date"])
        elif len(last3) == 3 and all(a["net"] <= 0 for a in last3):
            k_last = idx.get(_dt.date.fromisoformat(last3[-1]["exit_date"]))
            k_now = idx.get(_dt.date.fromisoformat(d))
            if k_last is not None and k_now is not None and k_now - k_last <= PAUSE_SESSIONS:
                why = "paused for %d sessions after 3 losses in a row" % PAUSE_SESSIONS
        if why:
            t.update(status="skipped", skip_reason=why)
            for k in ("exit", "exit_date", "reason", "hold", "gross", "charges", "slippage", "net", "gross_r",
                      "net_r", "outcome", "review", "failure", "tags", "last", "open_r", "open_net"):
                t.pop(k, None)
        else:
            accepted.append(t)


def summarize(trades: list[dict]) -> dict:
    s = monitor.failure_summary([t for t in trades if t["status"] in ENTERED + ("missed",)])
    s["skipped"] = sum(1 for t in trades if t["status"] == "skipped")
    s["not_entered"] = sum(1 for t in trades if t["status"] == "not entered")
    health = {}
    closed = [t for t in trades if t["status"] == "closed"]
    for key in sorted({(t["strategy"], t["strategy_version"]) for t in closed}):
        rows = [t for t in closed if (t["strategy"], t["strategy_version"]) == key]
        lo, hi = bootstrap_ci(rows) if len(rows) >= MIN_LIVE else (None, None)
        health["%s %s" % key] = {
            "closed": len(rows), "expectancy_r": _r(sum(t["net_r"] for t in rows) / len(rows), 3),
            "ci_low": _r(lo, 3), "ci_high": _r(hi, 3),
            "verdict": ("too few trades (%d of %d)" % (len(rows), MIN_LIVE) if len(rows) < MIN_LIVE else
                        "significantly negative: review the strategy (no automatic change)" if hi is not None and hi < 0
                        else "no significant problem")}
    s["strategy_health"] = health
    s["patterns"] = review.patterns([dict(t["review"], strategy=t["strategy"]) for t in closed if t.get("review")])
    return s


def run(path: Path = OUT / "journal.json", sig_dir: Path = signals.OUT, wf_path: Path = signals.WF,
        root: Path = daily.ROOT, log=print) -> dict:
    now = _dt.datetime.now().isoformat(timespec="seconds")
    j = load(path)
    wf = json.loads(wf_path.read_text(encoding="utf-8")) if wf_path.exists() else {}
    added = 0
    for p in sorted(sig_dir.glob("signals_2*.json")):
        added += record(j, json.loads(p.read_text(encoding="utf-8")), wf.get("ideas", {}), now)
    trades: list[dict] = []
    if j["signals"]:
        need = {s["card"]["symbol"] for s in j["signals"].values()}
        panels = {P.sym: P for P in B.load_panels(root, log=log) if P.sym in need}
        nifty = {b.d: b.c for b in daily.load("NIFTY50", root)}
        sectors: dict[str, dict] = {}
        for sig in j["signals"].values():
            P = panels.get(sig["card"]["symbol"])
            if P is None:
                trades.append({"id": sig["card"]["id"], "symbol": sig["card"]["symbol"], "status": "error",
                               "note": "no daily data"})
                continue
            if P.sector_name not in sectors:
                sectors[P.sector_name] = {b.d: b.c for b in daily.load(P.sector_name, root)}
            trades.append(simulate(sig, P, signals.RISK, nifty, sectors[P.sector_name]))
        apply_limits(trades, sorted(nifty))
    prev = j.get("trades", {})
    for t in trades:
        old = prev.get(t["id"], {})
        if old.get("status") != t["status"]:
            j["events"].append({"t": now, "id": t["id"], "event": "status", "from": old.get("status"),
                                "to": t["status"], "note": t.get("note") or t.get("skip_reason") or t.get("reason")})
    j["trades"] = {t["id"]: t for t in trades}
    j.update(version=VERSION, updated=now, risk=signals.RISK)
    save(j, path)
    summary = {"version": VERSION, "updated": now, "risk": signals.RISK, "pause_sessions": PAUSE_SESSIONS,
               "summary": summarize(trades), "trades": sorted(trades, key=lambda t: t.get("signal_date", ""), reverse=True),
               "days": dict(sorted(j["days"].items())[-30:]), "events": j["events"][-50:],
               "notes": ["Paper trading only; no orders are placed.",
                         "Only BUY cards are traded; a strategy must reach 'candidate' in the walk-forward "
                         "validation before any card says BUY. None has yet, so the journal is empty.",
                         "Original cards are never edited; trade states are recomputed from them and the daily bars."]}
    (path.parent / "summary.json").write_text(json.dumps(summary), encoding="utf-8")
    log("paper: %d new signals, %d stored, %s" % (added, len(j["signals"]),
                                                  {k: summary["summary"][k] for k in ("closed", "open", "missed", "skipped")}))
    return summary


def main(argv: list[str]) -> int:
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
