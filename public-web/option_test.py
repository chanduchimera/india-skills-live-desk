"""Option Testing: order-block retest signals on NIFTY, BANKNIFTY and SENSEX.

The signal rules follow the defaults that were written down for this test:
displacement body at least 2x the previous 20-bar average body, the last
opposite candle in the 3 bars before that push, a retest within 20 bars, and
a confirmation close two bars after the retest. ADX is off.

The pasted script ended before its entry and exit management. Those parts
are fixed here before the run and are not taken from later results:
entry at the confirmation close, stop at the extreme tracked from the
retest, full exit at the stop or at 3R, square-off at 15:15, no overnight
hold, one open trade per index. Partial exits at 1R and 2R are counted
only as "price reached", because that management code was not in the paste.

Results are index points. Option rupee profit is not estimated.
Education and paper research only. No orders are placed.
"""

from __future__ import annotations

from datetime import datetime, time as dtime
from typing import Any

from index_signals import BAR_SOURCE, INDICES, IST, Bar, fetch_bars

VERSION = "option-test-ob-retest-v1 2026-12-26"
DISP_MULT = 2.0
AVG_LEN = 20
OB_LOOK = 3
MAX_AGE = 20
TARGET_R = 3.0
EXIT_BY = dtime(15, 15)
SESSIONS = 55

RULES = [
    "Chart: 5-minute index candles. The pasted script did not name a timeframe.",
    "Displacement: candle body at least 2.0 times the average body of the previous 20 candles. A green candle starts a bullish search; a red candle starts a bearish search.",
    "Order block: the last opposite candle in the 3 candles before the displacement. The zone is that candle's high and low.",
    "Retest: within 20 bars, a bullish zone is touched when the low reaches the zone high; a bearish zone when the high reaches the zone low. A close through the far side cancels the zone.",
    "Confirmation: the retest bar is not the signal. The next bar only waits. Two bars after the retest, a long needs a close above the retest high; a short needs a close below the retest low.",
    "Stop: the lowest low since the retest for a long, or the highest high since the retest for a short. ADX filter is off.",
    "Entry, because the paste ended before the entry code: the confirmation bar's close. A long buys a call; a short buys a put. The score below is the index move, not the option premium.",
    "Exit, fixed before this run because the paste did not include exit management: full position at the stop, or at 3R, or at the 15:15 square-off. A bar that touches both stop and target counts as the stop. No overnight hold. One open trade per index.",
    "1R and 2R are reported only as reached or not. They are not booked as partial profit.",
]


def _avg_prev(bodies: list[float], i: int) -> float | None:
    if i < AVG_LEN:
        return None
    window = bodies[i - AVG_LEN:i]
    return sum(window) / AVG_LEN


def _opposite(bars: list[Bar], i: int, bull: bool) -> int | None:
    start = max(0, i - OB_LOOK)
    for j in range(i - 1, start - 1, -1):
        if bull and bars[j].red:
            return j
        if not bull and bars[j].green:
            return j
    return None


def signals(bars: list[Bar]) -> list[dict[str, Any]]:
    """Confirmed order-block retest signals, using only bars closed by that bar."""
    bodies = [b.body for b in bars]
    zones: list[dict[str, Any]] = []
    used_ob: set[tuple[int, bool]] = set()
    out: list[dict[str, Any]] = []
    for i, bar in enumerate(bars):
        raw_long = raw_short = None
        kept: list[dict[str, Any]] = []
        for z in zones:
            broke = bar.c < z["bot"] if z["bull"] else bar.c > z["top"]
            if z["step"] == 0:
                touch = bar.l <= z["top"] if z["bull"] else bar.h >= z["bot"]
                age = i - z["born"]
                if touch and age <= MAX_AGE:
                    z["tap"] = i
                    z["step"] = 1
                    z["tap_hi"] = bar.h
                    z["tap_lo"] = bar.l
                    z["ext"] = min(z["bot"], bar.l) if z["bull"] else max(z["top"], bar.h)
                    if not broke:
                        kept.append(z)
                elif age < MAX_AGE:
                    kept.append(z)
            else:
                z["ext"] = min(z["ext"], bar.l) if z["bull"] else max(z["ext"], bar.h)
                if i - z["tap"] == 1:
                    if not broke:
                        z["step"] = 2
                        kept.append(z)
                elif z["bull"] and bar.c > z["tap_hi"] and raw_long is None:
                    raw_long = z
                elif (not z["bull"]) and bar.c < z["tap_lo"] and raw_short is None:
                    raw_short = z
        zones = kept
        avg = _avg_prev(bodies, i)
        if avg and avg > 0 and bar.body >= DISP_MULT * avg and (bar.green or bar.red):
            bull = bar.green
            ob = _opposite(bars, i, bull)
            if ob is not None and (ob, bull) not in used_ob:
                used_ob.add((ob, bull))
                zones.append({
                    "bull": bull, "top": bars[ob].h, "bot": bars[ob].l,
                    "born": i, "ob": ob, "step": 0, "tap": None,
                    "tap_hi": None, "tap_lo": None, "ext": None,
                })
        for z, direction in ((raw_long, "long"), (raw_short, "short")):
            if not z:
                continue
            entry = bar.c
            stop = z["ext"]
            risk = (entry - stop) if direction == "long" else (stop - entry)
            if risk <= 0:
                continue
            out.append({
                "i": i, "direction": direction, "entry": entry, "stop": stop,
                "risk": risk, "zone_top": z["top"], "zone_bot": z["bot"],
                "ob_i": z["ob"], "tap_i": z["tap"],
            })
    return out


def _score(bars: list[Bar], sig: dict[str, Any]) -> dict[str, Any] | None:
    long = sig["direction"] == "long"
    entry, stop, risk = sig["entry"], sig["stop"], sig["risk"]
    target = entry + TARGET_R * risk if long else entry - TARGET_R * risk
    day = bars[sig["i"]].t.date()
    reached = 0.0
    exit_px = None
    exit_time = None
    result = None
    for bar in bars[sig["i"] + 1:]:
        if bar.t.date() != day or bar.t.time() >= EXIT_BY:
            break
        hit_sl = bar.l <= stop if long else bar.h >= stop
        hit_tg = bar.h >= target if long else bar.l <= target
        fav = ((bar.h - entry) if long else (entry - bar.l)) / risk
        if fav > reached:
            reached = fav
        if hit_sl:
            exit_px, result, exit_time = stop, "stop", bar.t
            break
        if hit_tg:
            exit_px, result, exit_time = target, "target", bar.t
            reached = max(reached, TARGET_R)
            break
    if result is None:
        same = [b for b in bars[sig["i"] + 1:] if b.t.date() == day and b.t.time() < EXIT_BY]
        if not same:
            return None
        exit_px = same[-1].c
        exit_time = same[-1].end
        result = "time exit"
        fav = ((max(b.h for b in same) - entry) if long else (entry - min(b.l for b in same))) / risk
        reached = max(reached, fav)
    points = (exit_px - entry) if long else (entry - exit_px)
    return {
        "result": result,
        "exit": round(exit_px, 2),
        "exit_time": exit_time.strftime("%H:%M"),
        "points": round(points, 2),
        "R": round(points / risk, 2),
        "reached_1r": reached >= 1.0,
        "reached_2r": reached >= 2.0,
        "reached_3r": reached >= 3.0 or result == "target",
        "target": round(target, 2),
    }


def _closed(bars: list[Bar], now: datetime) -> list[Bar]:
    return [b for b in bars if b.end <= now]


def run(sessions: int = SESSIONS) -> dict[str, Any]:
    sessions = max(1, min(int(sessions), SESSIONS))
    now = datetime.now(IST)
    trades: list[dict[str, Any]] = []
    errors: list[str] = []
    sources: dict[str, str] = {}
    windows: dict[str, dict[str, str]] = {}
    for name, cfg in INDICES.items():
        try:
            bars = _closed(fetch_bars(cfg["yahoo"], "60d"), now)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{name}: {e}")
            continue
        sources[name] = BAR_SOURCE.get(cfg["yahoo"], "unknown")
        days = sorted({b.t.date() for b in bars})
        if len(days) < 2:
            errors.append(f"{name}: not enough sessions")
            continue
        use = set(days[-sessions:])
        windows[name] = {"from": days[-sessions].isoformat() if len(days) >= sessions else days[0].isoformat(),
                         "to": days[-1].isoformat(), "sessions": min(sessions, len(days))}
        busy_until = -1
        for sig in signals(bars):
            bar = bars[sig["i"]]
            if bar.t.date() not in use or bar.end.time() > EXIT_BY or sig["i"] <= busy_until:
                continue
            scored = _score(bars, sig)
            if not scored:
                continue
            # stay flat until the exit bar has closed
            exit_i = sig["i"]
            for j in range(sig["i"] + 1, len(bars)):
                if bars[j].t.date() != bar.t.date():
                    break
                exit_i = j
                if bars[j].t.strftime("%H:%M") == scored["exit_time"] or bars[j].end.strftime("%H:%M") == scored["exit_time"]:
                    break
            busy_until = exit_i
            trades.append({
                "date": bar.t.date().isoformat(),
                "time": bar.end.strftime("%H:%M"),
                "index": name,
                "direction": sig["direction"],
                "option": "CE" if sig["direction"] == "long" else "PE",
                "entry": round(sig["entry"], 2),
                "stop": round(sig["stop"], 2),
                "target": scored["target"],
                "risk_points": round(sig["risk"], 2),
                "result": scored["result"],
                "exit": scored["exit"],
                "exit_time": scored["exit_time"],
                "points": scored["points"],
                "R": scored["R"],
                "reached_1r": scored["reached_1r"],
                "reached_2r": scored["reached_2r"],
                "reached_3r": scored["reached_3r"],
            })
    trades.sort(key=lambda t: (t["date"], t["time"], t["index"]))
    return {
        "ok": True,
        "version": VERSION,
        "sessions": sessions,
        "rules": RULES,
        "windows": windows,
        "sources": sources,
        "summary": _summary(trades),
        "by_index": {name: _summary([t for t in trades if t["index"] == name]) for name in INDICES},
        "trades": trades,
        "errors": errors,
        "option_pnl": "unavailable",
        "note": "Index points only, before brokerage and taxes. Points from Nifty, Bank Nifty and Sensex are not added together, because one point is not the same move on each index. Option premium profit and loss is unavailable: expired contracts are not priced here, and no premium was estimated. A long is a call and a short is a put only as the side this signal would buy. This is a research test, not a call.",
    }


def _summary(trades: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(trades)
    wins = [t for t in trades if t["points"] > 0]
    losses = [t for t in trades if t["points"] < 0]
    flat = [t for t in trades if t["points"] == 0]
    profit = round(sum(t["points"] for t in wins), 2)
    loss = round(sum(-t["points"] for t in losses), 2)
    return {
        "trades": n,
        "profit_trades": len(wins),
        "loss_trades": len(losses),
        "flat_trades": len(flat),
        "target_hit": sum(1 for t in trades if t["result"] == "target"),
        "stop_hit": sum(1 for t in trades if t["result"] == "stop"),
        "time_exit": sum(1 for t in trades if t["result"] == "time exit"),
        "profit_points": profit,
        "loss_points": loss,
        "net_points": round(profit - loss, 2),
        "avg_points": round((profit - loss) / n, 2) if n else None,
        "reached_1r": sum(1 for t in trades if t["reached_1r"]),
        "reached_2r": sum(1 for t in trades if t["reached_2r"]),
        "reached_3r": sum(1 for t in trades if t["reached_3r"]),
        "calls": sum(1 for t in trades if t["option"] == "CE"),
        "puts": sum(1 for t in trades if t["option"] == "PE"),
    }
