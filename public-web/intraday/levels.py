"""Phase 5: the levels a stock is traded against, and how they change during the session.

Before the open: previous-day high / low / close, classic pivots R1-R3 / S1-S3 and the CPR, all from the
previous session. During the session, from CLOSED 5-minute bars only: the 15- and 30-minute opening ranges
(set when their window completes), session VWAP, the day's high and low. Every change is written to a log
with the bar time and the reason, so a call can show exactly which level existed when it fired."""

from __future__ import annotations

import datetime as _dt

from . import indicators as ind
from .bars import Bar, minute_of_session

PRE_OPEN = ("pdh", "pdl", "pdc", "pivot", "bc", "tc", "r1", "r2", "r3", "s1", "s2", "s3")
WATCH = ("r3", "r2", "r1", "pdh", "tc", "pivot", "bc", "pdl", "s1", "s2", "s3")
BAR = _dt.timedelta(minutes=5)


def _r(x: float | None, nd: int = 2) -> float | None:
    return None if x is None else round(x, nd)


def pre_open(prev: list[Bar]) -> dict:
    """Levels known before the session opens, from the previous session's bars."""
    h, l, c = max(b.h for b in prev), min(b.l for b in prev), prev[-1].c
    lv = ind.pivots(h, l, c)
    lv.update(pdh=h, pdl=l, pdc=c)
    out = {k: _r(lv[k]) for k in PRE_OPEN}
    out["cpr_width_pct"] = _r(lv["cpr_width_pct"], 3)
    out["from_session"] = prev[0].t.date().isoformat()
    return out


def session(prev: list[Bar], today: list[Bar], now: _dt.datetime | None = None) -> dict:
    """Levels and change log for today's session up to `now` (only bars that closed by then are used)."""
    if now is not None:
        today = [b for b in today if b.t + BAR <= now]
    pre = pre_open(prev)
    log = [{"t": "pre-open", "level": k, "old": None, "new": pre[k], "reason": "from the %s session" % pre["from_session"]}
           for k in PRE_OPEN]
    cur = {"day_high": None, "day_low": None, "or15_high": None, "or15_low": None, "or30_high": None,
           "or30_low": None, "vwap": None}
    side_of = {k: None for k in WATCH}          # last close above (+1) or below (-1) each pre-open level
    vw = ind.session_vwap(today)
    vside = None

    def change(t, level, new, reason):
        log.append({"t": t, "level": level, "old": cur.get(level), "new": _r(new), "reason": reason})
        cur[level] = _r(new)

    for i, b in enumerate(today):
        t = (b.t + BAR).strftime("%H:%M")
        if cur["day_high"] is None:
            change(t, "day_high", b.h, "first bar")
            change(t, "day_low", b.l, "first bar")
        else:
            if b.h > cur["day_high"]:
                change(t, "day_high", b.h, "new high of the day")
            if b.l < cur["day_low"]:
                change(t, "day_low", b.l, "new low of the day")
        end = minute_of_session(b.t) + 5
        for m in (15, 30):
            if end == m:
                rng = ind.opening_range(today[:i + 1], m)
                if rng:
                    change(t, "or%d_high" % m, rng[0], "%d-minute opening range complete" % m)
                    change(t, "or%d_low" % m, rng[1], "%d-minute opening range complete" % m)
        if vw[i] is not None:
            cur["vwap"] = _r(vw[i])
            s = 1 if b.c > vw[i] else (-1 if b.c < vw[i] else vside)
            if vside is not None and s != vside:
                log.append({"t": t, "level": "vwap", "old": None, "new": _r(vw[i]),
                            "reason": "close crossed %s VWAP" % ("above" if s > 0 else "below")})
            vside = s
        for k in WATCH:
            s = 1 if b.c > pre[k] else (-1 if b.c < pre[k] else side_of[k])
            if side_of[k] is not None and s != side_of[k]:
                log.append({"t": t, "level": k, "old": None, "new": pre[k],
                            "reason": "close %s %s" % ("above" if s > 0 else "below", k.upper())})
            side_of[k] = s
        for m in (15, 30):
            hi, lo = cur["or%d_high" % m], cur["or%d_low" % m]
            if hi is not None and end > m:
                prev_c = today[i - 1].c
                if b.c > hi >= prev_c:
                    log.append({"t": t, "level": "or%d_high" % m, "old": None, "new": hi,
                                "reason": "close above the %d-minute opening range" % m})
                if b.c < lo <= prev_c:
                    log.append({"t": t, "level": "or%d_low" % m, "old": None, "new": lo,
                                "reason": "close below the %d-minute opening range" % m})
    last = today[-1] if today else None
    return {"pre_open": pre, "current": cur, "as_of": (last.t + BAR).strftime("%Y-%m-%d %H:%M") if last else None,
            "last_close": _r(last.c) if last else None, "bars": len(today), "log": log}
