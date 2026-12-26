"""Intraday backtest engine for one stock: strategy signals on 5 / 15 / 30-minute bars, execution on 5-minute bars.

Timing: a signal uses bars up to the CLOSE of signal bar i (bar start + timeframe). The trade enters at the
OPEN of the 5-minute bar that starts at that moment, plus slippage. While in a trade every 5-minute bar is
checked: a gap through the stop fills at the open; a bar that touches both stop and target counts as the stop
(we cannot know the order inside a bar); the stop moves (breakeven, trail) only from the next bar on. Anything
still open exits at the open of the 15:10 bar. Costs: Zerodha charges and tiered slippage (costs.py), the tier
from the median 5-minute traded value of the previous 20 sessions.

Stops are the strategy's structural level, bounded by 0.5 to 2 times the 15-minute ATR and never closer than
4 round-trip costs: a closer stop is widened to that floor, a wider one skips the trade. Without the cost floor
a tight structural stop makes costs 0.3 to 0.8 R and no rule can pay them. At most MAX_PER_DAY trades a day,
one at a time."""

from __future__ import annotations

import bisect
import datetime as _dt
import math
from typing import Callable, NamedTuple

from . import catalysts, config, costs, indicators as ind, store
from .bars import Bar, minute_of_session, resample
from .stats import median

MAX_PER_DAY = 2
STOP_MIN_ATR = 0.5
STOP_MAX_ATR = 2.0
COST_FLOOR = 4.0                 # a stop is at least 4 round-trip costs away, so costs are at most 0.25 R
FIRST_SIGNAL_END = 15            # a signal bar must close at 09:30 or later
LAST_ENTRY = minute_of_session(_dt.datetime.combine(_dt.date(2000, 1, 1), config.LAST_ENTRY))
TRAIL_ATR = 1.5

# exit name -> (target in R or None, breakeven after +1R, trail after +1R)
EXITS = {
    "target_2R": (2.0, False, False),
    "target_3R_breakeven": (3.0, True, False),
    "trail_1.5ATR": (None, False, True),
    "hold_to_close": (None, False, False),
}


class Base:
    """5-minute sessions of one stock plus what is known before each session opens."""

    def __init__(self, sessions: dict[_dt.date, list[Bar]], events: dict[_dt.date, set] | None = None):
        self.days = sorted(sessions)
        self.bars: list[Bar] = []
        self.start: list[int] = []
        self.flat: list[int] = []
        self.ctx: list[dict | None] = []
        events = events or {}
        dbars, vals = [], []
        for k, d in enumerate(self.days):
            v = sessions[d]
            self.start.append(len(self.bars))
            fl = next((j for j, b in enumerate(v) if b.t.time() >= config.FLAT_BY), len(v) - 1)
            self.flat.append(len(self.bars) + fl)
            self.bars.extend(v)
            dbars.append(Bar(_dt.datetime.combine(d, _dt.time(9, 15)), v[0].o, max(b.h for b in v),
                             min(b.l for b in v), v[-1].c))
            vals.append(median([b.c * b.v for b in v]))
        datr = ind.atr(dbars, 14)
        for k, d in enumerate(self.days):
            if k == 0 or datr[k - 1] is None:
                self.ctx.append(None)
                continue
            p = dbars[k - 1]
            v = sessions[d]
            lv = ind.pivots(p.h, p.l, p.c)
            orr = {m: ind.opening_range(v, m) for m in (15, 30)}
            self.ctx.append(dict(lv, pdh=p.h, pdl=p.l, pdc=p.c, datr=datr[k - 1], open=v[0].o,
                                 gap=(v[0].o / p.c - 1) * 100, or15=orr[15], or30=orr[30],
                                 events=frozenset(events.get(d, ())),
                                 bar_value=median(vals[max(0, k - 20):k])))
        self.end = self.start[1:] + [len(self.bars)]

    def day_index(self, abs_i: int) -> int:
        return bisect.bisect_right(self.start, abs_i) - 1


class Frame:
    """The stock's bars on one timeframe with every indicator a strategy may read (index-aligned, each value
    using bars up to and including that index), and the 5-minute entry bar for a signal on each bar."""

    def __init__(self, base: Base, tf: int):
        self.base, self.tf = base, tf
        bars = base.bars if tf == 5 else resample(base.bars, tf)
        self.bars = bars
        n = len(bars)
        self.o = [b.o for b in bars]
        self.h = [b.h for b in bars]
        self.l = [b.l for b in bars]
        self.c = [b.c for b in bars]
        self.v = [b.v for b in bars]
        dmap = {d: k for k, d in enumerate(base.days)}
        self.day = [dmap[b.t.date()] for b in bars]
        self.day_start = [0] * n
        self.end_min = [minute_of_session(b.t) + tf for b in bars]
        self.entry5: list[int | None] = [None] * n
        slot5 = {}
        for k, d in enumerate(base.days):
            for j in range(base.start[k], base.end[k]):
                slot5[(k, minute_of_session(base.bars[j].t))] = j
        first = 0
        for i in range(n):
            if i and self.day[i] != self.day[i - 1]:
                first = i
            self.day_start[i] = first
            self.entry5[i] = slot5.get((self.day[i], self.end_min[i]))
        c = self.c
        self.ema = {k: ind.ema(c, k) for k in (9, 20, 50, 200)}
        self.vwap = ind.session_vwap(bars)
        self.rsi = ind.rsi(c, 14)
        self.macd, self.macd_sig, self.macd_hist = ind.macd(c)
        self.adx, self.pdi, self.mdi = ind.adx(bars, 14)
        self.st = {m: ind.supertrend(bars, 10, m) for m in (2.0, 3.0)}
        self.bb_mid, self.bb_up, self.bb_lo, self.bb_w = ind.bollinger(c, 20, 2.0)
        self.relvol = ind.relative_volume(bars, 20, 10)
        b15 = bars if tf == 15 else resample(base.bars, 15)
        a15 = ind.atr(b15, 14)
        ends15 = [b.t + _dt.timedelta(minutes=15) for b in b15]
        self.atr15: list[float | None] = [None] * n
        p = -1
        for i, b in enumerate(bars):
            e = b.t + _dt.timedelta(minutes=tf)
            while p + 1 < len(b15) and ends15[p + 1] <= e:
                p += 1
            self.atr15[i] = a15[p] if p >= 0 else None

    def ctx(self, i: int) -> dict | None:
        return self.base.ctx[self.day[i]]


class Signal(NamedTuple):
    i: int            # signal bar in the frame
    entry5: int       # 5-minute bar whose open is the entry
    stop: float       # structural stop price
    atr15: float


def signals(f: Frame, fn: Callable, params: dict, side: int) -> list[Signal]:
    """Every bar where the strategy fires, inside the entry window, on a day with known context."""
    out = []
    for i in range(len(f.c)):
        e5 = f.entry5[i]
        if e5 is None or f.end_min[i] < FIRST_SIGNAL_END or minute_of_session(f.base.bars[e5].t) > LAST_ENTRY:
            continue
        if f.ctx(i) is None or f.atr15[i] is None:
            continue
        stop = fn(f, i, params, side)
        if stop is not None:
            out.append(Signal(i, e5, stop, f.atr15[i]))
    return out


def walk(B: list[Bar], first: int, flat: int, side: int, entry: float, risk: float, exit_name: str,
         atr15: float) -> dict:
    """Manage one position bar by bar from bar `first` (entered at its open) up to bar `flat`, whose open is the
    time exit. If `flat` is beyond the bars available the trade is still open: reason "open", exit None."""
    target_r, breakeven, trail = EXITS[exit_name]
    stop = entry - side * risk
    target = entry + side * risk * target_r if target_r else None
    best = entry
    mfe = mae = 0.0
    exit_px, reason, j = None, "time", flat
    for j in range(first, min(flat, len(B))):
        b = B[j]
        if side > 0:
            if b.o <= stop:
                exit_px, reason = b.o, "stop"
            elif b.l <= stop:
                exit_px, reason = stop, "stop"
            elif target is not None and b.h >= target:
                exit_px, reason = max(target, b.o), "target"
        else:
            if b.o >= stop:
                exit_px, reason = b.o, "stop"
            elif b.h >= stop:
                exit_px, reason = stop, "stop"
            elif target is not None and b.l <= target:
                exit_px, reason = min(target, b.o), "target"
        fav = side * ((b.h if side > 0 else b.l) - entry)
        adv = side * (entry - (b.l if side > 0 else b.h))
        if exit_px is None:
            mfe, mae = max(mfe, fav), max(mae, adv)
        elif reason == "target":
            mfe, mae = max(mfe, side * (exit_px - entry)), max(mae, adv)
            break
        else:
            mae = max(mae, side * (entry - exit_px))
            break
        best = max(best, b.h) if side > 0 else min(best, b.l)
        if breakeven and fav >= risk:
            stop = max(stop, entry) if side > 0 else min(stop, entry)
        if trail and side * (best - entry) >= risk:
            t = best - side * TRAIL_ATR * atr15
            stop = max(stop, t) if side > 0 else min(stop, t)
    else:
        if flat < len(B):
            j, exit_px = flat, B[flat].o
        else:
            j, reason = len(B) - 1, "open"
    return {"exit": exit_px, "reason": reason, "j": j, "mfe": mfe, "mae": mae, "stop": stop, "target": target}


def simulate(base: Base, sigs: list[Signal], side: int, exit_name: str, max_per_day: int = MAX_PER_DAY,
             stop_min_atr: float = STOP_MIN_ATR, stop_max_atr: float = STOP_MAX_ATR,
             slip_mult: float = 1.0) -> list[dict]:
    trades = []
    busy = -1
    per_day: dict[int, int] = {}
    B = base.bars
    for s in sigs:
        if s.entry5 <= busy:
            continue
        k = base.day_index(s.entry5)
        if per_day.get(k, 0) >= max_per_day or s.entry5 >= base.flat[k]:
            continue
        entry = B[s.entry5].o
        bv = base.ctx[k]["bar_value"] if base.ctx[k] else None
        floor = max(stop_min_atr * s.atr15, COST_FLOOR * costs.cost_pct(entry, bv) / 100 * entry)
        risk = side * (entry - s.stop)
        if risk <= 0 or risk > max(stop_max_atr * s.atr15, floor):
            continue
        risk = max(risk, floor)
        w = walk(B, s.entry5, base.flat[k], side, entry, risk, exit_name, s.atr15)
        exit_px, reason, j, mfe, mae = w["exit"], w["reason"], w["j"], w["mfe"], w["mae"]
        es = costs.slippage_bps(bv, minute_of_session(B[s.entry5].t)) * slip_mult
        xs = costs.slippage_bps(bv, minute_of_session(B[j].t), stop=reason == "stop") * slip_mult
        qty = costs.quantity(entry)
        if qty <= 0:
            continue
        rt = costs.round_trip("BUY" if side > 0 else "SELL", entry, exit_px, qty, es, xs)
        busy = j
        per_day[k] = per_day.get(k, 0) + 1
        trades.append({
            "day": k, "date": base.days[k].isoformat(), "entry_t": B[s.entry5].t.strftime("%H:%M"),
            "exit_t": B[j].t.strftime("%H:%M"), "side": side, "entry": entry, "stop": round(s.stop, 4),
            "risk": risk, "exit": exit_px, "reason": reason, "bars": j - s.entry5 + (reason != "time"),
            "gross_r": side * (exit_px - entry) / risk, "net": rt["net"], "net_pct": rt["net"] / (entry * qty) * 100,
            "net_r": rt["net"] / (risk * qty), "mfe_r": mfe / risk, "mae_r": mae / risk,
        })
    return trades


def metrics(trades: list[dict], n_days: int | None = None) -> dict:
    """Risk-adjusted summary of a trade list (net of all costs). Rupee figures are for one Rs 1 lakh order."""
    n = len(trades)
    if not n:
        return {"n": 0}
    nets = [t["net"] for t in trades]
    wins = [t for t in trades if t["net"] > 0]
    losses = [t for t in trades if t["net"] <= 0]
    gp = sum(t["net"] for t in wins)
    gl = -sum(t["net"] for t in losses)
    eq = peak = dd = 0.0
    streak = worst = 0
    for x in nets:
        eq += x
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
        streak = streak + 1 if x <= 0 else 0
        worst = max(worst, streak)
    daily: dict[int, float] = {}
    years: dict[str, list[float]] = {}
    for t in trades:
        daily[t["day"]] = daily.get(t["day"], 0.0) + t["net"]
        years.setdefault(t["date"][:4], []).append(t["net"])
    nd = max(n_days or 0, len(daily))
    rets = list(daily.values()) + [0.0] * (nd - len(daily))
    mu = sum(rets) / nd
    sd = math.sqrt(sum((r - mu) ** 2 for r in rets) / (nd - 1)) if nd > 1 else 0.0
    avg_w = gp / len(wins) if wins else 0.0
    avg_l = gl / len(losses) if losses else 0.0
    reasons: dict[str, int] = {}
    for t in trades:
        reasons[t["reason"]] = reasons.get(t["reason"], 0) + 1
    r = lambda x, d=2: None if x is None else round(x, d)  # noqa: E731
    return {
        "n": n, "days_traded": len(daily), "win_rate": r(len(wins) / n * 100, 1),
        "avg_win": r(avg_w), "avg_loss": r(-avg_l), "payoff": r(avg_w / avg_l) if avg_l else None,
        "expectancy": r(sum(nets) / n), "expectancy_pct": r(sum(t["net_pct"] for t in trades) / n, 4),
        "expectancy_r": r(sum(t["net_r"] for t in trades) / n, 3), "total": r(sum(nets)),
        "profit_factor": r(gp / gl) if gl else None, "max_drawdown": r(dd), "max_losing_streak": worst,
        "sharpe": r(mu / sd * math.sqrt(250)) if sd else None,
        "positive_years": sum(1 for v in years.values() if sum(v) > 0), "years": len(years),
        "by_year": {y: {"n": len(v), "total": r(sum(v))} for y, v in sorted(years.items())},
        "mfe_r_median": r(median([t["mfe_r"] for t in trades])), "mae_r_median": r(median([t["mae_r"] for t in trades])),
        "exits": reasons,
    }


def load_base(sym: str, start: _dt.date = config.RESEARCH_START, end: _dt.date | None = None) -> Base:
    from .profile import sessions_of

    sess = sessions_of(sym, start, end)
    ev = catalysts.event_sessions(catalysts.load(sym), sorted(sess))
    return Base(sess, ev)


def run(base: Base, frames: dict[int, Frame], fn: Callable, params: dict, tf: int, side: int) -> dict[str, list[dict]]:
    """One strategy / parameter set / timeframe / side, under every exit rule."""
    sigs = signals(frames[tf], fn, params, side)
    return {x: simulate(base, sigs, side, x) for x in EXITS}


# ---------------------------------------------------------------- in-sample grid (Phase 3 screening)

GRID_OUT = store.HERE.parent / "workspace" / "intraday" / "grid"
KEEP = ("n", "win_rate", "expectancy_r", "expectancy", "profit_factor", "max_drawdown", "max_losing_streak",
        "sharpe", "positive_years", "years")


def random_baseline(base: Base, frame: Frame, seeds: int = 3, rate: float = 0.03) -> dict:
    """Entries at random 5-minute bars (same engine, stops at the floor): what any rule must beat."""
    import random

    out = {}
    for ex in EXITS:
        g, n_ = [], []
        for side in (1, -1):
            for s in range(seeds):
                rnd = random.Random(s * 7 + (side > 0))
                fn = lambda f, i, p, sd, r=rnd: f.c[i] - sd * 1e-9 if r.random() < rate else None  # noqa: E731
                tr = simulate(base, signals(frame, fn, {}, side), side, ex)
                g += [t["gross_r"] for t in tr]
                n_ += [t["net_r"] for t in tr]
        out[ex] = {"n": len(g), "gross_r": round(sum(g) / len(g), 4) if g else None,
                   "net_r": round(sum(n_) / len(n_), 4) if n_ else None}
    return out


def grid(sym: str) -> dict:
    """Every strategy configuration on the research period (before the hold-out), in sample."""
    import json

    from . import strategies as S

    base = load_base(sym)
    frames = {tf: Frame(base, tf) for tf in S.TIMEFRAMES}
    rows = []
    for name, params, tf, side in S.configs():
        fn = S.STRATEGIES[name][1]
        for ex, tr in run(base, frames, fn, params, tf, side).items():
            m = metrics(tr, len(base.days))
            g = sum(t["gross_r"] for t in tr) / len(tr) if tr else None
            rows.append([name, params, tf, side, ex, round(g, 4) if g is not None else None] +
                        [m.get(k) for k in KEEP])
    doc = {"symbol": sym, "period": [base.days[0].isoformat(), base.days[-1].isoformat()], "days": len(base.days),
           "in_sample": True, "columns": ["strategy", "params", "tf", "side", "exit", "gross_r"] + list(KEEP),
           "rows": rows, "random_baseline": random_baseline(base, frames[5])}
    GRID_OUT.mkdir(parents=True, exist_ok=True)
    (GRID_OUT / ("%s.json" % sym)).write_text(json.dumps(doc), encoding="utf-8")
    return doc


def _grid_one(sym: str) -> tuple[str, str]:
    try:
        d = grid(sym)
        return sym, "%d configs" % len(d["rows"])
    except Exception as e:  # noqa: BLE001
        return sym, "FAILED %s: %s" % (type(e).__name__, e)


def main(argv: list[str]) -> int:
    import sys
    from concurrent.futures import ProcessPoolExecutor

    from . import universe

    if not argv or argv[0] != "grid":
        print("usage: py -m intraday.backtest grid [SYMBOL ...]")
        return 2
    syms = argv[1:] or [s["symbol"] for s in universe.stocks()]
    with ProcessPoolExecutor(6) as ex:
        for k, (sym, msg) in enumerate(ex.map(_grid_one, syms), 1):
            print("%3d/%d %-12s %s" % (k, len(syms), sym, msg), flush=True)
    sys.stdout.flush()
    return 0


if __name__ == "__main__":
    import sys

    sys.exit(main(sys.argv[1:]))

__all__ = ["Base", "Frame", "Signal", "EXITS", "signals", "simulate", "metrics", "load_base", "run", "grid",
           "random_baseline"]
