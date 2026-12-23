"""Phase 6: paper calls, only from a strategy that is currently ACTIVE for the stock (validated in Phase 4 and
not demoted since, see learning.py). No validated strategy -> no call; nothing here invents a setup.

The live check is the backtest's rule, run on the latest CLOSED bar of the strategy's timeframe: the same
strategy function, the same session context, the same stop bounds (0.5-2 x 15-minute ATR, never closer than
4 round-trip costs). The call's entry is the open of the next 5-minute bar, as in the backtest; the price
shown is the signal bar's close, for reference. Caps: at most MAX_CALLS_DAY calls a day, MAX_PER_SECTOR per
sector, none whose stock moved with an already open call's stock (60-session daily return correlation above
MAX_CORR), one open call per stock and at most bt.MAX_PER_DAY a day per stock. Paper only: no order is placed."""

from __future__ import annotations

import datetime as _dt
import json
import math

from . import backtest as bt, costs, strategies as S

MAX_CALLS_DAY = 5
MAX_PER_SECTOR = 2
MAX_CORR = 0.7
CORR_SESSIONS = 60
FRESH_MINUTES = 10       # a signal bar that closed longer ago than this is too old to call


def parse_key(key: str) -> dict:
    name, params, tf, side, exit_ = key.split("|")
    return {"strategy": name, "params": json.loads(params), "timeframe": int(tf), "side": 1 if side == "LONG" else -1,
            "exit": exit_}


def key_of(desc: dict) -> str:
    """A described configuration (discovery.describe) back to its key."""
    return "%s|%s|%d|%s|%s" % (desc["strategy"], json.dumps(desc["params"], sort_keys=True), desc["timeframe"],
                               desc["side"], desc["exit"])


def check(base: bt.Base, key: str, now: _dt.datetime, frame: bt.Frame | None = None) -> dict | None:
    """The strategy's signal on the latest closed bar of today's session, or None. `base` holds the history
    sessions plus today's bars that closed by `now`."""
    k = parse_key(key)
    if not base.days or base.days[-1] != now.date():
        return None
    f = frame or bt.Frame(base, k["timeframe"])
    day = len(base.days) - 1
    closed = [i for i in range(len(f.c)) if f.day[i] == day
              and _dt.datetime.combine(now.date(), _dt.time(9, 15)) + _dt.timedelta(minutes=f.end_min[i]) <= now]
    if not closed:
        return None
    i = closed[-1]
    end = _dt.datetime.combine(now.date(), _dt.time(9, 15)) + _dt.timedelta(minutes=f.end_min[i])
    if (now - end).total_seconds() > FRESH_MINUTES * 60:
        return None
    if f.end_min[i] < bt.FIRST_SIGNAL_END or f.end_min[i] > bt.LAST_ENTRY:
        return None
    ctx = f.ctx(i)
    if ctx is None or f.atr15[i] is None:
        return None
    side = k["side"]
    stop = S.STRATEGIES[k["strategy"]][1](f, i, k["params"], side)
    if stop is None:
        return None
    ref = f.c[i]
    bv = ctx["bar_value"]
    floor = max(bt.STOP_MIN_ATR * f.atr15[i], bt.COST_FLOOR * costs.cost_pct(ref, bv) / 100 * ref)
    risk = side * (ref - stop)
    if risk <= 0 or risk > max(bt.STOP_MAX_ATR * f.atr15[i], floor):
        return None
    risk = max(risk, floor)
    target_r = bt.EXITS[k["exit"]][0]
    qty = costs.quantity(ref)
    return {
        "key": key, "side": "LONG" if side > 0 else "SHORT", "signal_bar": f.bars[i].t.strftime("%Y-%m-%d %H:%M"),
        "entry_t": end.strftime("%Y-%m-%d %H:%M"), "ref_price": round(ref, 2), "structural_stop": round(stop, 4),
        "stop": round(ref - side * risk, 2), "target": round(ref + side * risk * target_r, 2) if target_r else None,
        "risk_per_share": round(risk, 2), "atr15": round(f.atr15[i], 4), "bar_value": bv, "qty": qty,
        "risk_rupees": round(risk * qty, 2), "cost_pct_round_trip": round(costs.cost_pct(ref, bv), 4),
    }


def correlation(a: list[float], b: list[float]) -> float | None:
    n = min(len(a), len(b))
    if n < 20:
        return None
    a, b = a[-n:], b[-n:]
    ma, mb = sum(a) / n, sum(b) / n
    sa = math.sqrt(sum((x - ma) ** 2 for x in a))
    sb = math.sqrt(sum((y - mb) ** 2 for y in b))
    return sum((x - ma) * (y - mb) for x, y in zip(a, b)) / (sa * sb) if sa and sb else None


def daily_returns(base: bt.Base, sessions: int = CORR_SESSIONS) -> list[float]:
    """Close-to-close returns of the completed sessions (today excluded)."""
    closes = [base.bars[base.end[k] - 1].c for k in range(len(base.days) - 1)][-(sessions + 1):]
    return [closes[j] / closes[j - 1] - 1 for j in range(1, len(closes))]


def apply_caps(cands: list[dict], today: list[dict], returns: dict[str, list[float]]) -> tuple[list[dict], list[dict]]:
    """Accept candidates best-first under the caps. `today` = calls already booked today. Returns
    (accepted, rejected) with a reason on each rejected one."""
    booked = list(today)
    ok, rej = [], []
    for c in sorted(cands, key=lambda x: -(x.get("rank") or 0)):
        mine = [t for t in booked if t["symbol"] == c["symbol"]]
        live = [t for t in booked if t.get("status") in ("pending", "open")]
        why = None
        if any(t.get("status") in ("pending", "open") for t in mine):
            why = "already an open call on this stock"
        elif len(mine) >= bt.MAX_PER_DAY:
            why = "%d calls on this stock today already" % bt.MAX_PER_DAY
        elif len(booked) >= MAX_CALLS_DAY:
            why = "daily limit of %d calls reached" % MAX_CALLS_DAY
        elif sum(1 for t in booked if t.get("sector") == c.get("sector")) >= MAX_PER_SECTOR:
            why = "sector limit of %d calls reached (%s)" % (MAX_PER_SECTOR, c.get("sector"))
        else:
            for t in live:
                r = correlation(returns.get(c["symbol"], []), returns.get(t["symbol"], []))
                if r is not None and r > MAX_CORR:
                    why = "moves with open call %s (correlation %.2f)" % (t["symbol"], r)
                    break
        if why:
            rej.append(dict(c, rejected=why))
        else:
            c = dict(c, status="pending")
            ok.append(c)
            booked.append(c)
    return ok, rej


def card(sym: str, meta: dict, strat: dict, sig: dict) -> dict:
    """The call as booked in the paper journal and shown on the dashboard."""
    k = parse_key(sig["key"])
    label = S.STRATEGIES[k["strategy"]][0]
    v = strat.get("validation") or {}
    return dict(sig, id="%s|%s|%s" % (sym, sig["signal_bar"], sig["key"]), symbol=sym, name=meta.get("name"),
                sector=meta.get("sector_index"), date=sig["entry_t"][:10], strategy=label, params=k["params"],
                timeframe=k["timeframe"], exit_rule=k["exit"], version=strat.get("version"), source=strat.get("source"),
                validation=v, rank=v.get("wf_lb_r"), mode="PAPER",
                why="%s on the %d-minute chart (%s); validated: walk-forward %s R per trade, hold-out %s R"
                    % (label, k["timeframe"], ", ".join("%s=%s" % kv for kv in k["params"].items()),
                       v.get("wf_expectancy_r"), v.get("holdout_r")))
