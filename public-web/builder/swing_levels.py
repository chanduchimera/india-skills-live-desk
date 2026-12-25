"""Swing level engine (Part L, plus the previous-session / CPR part of Part K) for one stock, from daily bars up to
the close of the level date. Levels are for planning the NEXT session; nothing here is a forecast or a call.

Reference zones (breakout, pullback, stop, targets) use the same stop bounds as the backtests (1-3 daily ATR
below the reference entry). They describe the chart; only a validated strategy can turn them into a signal."""

from __future__ import annotations

import datetime as _dt
import math

from intraday import indicators as ind

from . import daily
from . import swing_backtest as B
from .swing_scan import pivots

VERSION = "swing-levels-v1 2026-12-25"
ZONE_TOL_ATR = 0.5          # swing points closer than this merge into one zone
STOP_BUFFER_ATR = 0.25      # stop sits this far below the support zone
CONSOLIDATION_ATR = 4.0     # a 20-session range at or under 4 ATR counts as a consolidation
GAP_MIN_PCT = 1.0
GAP_MIN_OBS = 30            # fewer gaps than this: no fill rate is shown


def _r(x, n: int = 2):
    return None if x is None else round(x, n)


def periods(bars: list[daily.DayBar], key) -> list[dict]:
    """Aggregate daily bars by key(date) -> [{k, o, h, l, c, first, last}] in date order."""
    out: list[dict] = []
    for b in bars:
        k = key(b.d)
        if out and out[-1]["k"] == k:
            p = out[-1]
            p["h"], p["l"], p["c"], p["last"] = max(p["h"], b.h), min(p["l"], b.l), b.c, b.d
        else:
            out.append({"k": k, "o": b.o, "h": b.h, "l": b.l, "c": b.c, "first": b.d, "last": b.d})
    return out


def week_key(d: _dt.date):
    return d.isocalendar()[:2]


def month_key(d: _dt.date):
    return d.year, d.month


def zones(prices: list[float], atr: float, tol: float = ZONE_TOL_ATR) -> list[dict]:
    """Merge nearby swing points into zones: [{lo, hi, mid, touches}], sorted by price."""
    out: list[dict] = []
    for p in sorted(prices):
        if out and p - out[-1]["hi"] <= tol * atr:
            z = out[-1]
            z["hi"], z["touches"] = p, z["touches"] + 1
        else:
            out.append({"lo": p, "hi": p, "touches": 1})
    for z in out:
        z["mid"] = (z["lo"] + z["hi"]) / 2
    return out


def weekly_pivots(weeks: list[dict], k: int = 2, lookback: int = 104) -> tuple[list[float], list[float]]:
    """Weekly swing highs / lows (k weeks each side, so the last k weeks cannot be pivots yet)."""
    hi, lo = [], []
    n = len(weeks)
    for j in range(max(k, n - lookback), n - k):
        win = weeks[j - k: j + k + 1]
        if weeks[j]["h"] >= max(w["h"] for w in win):
            hi.append(weeks[j]["h"])
        if weeks[j]["l"] <= min(w["l"] for w in win):
            lo.append(weeks[j]["l"])
    return hi, lo


def gap_stats(bars: list[daily.DayBar], i: int, min_gap: float = GAP_MIN_PCT, min_obs: int = GAP_MIN_OBS,
              skip: set | None = None) -> dict:
    """How often an opening gap of min_gap % or more filled (traded back to the previous close) the same session,
    over bars[1..i]. skip: dates to leave out (corporate actions). Too few gaps -> filled_pct None."""
    skip = skip or set()
    up = dn = up_f = dn_f = 0
    for j in range(1, i + 1):
        b, pc = bars[j], bars[j - 1].c
        if b.d in skip or not pc:
            continue
        g = (b.o / pc - 1) * 100
        if g >= min_gap:
            up += 1
            up_f += b.l <= pc
        elif g <= -min_gap:
            dn += 1
            dn_f += b.h >= pc
    f = lambda n, k: _r(k / n * 100, 1) if n >= min_obs else None  # noqa: E731
    return {"min_gap_pct": min_gap, "up": {"n": up, "filled_pct": f(up, up_f)},
            "down": {"n": dn, "filled_pct": f(dn, dn_f)}, "min_observations": min_obs}


def levels(bars: list[daily.DayBar], i: int | None = None, events: set | None = None) -> dict:
    """Levels known at the close of bars[i] (default: the last bar), for the next session."""
    i = len(bars) - 1 if i is None else i
    if i < 60:
        return {"ok": False, "error": "under 60 sessions of history"}
    past = bars[: i + 1]
    b = past[-1]
    closes = [x.c for x in past]
    atr = ind.atr(past, 14)[-1]
    e20, e50, e200 = (ind.ema(closes, n)[-1] for n in (20, 50, 200))
    c = b.c
    piv = ind.pivots(b.h, b.l, b.c)

    def hl(n):
        w = past[-n:] if len(past) >= n else None
        return {"high": _r(max(x.h for x in w)), "low": _r(min(x.l for x in w))} if w else None

    weeks, months = periods(past, week_key), periods(past, month_key)
    pw = weeks[-2] if len(weeks) > 1 else None
    pm = months[-2] if len(months) > 1 else None
    ph, pl = pivots(past, i)
    wph, wpl = weekly_pivots(weeks)
    dz = zones(ph + pl, atr)
    sup = [z for z in dz if z["hi"] < c][-3:][::-1]           # nearest first
    res = [z for z in dz if z["lo"] > c][:3]
    wz = zones(wph + wpl, atr * 2)
    wsup = [z for z in wz if z["hi"] < c][-2:][::-1]
    wres = [z for z in wz if z["lo"] > c][:2]
    rng20 = hl(20)
    consolidation = None
    if rng20 and atr and rng20["high"] - rng20["low"] <= CONSOLIDATION_ATR * atr:
        consolidation = dict(rng20, sessions=20, width_atr=_r((rng20["high"] - rng20["low"]) / atr, 1))

    hi20_prior = max(x.h for x in past[-21:-1])
    breakout = {"level": _r(hi20_prior), "zone": [_r(hi20_prior), _r(hi20_prior + 0.5 * atr)],
                "note": "a close above the prior 20-day high; more than 0.5 ATR above it is chasing"}
    uptrend = e200 is not None and c > e200 and e20 > e50
    pullback = ({"zone": [_r(min(e20, e50)), _r(max(e20, e50))], "note": "EMA 20-50 band in an uptrend"}
                if uptrend else {"zone": None, "note": "no uptrend (close above EMA 200 and EMA 20 above 50 needed)"
                                 if e200 is not None else "under 200 sessions: no EMA 200 yet"})

    raw_stop = (sup[0]["lo"] - STOP_BUFFER_ATR * atr) if sup else None
    lo_b, hi_b = c - B.MAX_STOP_ATR * atr, c - B.MIN_STOP_ATR * atr
    if raw_stop is None or raw_stop < lo_b:
        stop, stop_basis = lo_b, ("no support within 3 ATR: 3 ATR stop" if raw_stop is not None else
                                  "no confirmed swing low below: 3 ATR stop")
    elif raw_stop > hi_b:
        stop, stop_basis = hi_b, "support closer than 1 ATR: widened to 1 ATR"
    else:
        stop, stop_basis = raw_stop, "%.2f ATR below the nearest support zone" % STOP_BUFFER_ATR
    risk = c - stop
    next_res = res[0]["lo"] if res else None
    targets = [{"r": k, "price": _r(c + k * risk),
                "beyond_resistance": bool(next_res is not None and c + k * risk > next_res)} for k in (2, 3)]
    gs = gap_stats(past, i, skip=events)
    return {
        "ok": True, "version": VERSION, "asof": b.d.isoformat(), "close": _r(c), "atr": _r(atr),
        "atr_pct": _r(atr / c * 100), "ema20": _r(e20), "ema50": _r(e50), "ema200": _r(e200),
        "previous_session": {"date": b.d.isoformat(), "open": _r(b.o), "high": _r(b.h), "low": _r(b.l), "close": _r(b.c)},
        "cpr": {k: _r(v, 3 if k == "cpr_width_pct" else 2) for k, v in piv.items()},
        "previous_week": {"high": _r(pw["h"]), "low": _r(pw["l"]), "from": pw["first"].isoformat(),
                          "to": pw["last"].isoformat()} if pw else None,
        "this_week": {"high": _r(weeks[-1]["h"]), "low": _r(weeks[-1]["l"])},
        "previous_month": {"high": _r(pm["h"]), "low": _r(pm["l"]), "month": "%d-%02d" % pm["k"]} if pm else None,
        "range_20": rng20, "range_50": hl(50), "range_52w": hl(250),
        "support": [{k: _r(z[k]) if k != "touches" else z[k] for k in ("lo", "hi", "touches")} for z in sup],
        "resistance": [{k: _r(z[k]) if k != "touches" else z[k] for k in ("lo", "hi", "touches")} for z in res],
        "weekly_support": [{"lo": _r(z["lo"]), "hi": _r(z["hi"])} for z in wsup],
        "weekly_resistance": [{"lo": _r(z["lo"]), "hi": _r(z["hi"])} for z in wres],
        "consolidation": consolidation, "breakout_zone": breakout, "pullback_zone": pullback,
        "reference": {
            "entry": _r(c), "entry_note": "reference only: the last close (a long would fill at the next open)",
            "stop": _r(stop), "stop_basis": stop_basis, "risk_pct": _r(risk / c * 100), "risk_atr": _r(risk / atr),
            "targets": targets, "nearest_resistance": _r(next_res),
            "room_to_resistance_r": _r((next_res - c) / risk) if next_res is not None else None,
        },
        "invalidation": {"structure": _r(stop), "trend": _r(e50),
                         "note": "a close below the stop zone breaks the structure; below EMA 50 the trend weakens"},
        "expected_move": {"one_day_atr": _r(atr), "ten_day_typical": _r(atr * math.sqrt(10)),
                          "note": "typical size of moves at today's ATR, not a forecast of direction"},
        "gaps": gs,
    }
