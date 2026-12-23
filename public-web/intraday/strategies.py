"""The 17 intraday strategy families of the research plan, each with 4 parameter sets fixed in advance.

A strategy is fn(frame, i, params, side) -> structural stop price, or None. It fires at the CLOSE of bar i of
the frame (5, 15 or 30 minutes), reading only bars up to i and the session context known before the open
(previous day levels, pivots / CPR, daily ATR, opening ranges once complete, results / announcement days).
side is +1 for long, -1 for short; every rule is written once and mirrored. The engine (backtest.py) adds the
entry, the bounded stop, the exits and the costs."""

from __future__ import annotations

from itertools import product

from .bars import minute_of_session


def _swing(f, i: int, n: int, side: int) -> float:
    lo = max(f.day_start[i], i - n + 1)
    return min(f.l[lo:i + 1]) if side > 0 else max(f.h[lo:i + 1])


def _beyond(x: float, lvl: float, side: int) -> bool:
    return side * (x - lvl) > 0


def _first_close_beyond(f, i: int, lvl: float, side: int, from_minute: int = 0) -> bool:
    """Bar i is the first bar of the day starting at or after from_minute to close beyond lvl."""
    if not _beyond(f.c[i], lvl, side):
        return False
    for j in range(f.day_start[i], i):
        if minute_of_session(f.bars[j].t) >= from_minute and _beyond(f.c[j], lvl, side):
            return False
    return True


def _vol_ok(f, i: int, need: bool, k: float = 1.5) -> bool:
    return not need or (f.relvol[i] is not None and f.relvol[i] >= k)


def _trend(f, i: int, side: int) -> bool:
    a, b = f.ema[20][i], f.ema[50][i]
    return a is not None and b is not None and side * (a - b) > 0


# 1
def vwap_breakout(f, i, p, side):
    vw = f.vwap
    if vw[i] is None or not _beyond(f.c[i], vw[i], side) or i - p["run"] < f.day_start[i]:
        return None
    if not all(vw[j] is not None and _beyond(vw[j], f.c[j], side) for j in range(i - p["run"], i)):
        return None
    return _swing(f, i, p["run"] + 1, side) if _vol_ok(f, i, p["vol"]) else None


# 2
def vwap_pullback(f, i, p, side):
    vw = f.vwap
    if vw[i] is None or i - p["run"] < f.day_start[i] or (p["trend"] and not _trend(f, i, side)):
        return None
    touched = f.l[i] <= vw[i] if side > 0 else f.h[i] >= vw[i]
    if not touched or not _beyond(f.c[i], vw[i], side) or not _beyond(f.c[i], f.o[i], side):
        return None
    if not all(vw[j] is not None and _beyond(f.c[j], vw[j], side) for j in range(i - p["run"], i)):
        return None
    return _swing(f, i, 2, side)


# 3
def ema_pullback(f, i, p, side):
    e9, e20, line = f.ema[9][i], f.ema[20][i], f.ema[p["touch"]][i]
    if e9 is None or e20 is None or side * (e9 - e20) <= 0:
        return None
    if p["adx"] and (f.adx[i] is None or f.adx[i] < p["adx"]):
        return None
    touched = f.l[i] <= line if side > 0 else f.h[i] >= line
    if touched and _beyond(f.c[i], e9, side) and _beyond(f.c[i], f.o[i], side):
        return _swing(f, i, 3, side)
    return None


# 4
def ema_trend(f, i, p, side):
    n = p["n"]
    e20 = f.ema[20][i]
    if e20 is None or not _trend(f, i, side) or not _beyond(f.c[i], e20, side) or i - n < f.day_start[i]:
        return None
    if p["adx"] and (f.adx[i] is None or f.adx[i] < p["adx"]):
        return None
    lvl = max(f.h[i - n:i]) if side > 0 else min(f.l[i - n:i])
    return _swing(f, i, n + 1, side) if _beyond(f.c[i], lvl, side) else None


# 5
def orb(f, i, p, side):
    m = p["minutes"]
    orr = f.ctx(i)["or%d" % m]
    if orr is None or minute_of_session(f.bars[i].t) < m:
        return None
    hi, lo = orr
    if not _first_close_beyond(f, i, hi if side > 0 else lo, side, m):
        return None
    return (hi + lo) / 2 if p["stop"] == "mid" else (lo if side > 0 else hi)


# 6
def pdh_pdl(f, i, p, side):
    cx = f.ctx(i)
    raw = cx["pdh"] if side > 0 else cx["pdl"]
    if _beyond(cx["open"], raw, side):
        return None
    lvl = raw + side * p["buffer"] * cx["datr"]
    if not _first_close_beyond(f, i, lvl, side) or not _vol_ok(f, i, p["vol"]):
        return None
    return _swing(f, i, 3, side)


# 7
def cpr_breakout(f, i, p, side):
    cx = f.ctx(i)
    if p["narrow"] and cx["cpr_width_pct"] > 0.25:
        return None
    lvl, far = (cx["tc"], cx["bc"]) if side > 0 else (cx["bc"], cx["tc"])
    if _beyond(cx["open"], lvl, side):
        return None
    if not _first_close_beyond(f, i, lvl, side) or not _vol_ok(f, i, p["vol"]):
        return None
    return far


# 8
def supertrend(f, i, p, side):
    line, d = f.st[p["mult"]]
    if i - 1 < f.day_start[i] or d[i] != side or d[i - 1] != -side or line[i] is None:
        return None
    if p["vwap"] and (f.vwap[i] is None or not _beyond(f.c[i], f.vwap[i], side)):
        return None
    return line[i]


# 9
def rsi_momentum(f, i, p, side):
    r0, r1 = f.rsi[i - 1] if i else None, f.rsi[i]
    if r0 is None or r1 is None or i - 1 < f.day_start[i]:
        return None
    lvl = p["level"] if side > 0 else 100 - p["level"]
    if not (side * (r1 - lvl) >= 0 and side * (r0 - lvl) < 0):
        return None
    if f.vwap[i] is None or not _beyond(f.c[i], f.vwap[i], side):
        return None
    if p["adx"] and (f.adx[i] is None or f.adx[i] < p["adx"]):
        return None
    return _swing(f, i, 3, side)


# 10
def macd_cross(f, i, p, side):
    m, s = f.macd, f.macd_sig
    if i - 1 < f.day_start[i] or None in (m[i], s[i], m[i - 1], s[i - 1]) or f.ema[20][i] is None:
        return None
    if not (side * (m[i] - s[i]) > 0 and side * (m[i - 1] - s[i - 1]) <= 0):
        return None
    if (p["zero"] and side * m[i] <= 0) or (p["trend"] and not _trend(f, i, side)):
        return None
    return _swing(f, i, 5, side) if _beyond(f.c[i], f.ema[20][i], side) else None


# 11
def bb_squeeze(f, i, p, side):
    w = f.bb_w
    if i < 61 or w[i - 1] is None or f.bb_up[i] is None:
        return None
    hist = [x for x in w[i - 61:i - 1] if x is not None]
    if len(hist) < 40 or sum(1 for x in hist if x < w[i - 1]) / len(hist) > p["q"]:
        return None
    band = f.bb_up[i] if side > 0 else f.bb_lo[i]
    if not _beyond(f.c[i], band, side) or not _vol_ok(f, i, p["vol"]):
        return None
    return f.bb_mid[i]


# 12
def volume_breakout(f, i, p, side):
    rv = f.relvol[i]
    rng = f.h[i] - f.l[i]
    lo = max(f.day_start[i], i - p["n"])
    if rv is None or rv < p["k"] or rng <= 0 or i - lo < 3:
        return None
    if abs(f.c[i] - f.o[i]) < 0.6 * rng or not _beyond(f.c[i], f.o[i], side):
        return None
    lvl = max(f.h[lo:i]) if side > 0 else min(f.l[lo:i])
    return (f.l[i] if side > 0 else f.h[i]) if _beyond(f.c[i], lvl, side) else None


# 13
def breakout_retest(f, i, p, side):
    cx = f.ctx(i)
    if p["level"] == "or":
        if cx["or15"] is None:
            return None
        lvl, start = (cx["or15"][0] if side > 0 else cx["or15"][1]), 15
    else:
        lvl, start = (cx["pdh"] if side > 0 else cx["pdl"]), 0
        if _beyond(cx["open"], lvl, side):
            return None
    tol = 0.1 * cx["datr"]
    k = next((j for j in range(f.day_start[i], i)
              if minute_of_session(f.bars[j].t) >= start and _beyond(f.c[j], lvl, side)), None)
    if k is None or f.end_min[i] - f.end_min[k] > p["window"]:
        return None
    near = (lambda j: f.l[j] <= lvl + tol) if side > 0 else (lambda j: f.h[j] >= lvl - tol)
    if not near(i) or not all(_beyond(f.c[j], lvl, side) for j in range(k, i + 1)):
        return None
    if any(near(j) for j in range(k + 1, i)):
        return None
    return min(f.l[k + 1:i + 1]) if side > 0 else max(f.h[k + 1:i + 1])


# 14
def liquidity_sweep(f, i, p, side):
    cx = f.ctx(i)
    ds = f.day_start[i]
    rng = f.h[i] - f.l[i]
    if minute_of_session(f.bars[i].t) < 30 or i == ds or rng <= 0:
        return None
    if side > 0:
        ref = cx["pdl"] if p["ref"] == "prev_day" else min(f.l[ds:i])
        ok = f.l[i] < ref < f.c[i] and (f.c[i] - f.l[i]) >= p["strength"] * rng
        return f.l[i] if ok else None
    ref = cx["pdh"] if p["ref"] == "prev_day" else max(f.h[ds:i])
    ok = f.h[i] > ref > f.c[i] and (f.h[i] - f.c[i]) >= p["strength"] * rng
    return f.h[i] if ok else None


# 15
def sr_reversal(f, i, p, side):
    cx = f.ctx(i)
    rng = f.h[i] - f.l[i]
    if i == f.day_start[i] or rng <= 0:
        return None
    if p["levels"] == "prev_day":
        lv = (cx["pdl"], cx["pdc"]) if side > 0 else (cx["pdh"], cx["pdc"])
    else:
        lv = (cx["s1"], cx["bc"]) if side > 0 else (cx["r1"], cx["tc"])
    tol = 0.05 * cx["datr"]
    for lvl in lv:
        if side > 0:
            wick = min(f.o[i], f.c[i]) - f.l[i]
            if f.c[i - 1] > lvl and f.l[i] <= lvl + tol and f.c[i] > lvl and wick >= p["wick"] * rng:
                return f.l[i]
        else:
            wick = f.h[i] - max(f.o[i], f.c[i])
            if f.c[i - 1] < lvl and f.h[i] >= lvl - tol and f.c[i] < lvl and wick >= p["wick"] * rng:
                return f.h[i]
    return None


# 16
def mean_reversion(f, i, p, side):
    vw, a, r0 = f.vwap[i], f.atr15[i], f.rsi[i - 1] if i else None
    if vw is None or not a or r0 is None or i == f.day_start[i]:
        return None
    stretch = side * (vw - f.c[i]) / a     # long: price far below VWAP
    if stretch < p["k"] or not _beyond(f.c[i], f.o[i], side):
        return None
    if (side > 0 and r0 > p["rsi"]) or (side < 0 and r0 < 100 - p["rsi"]):
        return None
    return _swing(f, i, 3, side)


# 17
def news_momentum(f, i, p, side):
    cx = f.ctx(i)
    ev = cx["events"]
    if not ev or (p["events"] == "results" and "results" not in ev) or side * cx["gap"] <= 0.3:
        return None
    m = p["minutes"]
    orr = cx["or%d" % m]
    if orr is None or minute_of_session(f.bars[i].t) < m:
        return None
    hi, lo = orr
    return (hi + lo) / 2 if _first_close_beyond(f, i, hi if side > 0 else lo, side, m) else None


def _grid(**axes) -> list[dict]:
    keys = list(axes)
    return [dict(zip(keys, vals)) for vals in product(*(axes[k] for k in keys))]


STRATEGIES = {
    "vwap_breakout": ("VWAP breakout", vwap_breakout, _grid(run=[3, 6], vol=[False, True])),
    "vwap_pullback": ("VWAP reclaim and rejection", vwap_pullback, _grid(run=[3, 6], trend=[False, True])),
    "ema_pullback": ("EMA 9/20 pullback", ema_pullback, _grid(touch=[9, 20], adx=[0, 20])),
    "ema_trend": ("EMA 20/50 trend continuation", ema_trend, _grid(n=[3, 6], adx=[0, 25])),
    "orb": ("Opening range breakout", orb, _grid(minutes=[15, 30], stop=["mid", "far"])),
    "pdh_pdl": ("Previous day high / low breakout", pdh_pdl, _grid(buffer=[0.0, 0.1], vol=[False, True])),
    "cpr_breakout": ("CPR breakout", cpr_breakout, _grid(narrow=[False, True], vol=[False, True])),
    "supertrend": ("Supertrend trend following", supertrend, _grid(mult=[2.0, 3.0], vwap=[False, True])),
    "rsi_momentum": ("RSI momentum continuation", rsi_momentum, _grid(level=[60, 65], adx=[0, 20])),
    "macd_cross": ("MACD momentum confirmation", macd_cross, _grid(zero=[False, True], trend=[False, True])),
    "bb_squeeze": ("Bollinger squeeze breakout", bb_squeeze, _grid(q=[0.1, 0.2], vol=[False, True])),
    "volume_breakout": ("Volume expansion breakout", volume_breakout, _grid(k=[2.0, 3.0], n=[6, 12])),
    "breakout_retest": ("Breakout and retest", breakout_retest, _grid(level=["or", "prev_day"], window=[60, 120])),
    "liquidity_sweep": ("Liquidity sweep reversal", liquidity_sweep, _grid(ref=["day", "prev_day"], strength=[0.6, 0.7])),
    "sr_reversal": ("Support and resistance reversal", sr_reversal, _grid(levels=["prev_day", "pivots"], wick=[0.5, 0.6])),
    "mean_reversion": ("Mean reversion to VWAP", mean_reversion, _grid(k=[1.5, 2.5], rsi=[30, 25])),
    "news_momentum": ("News-driven momentum", news_momentum, _grid(minutes=[15, 30], events=["results", "any"])),
}
TIMEFRAMES = (5, 15, 30)
SIDES = (1, -1)


def configs():
    """Every (strategy, params, timeframe, side) the discovery engine may test: 17 x 4 x 3 x 2 = 408 signal sets,
    each under every exit rule."""
    for name, (_, _, grid) in STRATEGIES.items():
        for params in grid:
            for tf in TIMEFRAMES:
                for side in SIDES:
                    yield name, params, tf, side
