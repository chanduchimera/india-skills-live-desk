"""Intraday paper runner: books calls from ACTIVE strategies and follows them through the session.

Run every 5 minutes in market hours by the paper-trader GitHub Action, which keeps the journal on the
paper-data branch (the Render server has no persistent disk):
    cd public-web && python -m intraday.journal --journal ../pd/intraday.json

Each run: (1) the active strategies (learning state, else the Phase 4 summary) minus settings this journal has
demoted; (2) between 09:30 and 14:35 each active stock's latest closed bar is checked and new calls pass the
caps; (3) every open call of today is updated from today's bars (monitor.py); (4) the decay rule runs on all
closed calls. With no validated strategy the journal only records that nothing was active. No orders."""

from __future__ import annotations

import argparse
import copy
import datetime as _dt
import json
import sys
from pathlib import Path

from . import backtest as bt, catalysts, learning, monitor, service, signals, store, universe
from .bars import Bar, by_day, minute_of_session

HISTORY_DAYS = 100
SCAN_FROM, SCAN_UNTIL, FINAL_AFTER = _dt.time(9, 30), _dt.time(14, 35), _dt.time(15, 35)
NIFTY = "NIFTY50"


def active_strategies() -> dict[str, dict]:
    st = service._research_file("state.json", "learning")
    if st:
        return learning.active(st)
    summ = service._research_file("_summary.json", "strategies") or {}
    pooled = service._research_file("_pooled.json", "strategies")
    return learning.active(learning.sync({"current": {}, "history": []}, summ, pooled))


def history(sym: str, key: str, today: _dt.date) -> list[Bar]:
    """Completed sessions before today: the local bar store if it covers them, else Upstox month files."""
    first = today - _dt.timedelta(days=HISTORY_DAYS)
    bars = store.load(sym, first, today - _dt.timedelta(days=1))
    if len(by_day(bars)) >= 40:
        return bars
    out: list[Bar] = []
    for y, m in store.months((first.year, first.month), (today.year, today.month)):
        out += [b for b in store.fetch_month(key, y, m, today) if first <= b.t.date() < today]
    return out


def closed_today(bars: list[Bar], now: _dt.datetime) -> list[Bar]:
    """Today's session bars (09:15-15:25 starts; the feed also has post-close bars) that have closed by `now`."""
    return [b for b in bars if b.t.date() == now.date() and 0 <= minute_of_session(b.t) < 375
            and b.t + _dt.timedelta(minutes=5) <= now]


def run(path: Path, now: _dt.datetime | None = None, fetch_today=store.fetch_today, get_history=history,
        strategies: dict[str, dict] | None = None) -> dict:
    now = now or store.ist_now()
    today = now.date()
    try:
        journal = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        journal = {"calls": [], "runs": [], "demoted": {}}
    journal.setdefault("demoted", {})
    meta = {s["symbol"]: s for s in universe.stocks()}
    keys = universe.instruments(live={})
    act = strategies if strategies is not None else active_strategies()
    act = {s: v for s, v in act.items() if journal["demoted"].get(s, {}).get("key") != v["key"]}
    run_log = {"t": now.strftime("%Y-%m-%d %H:%M"), "active": len(act), "new": [], "rejected": []}
    todays = [c for c in journal["calls"] if c.get("date") == today.isoformat()]
    bars_today: dict[str, list[Bar]] = {}

    def today_bars(sym: str) -> list[Bar]:
        if sym not in bars_today:
            try:
                bars_today[sym] = closed_today(fetch_today(keys.get(sym, sym)), now)
            except Exception as e:  # noqa: BLE001
                bars_today[sym] = []
                run_log.setdefault("errors", []).append("%s: %s" % (sym, e))
        return bars_today[sym]

    if today.weekday() < 5 and SCAN_FROM <= now.time() <= SCAN_UNTIL and act:
        cands, returns = [], {}
        for sym, v in act.items():
            try:
                hist = get_history(sym, keys.get(sym, sym), today)
                sess = by_day(hist + today_bars(sym))
                sess = {d: b for d, b in sess.items() if d == today or len(b) >= 40}
                ev = catalysts.event_sessions(catalysts.load(sym), sorted(sess))
                base = bt.Base(sess, ev)
                returns[sym] = signals.daily_returns(base)
                sig = signals.check(base, v["key"], now)
            except Exception as e:  # noqa: BLE001
                run_log.setdefault("errors", []).append("%s: %s" % (sym, e))
                continue
            if sig:
                c = signals.card(sym, meta.get(sym, {}), v, sig)
                if not any(x["id"] == c["id"] for x in todays):
                    cands.append(c)
        ok, rej = signals.apply_caps(cands, todays, returns)
        journal["calls"] += ok
        todays += ok
        run_log["new"] = [c["id"] for c in ok]
        run_log["rejected"] = [{"id": c["id"], "why": c["rejected"]} for c in rej]

    nifty = None
    for c in todays:
        if c.get("status") not in ("pending", "open"):
            continue
        bars = today_bars(c["symbol"])
        if nifty is None:
            nifty = today_bars(NIFTY)
        ev = catalysts.event_sessions(catalysts.load(c["symbol"]), [today]).get(today)
        st = monitor.track(c, bars, nifty, ev)
        if st["status"] == "pending" and now.time() >= FINAL_AFTER:
            st = {"status": "missed", "note": "no entry bar by the close"}
        c.update(st)

    state = {"current": {s: copy.deepcopy(dict(v, status="ACTIVE")) for s, v in act.items()}, "history": []}
    for sym in learning.decay(state, journal["calls"]):
        journal["demoted"][sym] = {"key": state["current"][sym]["key"], "at": run_log["t"],
                                   "paper": state["current"][sym]["paper"]}
    journal["paper_by_stock"] = {s: v.get("paper") for s, v in state["current"].items()}
    journal["active"] = {s: {k: v[k] for k in ("key", "version", "source", "validation") if k in v} for s, v in act.items()}
    journal["updated"] = run_log["t"]
    journal["runs"] = (journal.get("runs", []) + [run_log])[-60:]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(journal, indent=1, default=str), encoding="utf-8")
    return journal


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--journal", default=str(store.HERE.parent / "workspace" / "intraday" / "journal.json"))
    a = ap.parse_args(argv)
    j = run(Path(a.journal))
    r = j["runs"][-1]
    print("%s active=%d new=%d rejected=%d calls today=%d" % (r["t"], r["active"], len(r["new"]), len(r["rejected"]),
                                                              sum(1 for c in j["calls"] if c.get("date") == r["t"][:10])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
