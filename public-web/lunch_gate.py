"""Lunch-hour gate: shadow-track the calls the 12:00-13:00 block stops, lift the block for a setup only once
those shadow trades have proved themselves, and put it back if the real lunch calls then lose.

Shadow trades are replays scored with the same exits as real calls. They are never booked, never shown as
calls and never counted in the paper totals.
"""

from __future__ import annotations

import random
from datetime import datetime, time as dtime
from typing import Any

import index_signals as I

MIN_TRADES = 30  # shadow trades a setup needs before it can be judged
MIN_AVG_R = 0.3  # and their average must be at least this
CI_LEVEL = 0.05  # 5th percentile of the day-clustered bootstrap mean must be above 0
REBLOCK_AFTER = 20  # real lunch calls after opening that are judged ...
REBLOCK_BELOW_R = 0.0  # ... and the block returns if they average below this
SEED_SESSIONS = 55
DAILY_SESSIONS = 5
FINAL_AFTER = dtime(15, 35)
LABEL = {"reversal": "Reversal at level (grade A)", "flush": "Flush reversal (grade B)"}


def bootstrap_low(trades: list[dict[str, Any]], q: float = CI_LEVEL, reps: int = 2000, seed: int = 7) -> float | None:
    """q-quantile of the mean R when whole days are resampled (calls on one day are not independent)."""
    days: dict[str, list[float]] = {}
    for t in trades:
        days.setdefault(t["date"], []).append(t["R"])
    if len(days) < 2:
        return None
    groups = list(days.values())
    rng = random.Random(seed)
    means = []
    for _ in range(reps):
        pick = [groups[rng.randrange(len(groups))] for _ in groups]
        xs = [r for g in pick for r in g]
        means.append(sum(xs) / len(xs))
    means.sort()
    return round(means[int(q * reps)], 3)


def stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(trades)
    if not n:
        return {"n": 0, "avg_R": None, "ci_low": None, "first_half": None, "second_half": None, "stop_rate": None}
    ts = sorted(trades, key=lambda t: (t["date"], t["time"]))
    half = n // 2
    avg = lambda xs: round(sum(t["R"] for t in xs) / len(xs), 3) if xs else None  # noqa: E731
    return {"n": n, "avg_R": avg(ts), "ci_low": bootstrap_low(ts), "first_half": avg(ts[:half]),
            "second_half": avg(ts[half:]), "stop_rate": round(100 * sum(t["result"] == "stop" for t in ts) / n, 1)}


def passes(s: dict[str, Any]) -> tuple[bool, str]:
    if s["n"] < MIN_TRADES:
        return False, f"{s['n']} of {MIN_TRADES} shadow trades so far"
    fails = []
    if s["avg_R"] < MIN_AVG_R:
        fails.append(f"average {s['avg_R']:+.2f}R (need {MIN_AVG_R:+.1f}R+)")
    if s["ci_low"] is None or s["ci_low"] <= 0:
        fails.append(f"bootstrap low {s['ci_low']}R (need above 0)")
    if (s["first_half"] or 0) <= 0 or (s["second_half"] or 0) <= 0:
        fails.append(f"halves {s['first_half']:+.2f}R / {s['second_half']:+.2f}R (both must be positive)")
    return (not fails), ("; ".join(fails) if fails else
                         f"{s['n']} trades, {s['avg_R']:+.2f}R avg, bootstrap low {s['ci_low']:+.2f}R, both halves positive")


def real_lunch(trades: list[dict[str, Any]], setup: str, since: str) -> list[dict[str, Any]]:
    """Real (booked) closed paper calls of this setup in 12:00-13:00 since the block was lifted."""
    out = []
    for t in trades:
        hhmm = t["signal_time"][11:16]
        if (t.get("engine") == "index" and t["status"] == "closed" and t["date"] >= since
                and I.in_lunch(hhmm) and I.setup_of(t.get("setup")) == setup):
            out.append({"date": t["date"], "time": hhmm, "R": t["R"], "result": t.get("stage")})
    return out


def apply(gate: dict[str, Any] | None) -> None:
    """Make the engine follow the gate's current decisions."""
    I.LUNCH_OPEN.clear()
    I.LUNCH_OPEN.update(s for s, v in ((gate or {}).get("setups") or {}).items() if v.get("status") == "open")


def update(j: dict[str, Any], now: datetime, log: list[str], shadow_fn=None) -> dict[str, Any]:
    """Add the latest shadow trades (closed sessions only) and re-judge every setup."""
    shadow_fn = shadow_fn or I.lunch_shadow
    g = j.setdefault("lunch_gate", {"shadow": [], "setups": {}, "events": []})
    sessions = DAILY_SESSIONS if g.get("seeded") else SEED_SESSIONS
    today = now.date().isoformat()
    final_today = now.weekday() < 5 and now.time() >= FINAL_AFTER
    have = {t["key"] for t in g["shadow"]}
    added = 0
    for t in shadow_fn(sessions):
        if t["date"] > today or (t["date"] == today and not final_today):
            continue
        key = f"{t['index']}|{t['date']} {t['time']}|{t['direction']}"
        if key in have:
            continue
        g["shadow"].append({"key": key, "date": t["date"], "time": t["time"], "index": t["index"],
                            "setup": t["setup"], "pattern": t["pattern"], "direction": t["direction"],
                            "entry": t["entry"], "stop_loss": t["stop_loss"], "target": t["target"],
                            "result": t["result"], "R": t["R"], "exit_time": t.get("exit_time")})
        have.add(key)
        added += 1
    g["seeded"] = True
    g["shadow"].sort(key=lambda t: (t["date"], t["time"], t["index"]))
    if added:
        log.append(f"lunch shadow: +{added} trade(s)")
    for s in I.LUNCH_SETUPS:
        st = g["setups"].setdefault(s, {"status": "blocked", "count_from": "2000-01-01"})
        mine = [t for t in g["shadow"] if t["setup"] == s and t["date"] >= st["count_from"]]
        st["shadow"] = stats(mine)
        if st["status"] == "blocked":
            ok, why = passes(st["shadow"])
            st["why"] = why
            if ok:
                st.update(status="open", opened=today, why="lifted: " + why)
                g["events"].append({"at": now.strftime("%Y-%m-%d %H:%M"), "setup": s, "event": "block lifted",
                                    "detail": why})
                log.append(f"LUNCH BLOCK LIFTED for {LABEL[s]}: {why}")
        else:
            real = real_lunch(j.get("trades") or [], s, st["opened"])
            st["real"] = stats(real)
            if len(real) >= REBLOCK_AFTER and st["real"]["avg_R"] < REBLOCK_BELOW_R:
                why = (f"{len(real)} real lunch calls averaged {st['real']['avg_R']:+.2f}R "
                       f"(below {REBLOCK_BELOW_R:+.1f}R)")
                st.update(status="blocked", count_from=today, why="re-blocked: " + why + "; shadow count restarts",
                          shadow=stats([t for t in g["shadow"] if t["setup"] == s and t["date"] >= today]))
                g["events"].append({"at": now.strftime("%Y-%m-%d %H:%M"), "setup": s, "event": "block restored",
                                    "detail": why})
                log.append(f"LUNCH BLOCK RESTORED for {LABEL[s]}: {why}")
            else:
                st["why"] = (f"open since {st['opened']}; {len(real)} real lunch calls so far, judged after "
                             f"{REBLOCK_AFTER}")
    g["updated"] = now.strftime("%Y-%m-%d %H:%M")
    apply(g)
    return g


def summary(g: dict[str, Any] | None) -> dict[str, Any] | None:
    if not g:
        return None
    return {"updated": g.get("updated"), "setups": {s: dict(v, label=LABEL.get(s, s)) for s, v in g["setups"].items()},
            "events": g.get("events", [])[-10:], "shadow": g.get("shadow", [])[-60:][::-1],
            "rules": {"min_trades": MIN_TRADES, "min_avg_R": MIN_AVG_R, "reblock_after": REBLOCK_AFTER,
                      "reblock_below_R": REBLOCK_BELOW_R}}
