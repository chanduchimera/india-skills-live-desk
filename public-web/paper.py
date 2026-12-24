"""Paper-trading runner: books every strategy call as a 1-lot paper trade and keeps a daily journal.

Run every 5 minutes in market hours (GitHub Actions does this, see .github/workflows/paper.yml):
    python public-web/paper.py --journal path/to/journal.json

Each run:
  1. live scan of both strategies (index calls + expiry-day risk trades); new READY calls are bought
     at the live option premium (Groww) or the model estimate,
  2. every open paper trade is marked to market and closed on stop / target / 15:15,
  3. after the close, any call the runner missed (late schedule) is added from a replay of the session,
     so the journal always has every call the rules gave that day.
No broker orders are ever placed.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import date, datetime, time as dtime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))

import expiry_signals  # noqa: E402
import groww  # noqa: E402
import index_signals  # noqa: E402
import lunch_gate  # noqa: E402
import options  # noqa: E402
import tracker  # noqa: E402
from index_signals import IST, INDICES, r2  # noqa: E402

OPEN_FROM, SCAN_UNTIL, CLOSE_AFTER = dtime(9, 15), dtime(15, 20), dtime(15, 35)
BACKFILL_SESSIONS = 55
APPROX_DELTA = {"index": 0.55, "expiry": 0.45}


def _key(engine: str, index: str, signal_time: str, direction: str) -> str:
    return f"{engine}|{index}|{signal_time}|{direction}"


def _lot(name: str) -> int:
    try:
        lots = [c["lot"] for c in options._contracts(INDICES[name]["exchange"]) if c["index"] == name]
        return max(set(lots), key=lots.count) if lots else 1
    except Exception:  # noqa: BLE001
        return 1


def _from_call(c: dict[str, Any], engine: str, now: datetime) -> dict[str, Any]:
    o = c.get("option_plan") or {}
    sig = c.get("signal_time") or f"{now:%Y-%m-%d} {c.get('generated_at', f'{now:%H:%M}')}"
    t = {
        "key": _key(engine, c["index"], sig, c["direction"]),
        "id": c.get("id"), "source": "live", "engine": engine, "date": sig[:10], "signal_time": sig,
        "booked_at": now.strftime("%Y-%m-%d %H:%M"),
        "index": c["index"], "grade": c.get("grade"), "setup": c.get("pattern") or c.get("setup"),
        "direction": c["direction"], "side": c.get("option_type"),
        "entry": c["entry"], "stop_loss": c["stop_loss"], "target": c["target"], "risk_points": c["risk_points"],
        "lots": 1, "status": "open", "stage": "initial stop", "R": 0.0,
    }
    if engine == "index":
        t["rules"] = c.get("rules") or index_signals.RULES_VERSION
        t["breakeven_r"] = c.get("breakeven_r", index_signals.BREAKEVEN_AT_R)
    if o.get("ok"):
        t["option"] = {"contract": o["contract"], "instrument_key": o["instrument_key"], "strike": o["strike"],
                       "type": o["type"], "expiry_dt": o["expiry_dt"], "iv_pct": o["iv_pct"],
                       "lot_size": o["lot_size"], "premium_entry": o["premium_entry"],
                       "premium_sl": o["premium_sl"], "premium_target": o["premium_target"]}
        t["premium_entry"] = o["premium_entry"]
        t["premium_source"] = o.get("source_name") or o.get("source")
        t["lot_size"] = o["lot_size"]
    return t


def _book_new(j: dict[str, Any], now: datetime, log: list[str]) -> None:
    have = {t["key"] for t in j["trades"]}
    fetch = groww.ltp_fetcher()
    for engine, mod in (("index", index_signals), ("expiry", expiry_signals)):
        try:
            res = mod.generate(None, ltp_fetch=fetch)
        except Exception as e:  # noqa: BLE001
            log.append(f"{engine} scan failed: {e}")
            continue
        for c in res.get("ready") or []:
            t = _from_call(c, engine, now)
            if t["key"] in have:
                continue
            j["trades"].append(t)
            have.add(t["key"])
            log.append(f"BOOKED {engine} {t['index']} {t['side']} {t.get('option', {}).get('contract', '')} "
                       f"@ {t.get('premium_entry')} ({t['signal_time']})")


def _mark(j: dict[str, Any], now: datetime, log: list[str]) -> None:
    open_ = [t for t in j["trades"] if t["status"] == "open" and t["source"] == "live"]
    if not open_:
        return
    calls = [{"id": t["key"], "engine": t["engine"], "index": t["index"], "direction": t["direction"],
              "entry": t["entry"], "stop_loss": t["stop_loss"], "target": t["target"],
              "risk_points": t["risk_points"], "time": t["signal_time"], "option": t.get("option"),
              # trades booked before rules were versioned all moved the stop to entry at +1R
              **({"breakeven_r": t.get("breakeven_r", 1.0)} if t["engine"] == "index" else {})}
             for t in open_]
    res = tracker.track(calls, ltp_fetch=groww.ltp_fetcher())
    by = {r["id"]: r for r in res["calls"]}
    for t in open_:
        r = by.get(t["key"])
        if not r or r.get("status") in ("error", "waiting"):
            continue
        t["stage"], t["R"] = r["stage"], r["R"]
        t["index_now"] = r.get("index_now")
        t["premium_now"] = r.get("premium_now")
        for k in ("premium_low", "premium_high"):
            if r.get(k) is not None:
                t[k] = r[k]
        if r["status"] == "closed":
            t["status"] = "closed"
            t["exit_time"], t["exit_index"] = r.get("exit_time"), r.get("exit")
            t["premium_exit"] = r.get("premium_now")
            t["closed_at"] = now.strftime("%Y-%m-%d %H:%M")
            log.append(f"CLOSED {t['index']} {t['side']} {t['stage']} {t['R']}R")
        if t.get("premium_entry") is not None and t.get("premium_now") is not None:
            t["pnl"] = round((t["premium_now"] - t["premium_entry"]) * (t.get("lot_size") or 1) * t["lots"])
            t["pnl_basis"] = "premium"


def _replay_trades(sessions: int, now: datetime | None = None) -> list[dict[str, Any]]:
    now = now or datetime.now(IST)
    running_day = now.date().isoformat() if now.weekday() < 5 and now.time() < dtime(15, 15) else None
    out = []
    for engine, mod, kw in (("index", index_signals, {}), ("expiry", expiry_signals, {"all_days": False})):
        try:
            bt = mod.backtest(sessions, **kw)
        except Exception:  # noqa: BLE001
            continue
        for x in bt.get("trades") or []:
            if engine == "expiry" and not x.get("expiry_day"):
                continue
            direction = x.get("direction") or ("long" if x.get("side") == "CE" else "short")
            sig = f"{x['date']} {x['time']}"
            risk = x["sl_points"]
            lot = _lot(x["index"])
            est = round(x["R"] * risk * APPROX_DELTA[engine] * lot)
            out.append({
                "key": _key(engine, x["index"], sig, direction), "source": "replay", "engine": engine,
                "date": x["date"], "signal_time": sig, "index": x["index"],
                "grade": "Risk" if engine == "expiry" else ("B" if x.get("pattern") in ("Flush reversal", "Higher-low breakout",
                                                             "Lower-high breakdown") else "A"),
                "setup": x.get("pattern") or x.get("setup"), "direction": direction,
                "side": "CE" if direction == "long" else "PE",
                "entry": x["entry"], "stop_loss": x["stop_loss"], "target": x["target"], "risk_points": risk,
                "lots": 1, "lot_size": lot, "status": "closed", "stage": x["result"], "R": x["R"],
                "exit_time": x.get("exit_time"), "exit_index": x.get("exit"),
                "pnl": est, "pnl_basis": "estimate (index move x delta)",
            })
            if engine == "index":
                out[-1]["rules"] = index_signals.RULES_VERSION
            if x["result"] == "time exit" and x["date"] == running_day:
                out[-1].update(status="open", stage="running", exit_time=None)
            if x["date"] >= (now.date() - timedelta(days=REAL_PREMIUM_DAYS)).isoformat():
                _real_premiums(out[-1], engine, now)
    return out


REAL_PREMIUM_DAYS = 7  # older weekly contracts have expired and Upstox no longer serves their candles
_vix: dict[str, Any] = {}


def _real_premiums(t: dict[str, Any], engine: str, now: datetime) -> None:
    """Price a replayed trade with the option's real traded candles: contract picked at the signal time,
    entry = candle close then, exit = premium when the index rule closed it (or the latest candle)."""
    import option_prices

    sig = datetime.strptime(t["signal_time"], "%Y-%m-%d %H:%M").replace(tzinfo=IST)
    call = {"index": t["index"], "option_type": t["side"], "direction": t["direction"], "entry": t["entry"],
            "stop_loss": t["stop_loss"], "target": t["target"], "risk_points": t["risk_points"]}
    try:
        if "v" not in _vix:
            _vix["v"] = options.india_vix()
        kw = ({"same_day": True, "target_delta": expiry_signals.OTM_DELTA, "band": expiry_signals.DELTA_BAND}
              if engine == "expiry" else {})
        op = options.plan(call, sig, ltp_fetch=option_prices.fetcher(sig), vix=_vix["v"], **kw)
    except Exception:  # noqa: BLE001
        return
    if not op.get("ok") or op.get("source") != "live":
        return
    key = op["instrument_key"]
    if t["status"] == "open":
        p_out = option_prices.at(key, now)
        end = now
    else:
        hh, mm = (int(p) for p in t["exit_time"].split(":"))
        ex = sig.replace(hour=hh, minute=mm)
        p_out = option_prices.exit_premium(key, t["stage"], ex)
        end = ex + timedelta(minutes=5)
    seen = option_prices.path(key, sig, end)
    t["option"] = {"contract": op["contract"], "instrument_key": key, "strike": op["strike"], "type": op["type"],
                   "expiry_dt": op["expiry_dt"], "lot_size": op["lot_size"], "premium_entry": op["premium_entry"],
                   "premium_sl": op["premium_sl"], "premium_target": op["premium_target"]}
    t["premium_entry"] = op["premium_entry"]
    t["premium_source"] = option_prices.SOURCE_NAME
    t["lot_size"] = op["lot_size"]
    if seen:
        t["premium_low"], t["premium_high"] = seen["low"], seen["high"]
    if p_out is not None:
        t["premium_now" if t["status"] == "open" else "premium_exit"] = p_out
        t["pnl"] = round((p_out - op["premium_entry"]) * op["lot_size"] * t["lots"])
        t["pnl_basis"] = "premium (real option candles)"


def _backfill(j: dict[str, Any], sessions: int, log: list[str], only_day: date | None = None) -> None:
    have = {t["key"] for t in j["trades"]}
    added = 0
    for t in _replay_trades(sessions):
        if t["status"] == "open":
            continue
        if only_day and t["date"] != only_day.isoformat():
            continue
        if t["key"] in have:
            continue
        j["trades"].append(t)
        have.add(t["key"])
        added += 1
    if added:
        log.append(f"replay added {added} trade(s)" + (f" for {only_day}" if only_day else ""))


def summarise_days(trades: list[dict[str, Any]]) -> list[dict[str, Any]]:
    days: dict[str, list[dict[str, Any]]] = {}
    for t in trades:
        days.setdefault(t["date"], []).append(t)
    out = []
    for d in sorted(days, reverse=True):
        ts = days[d]
        closed = [t for t in ts if t["status"] == "closed"]
        out.append({
            "date": d, "calls": len(ts), "open": len(ts) - len(closed),
            "targets": sum(1 for t in closed if t["stage"] == "target"),
            "stops": sum(1 for t in closed if t["stage"] == "stop"),
            "won": sum(1 for t in closed if t["R"] > 0.05),
            "R": r2(sum(t["R"] for t in ts)),
            "pnl": round(sum(t.get("pnl") or 0 for t in ts)),
            "live": sum(1 for t in ts if t["source"] == "live"),
        })
    return out


def stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    closed = [t for t in trades if t["status"] == "closed"]
    won = [t for t in closed if t["R"] > 0.05]
    out = {"trades": len(trades), "closed": len(closed), "open": len(trades) - len(closed),
           "win_rate": round(len(won) / len(closed) * 100, 1) if closed else None,
           "target_rate": round(sum(1 for t in closed if t["stage"] == "target") / len(closed) * 100, 1)
           if closed else None,
           "avg_R": r2(sum(t["R"] for t in closed) / len(closed)) if closed else None,
           "total_R": r2(sum(t["R"] for t in closed)),
           "pnl": round(sum(t.get("pnl") or 0 for t in trades))}
    for eng in ("index", "expiry"):
        sub = [t for t in closed if t["engine"] == eng]
        out[eng] = {"closed": len(sub), "avg_R": r2(sum(t["R"] for t in sub) / len(sub)) if sub else None,
                    "win_rate": round(sum(1 for t in sub if t["R"] > 0.05) / len(sub) * 100, 1) if sub else None}
    by_rules: dict[str, list[dict[str, Any]]] = {}
    for t in closed:
        if t["engine"] == "index":
            by_rules.setdefault(t.get("rules") or index_signals.V1_RULES, []).append(t)
    out["index_by_rules"] = [{"rules": k, "closed": len(v), "avg_R": r2(sum(t["R"] for t in v) / len(v)),
                              "win_rate": round(sum(1 for t in v if t["R"] > 0.05) / len(v) * 100, 1)}
                             for k, v in sorted(by_rules.items())]
    return out


def _swing(j: dict[str, Any], now: datetime, log: list[str]) -> None:
    """Equity + commodity swing trades: the daily rules are deterministic, so the journal is the rule
    output on real closes, marked 'paper' from the day the segment went live."""
    import swing_signals

    go_live = j.get("swing_go_live") or now.date().isoformat()
    try:
        res = swing_signals.paper_trades(go_live, (now.date() - timedelta(days=365)).isoformat())
    except Exception as e:  # noqa: BLE001
        log.append(f"swing update failed: {e}")
        return
    old = {t["key"]: t for t in (j.get("swing") or {}).get("trades", [])}
    if not old:
        log.append(f"swing journal started: {len(res['trades'])} trades from the last 12 months")
    for t in res["trades"] if old else []:
        prev = old.get(t["key"])
        if not prev:
            log.append(f"SWING {t['segment']} {t['side']} {t['symbol']} @ {t['entry']} ({t['signal_date']})")
        elif prev.get("status") != t["status"]:
            log.append(f"SWING CLOSED {t['symbol']} {t.get('reason')} {t.get('ret_pct')}%")
    rules = swing_signals.RULES_VERSION["equity"]
    if j.get("swing_rules", "v1") != rules:
        prev = ((j.get("swing") or {}).get("stats") or {}).get("equity")
        if prev:
            j.setdefault("swing_archive", []).append({
                "rules": j.get("swing_rules") or "v1: Nifty above 200-day average only, 3 ATR stop, no position cap",
                "until": now.date().isoformat(), "equity": prev})
        log.append(f"swing equity rules changed to {rules}; trades recomputed under the new rules")
        j["swing_rules"] = rules
    j["swing_go_live"] = go_live
    j["swing"] = {"date": now.date().isoformat(), "updated": now.strftime("%Y-%m-%d %H:%M IST"), **res}


def run(path: Path, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(IST)
    j = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {"version": 1, "trades": [], "runs": []}
    log: list[str] = []
    lunch_gate.apply(j.get("lunch_gate"))
    if not j.get("backfilled"):
        _backfill(j, BACKFILL_SESSIONS, log)
        j["backfilled"] = now.strftime("%Y-%m-%d %H:%M")
    weekday = now.weekday() < 5
    if weekday and OPEN_FROM <= now.time() <= SCAN_UNTIL:
        _book_new(j, now, log)
    if weekday and now.time() >= OPEN_FROM:
        _mark(j, now, log)
    if weekday and now.time() >= CLOSE_AFTER and j.get("reconciled") != now.date().isoformat():
        _backfill(j, 5, log)
        j["reconciled"] = now.date().isoformat()
    if not (j.get("lunch_gate") or {}).get("seeded") or (
            weekday and now.time() >= CLOSE_AFTER and j.get("lunch_gate_day") != now.date().isoformat()):
        try:
            lunch_gate.update(j, now, log)
            if weekday and now.time() >= CLOSE_AFTER:
                j["lunch_gate_day"] = now.date().isoformat()
        except Exception as e:  # noqa: BLE001
            log.append(f"lunch gate update failed: {e}")
    cutoff = (now.date() - timedelta(days=REAL_PREMIUM_DAYS)).isoformat()
    for t in j["trades"]:
        if t["source"] == "replay" and t["status"] == "closed" and t["date"] >= cutoff and "priced" not in t:
            _real_premiums(t, t["engine"], now)
            t["priced"] = now.strftime("%Y-%m-%d %H:%M")
    import swing_signals

    stale_rules = j.get("swing_rules", "v1") != swing_signals.RULES_VERSION["equity"]
    if stale_rules or ((now.time() >= CLOSE_AFTER or not j.get("swing"))
                       and (j.get("swing") or {}).get("date") != now.date().isoformat()):
        _swing(j, now, log)
    j["trades"].sort(key=lambda t: (t["signal_time"], t["index"]))
    j["updated"] = now.strftime("%Y-%m-%d %H:%M IST")
    j["runs"] = ([{"at": j["updated"], "log": log or ["no change"]}] + j.get("runs", []))[:30]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(j, indent=1), encoding="utf-8")
    return {"updated": j["updated"], "log": log, "trades": len(j["trades"])}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--journal", default="paper-data/journal.json")
    ap.add_argument("--at", help="pretend time 'YYYY-MM-DD HH:MM' (testing)")
    a = ap.parse_args()
    now = datetime.strptime(a.at, "%Y-%m-%d %H:%M").replace(tzinfo=IST) if a.at else None
    print(json.dumps(run(Path(a.journal), now), indent=1))


if __name__ == "__main__":
    main()
