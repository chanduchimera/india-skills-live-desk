"""Phase 7: follow every paper call through the session and say why the losing ones failed.

A call fills at the OPEN of its entry bar (the 5-minute bar starting when the signal bar closed), exactly as
in the backtest: the risk is measured from that fill to the strategy's structural stop, with the same bounds.
If the open has already gone through the stop, or the gap leaves the stop wider than the backtest allows, the
call is MISSED (the backtest would not have traded it either). After the fill the position is managed by the
backtest's own exit logic (backtest.walk), so paper results and backtests are comparable trade for trade.

Failure classes for closed trades that lost money after costs (first that applies):
  gap_through_stop     a bar opened beyond the stop, filled worse than the stop
  costs                made money before costs, lost after them
  gave_back            was at least +1 R in favour, then lost
  no_follow_through    stopped out without ever reaching +0.3 R
  stopped_mid_move     stopped out after +0.3 to +1 R in favour
  time_exit_no_move    still open at 15:10 without reaching the target or stop
Contributing tags: market_against (NIFTY 50 moved over 0.3 % against the trade while it was open),
event_day (results or announcement day), late_entry (entry at 14:00 or later), slippage (fill more than
10 bps worse than the signal close)."""

from __future__ import annotations

import datetime as _dt

from . import backtest as bt, config, costs
from .bars import Bar, minute_of_session

MARKET_AGAINST_PCT = 0.3
LATE = _dt.time(14, 0)
SLIP_BPS = 10.0


def _t(s: str) -> _dt.datetime:
    return _dt.datetime.strptime(s, "%Y-%m-%d %H:%M")


def track(call: dict, bars: list[Bar], nifty: list[Bar] | None = None, events: set | None = None) -> dict:
    """The call's state given today's closed 5-minute bars of the stock (and of NIFTY 50 for the tags)."""
    side = 1 if call["side"] == "LONG" else -1
    t0 = _t(call["entry_t"])
    e = next((j for j, b in enumerate(bars) if b.t == t0), None)
    if e is None:
        late = bars and bars[-1].t > t0
        return {"status": "missed" if late else "pending",
                "note": "no bar at the entry time" if late else "waiting for the entry bar"}
    fill = bars[e].o
    atr, bv = call["atr15"], call.get("bar_value")
    floor = max(bt.STOP_MIN_ATR * atr, bt.COST_FLOOR * costs.cost_pct(fill, bv) / 100 * fill)
    risk = side * (fill - call["structural_stop"])
    if risk <= 0:
        return {"status": "missed", "fill": fill, "note": "opened beyond the stop"}
    if risk > max(bt.STOP_MAX_ATR * atr, floor):
        return {"status": "missed", "fill": fill, "note": "the gap left the stop wider than the strategy allows"}
    risk = max(risk, floor)
    flat = next((j for j, b in enumerate(bars) if b.t.time() >= config.FLAT_BY), len(bars) + 10_000)
    w = bt.walk(bars, e, flat, side, fill, risk, call["exit_rule"], atr)
    slip = side * (fill - call["ref_price"]) / call["ref_price"] * 1e4
    out = {"fill": round(fill, 2), "risk_per_share": round(risk, 4), "stop_now": round(w["stop"], 2),
           "target": round(w["target"], 2) if w["target"] else None, "fill_vs_signal_bps": round(slip, 1),
           "mfe_r": round(w["mfe"] / risk, 3), "mae_r": round(w["mae"] / risk, 3)}
    if w["reason"] == "open":
        last = bars[-1].c
        return dict(out, status="open", last=round(last, 2), open_r=round(side * (last - fill) / risk, 3),
                    as_of=(bars[-1].t + _dt.timedelta(minutes=5)).strftime("%H:%M"))
    j, px = w["j"], w["exit"]
    es = costs.slippage_bps(bv, minute_of_session(bars[e].t))
    xs = costs.slippage_bps(bv, minute_of_session(bars[j].t), stop=w["reason"] == "stop")
    qty = costs.quantity(fill)
    rt = costs.round_trip("BUY" if side > 0 else "SELL", fill, px, qty, es, xs)
    out.update(status="closed", exit=round(px, 2), exit_t=bars[j].t.strftime("%H:%M"), reason=w["reason"],
               gross_r=round(side * (px - fill) / risk, 3), net=round(rt["net"], 2), net_r=round(rt["net"] / (risk * qty), 3),
               qty=qty)
    nmove = None
    if nifty:
        seg = [b for b in nifty if bars[e].t <= b.t <= bars[j].t]
        if seg:
            nmove = (seg[-1].c / seg[0].o - 1) * 100
    out["nifty_move_pct"] = None if nmove is None else round(nmove, 3)
    if out["net_r"] <= 0:
        out["failure"], out["tags"] = classify(out, side, w["stop"], bars[e].t, nmove, bool(events))
    return out


def classify(t: dict, side: int, stop: float, entry_t: _dt.datetime, nifty_move: float | None,
             event_day: bool) -> tuple[str, list[str]]:
    if t["reason"] == "stop" and side * (t["exit"] - stop) < -1e-9:
        cls = "gap_through_stop"
    elif t["gross_r"] > 0:
        cls = "costs"
    elif t["mfe_r"] >= 1.0:
        cls = "gave_back"
    elif t["reason"] == "stop" and t["mfe_r"] < 0.3:
        cls = "no_follow_through"
    elif t["reason"] == "stop":
        cls = "stopped_mid_move"
    else:
        cls = "time_exit_no_move"
    tags = []
    if nifty_move is not None and side * nifty_move < -MARKET_AGAINST_PCT:
        tags.append("market_against")
    if event_day:
        tags.append("event_day")
    if entry_t.time() >= LATE:
        tags.append("late_entry")
    if t.get("fill_vs_signal_bps", 0) < -SLIP_BPS:
        tags.append("slippage")
    return cls, tags


def failure_summary(calls: list[dict]) -> dict:
    """Counts over every closed call: results, exit reasons, failure classes and tags."""
    closed = [c for c in calls if c.get("status") == "closed"]
    losers = [c for c in closed if c.get("failure")]
    count = lambda xs: dict(sorted(((k, xs.count(k)) for k in set(xs)), key=lambda kv: -kv[1]))  # noqa: E731
    n = len(closed)
    return {"calls": len(calls), "closed": n, "missed": sum(1 for c in calls if c.get("status") == "missed"),
            "open": sum(1 for c in calls if c.get("status") in ("open", "pending")),
            "wins": n - len(losers), "expectancy_r": round(sum(c["net_r"] for c in closed) / n, 3) if n else None,
            "net_rupees": round(sum(c["net"] for c in closed), 2),
            "exits": count([c["reason"] for c in closed]), "failures": count([c["failure"] for c in losers]),
            "tags": count([g for c in losers for g in c.get("tags", [])])}
