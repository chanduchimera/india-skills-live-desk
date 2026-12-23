"""Price-action pattern detectors on one session of 5-minute bars.

A detector returns events (i, side, name): the pattern is complete at the CLOSE of bar i, so any trade
can start no earlier than the open of bar i + 1. Detectors only read bars 0..i and the context known
before the session (previous day levels, previous daily ATR). Signals are limited to bars starting
09:30 to 14:25 so the next-bar entry is at or before 14:30."""

from __future__ import annotations

import datetime as _dt
from typing import NamedTuple, Sequence

from .bars import Bar, minute_of_session

FIRST_SIGNAL = 15        # minutes after 09:15: the 09:30 bar
LAST_SIGNAL = 310        # the 14:25 bar (entry at 14:30)
COOLDOWN = 6             # bars between repeats of the same pattern and side
OR_BARS = 3              # 15-minute opening range on 5-minute bars
VWAP_RUN = 6             # closes on one side of VWAP before a reclaim / rejection counts

NAMES = {
    "orb": "Opening range breakout",
    "pdh_pdl": "Previous day high / low break",
    "retest": "Breakout and retest",
    "sr_reject": "Support / resistance rejection",
    "sweep": "Liquidity sweep",
    "false_break": "False breakout",
    "engulfing": "Engulfing candle",
    "inside_bar": "Inside bar breakout",
    "structure": "Higher-high/higher-low or lower-high/lower-low",
    "vwap_reclaim": "VWAP reclaim / loss",
    "vwap_reject": "VWAP rejection / support",
}


class Ctx(NamedTuple):
    pdh: float
    pdl: float
    pdc: float
    r1: float
    s1: float
    atr: float                       # previous sessions' daily ATR (rupees)
    vwap: Sequence[float | None]     # session VWAP per bar of this day


class Event(NamedTuple):
    i: int
    side: int      # +1 long, -1 short
    name: str


def _ok(day: Sequence[Bar], i: int) -> bool:
    m = minute_of_session(day[i].t)
    return FIRST_SIGNAL <= m <= LAST_SIGNAL and i + 1 < len(day)


def detect(day: Sequence[Bar], ctx: Ctx) -> list[Event]:
    if len(day) <= OR_BARS + 1 or ctx.atr <= 0:
        return []
    a = ctx.atr
    out: list[Event] = []
    last: dict[tuple[str, int], int] = {}

    def fire(i: int, side: int, name: str, once: bool = False) -> None:
        k = (name, side)
        if k in last and (once or i - last[k] < COOLDOWN):
            return
        if _ok(day, i):
            last[k] = i
            out.append(Event(i, side, name))

    orh = max(b.h for b in day[:OR_BARS])
    orl = min(b.l for b in day[:OR_BARS])
    opened_above_pdh = day[0].o > ctx.pdh
    opened_below_pdl = day[0].o < ctx.pdl
    breaks: list[tuple[int, int, float]] = []      # (bar, side, level) of first breakouts, for retest / false break
    seen_break: set[tuple[str, int]] = set()
    swings_h: list[float] = []
    swings_l: list[float] = []
    low_so_far = min(b.l for b in day[:OR_BARS])
    high_so_far = max(b.h for b in day[:OR_BARS])

    for i in range(OR_BARS, len(day)):
        b, p = day[i], day[i - 1]
        rng = b.h - b.l
        # opening range and previous-day level breaks (first close beyond, once a day)
        for name, lvl_up, lvl_dn, skip_up, skip_dn in (("orb", orh, orl, False, False),
                                                       ("pdh_pdl", ctx.pdh, ctx.pdl, opened_above_pdh, opened_below_pdl)):
            if not skip_up and (name, 1) not in seen_break and b.c > lvl_up and p.c <= lvl_up:
                seen_break.add((name, 1))
                breaks.append((i, 1, lvl_up))
                fire(i, 1, name, once=True)
            if not skip_dn and (name, -1) not in seen_break and b.c < lvl_dn and p.c >= lvl_dn:
                seen_break.add((name, -1))
                breaks.append((i, -1, lvl_dn))
                fire(i, -1, name, once=True)
        # retest of a broken level within 12 bars, and false breakouts within 3 bars
        for k, side, lvl in breaks:
            if k == i:
                continue
            if side == 1:
                if i - k <= 12 and b.l <= lvl + 0.1 * a and b.c > lvl:
                    fire(i, 1, "retest", once=True)
                if i - k <= 3 and b.c < lvl:
                    fire(i, -1, "false_break", once=True)
            else:
                if i - k <= 12 and b.h >= lvl - 0.1 * a and b.c < lvl:
                    fire(i, -1, "retest", once=True)
                if i - k <= 3 and b.c > lvl:
                    fire(i, 1, "false_break", once=True)
        # rejection at resistance (PDH, R1) from below / support (PDL, S1) from above
        if rng > 0:
            for lvl in (ctx.pdh, ctx.r1):
                if p.c < lvl and b.h >= lvl - 0.05 * a and b.c < lvl and (b.h - max(b.o, b.c)) >= 0.5 * rng:
                    fire(i, -1, "sr_reject", once=True)
            for lvl in (ctx.pdl, ctx.s1):
                if p.c > lvl and b.l <= lvl + 0.05 * a and b.c > lvl and (min(b.o, b.c) - b.l) >= 0.5 * rng:
                    fire(i, 1, "sr_reject", once=True)
        # liquidity sweep: takes out the day's (or yesterday's) extreme, closes back inside in the far half
        if i >= 9 and rng > 0:
            ref_l = min(low_so_far, ctx.pdl) if low_so_far <= ctx.pdl + 0.25 * a else low_so_far
            ref_h = max(high_so_far, ctx.pdh) if high_so_far >= ctx.pdh - 0.25 * a else high_so_far
            if b.l < ref_l and b.c > ref_l and (b.c - b.l) >= 0.6 * rng:
                fire(i, 1, "sweep")
            if b.h > ref_h and b.c < ref_h and (b.h - b.c) >= 0.6 * rng:
                fire(i, -1, "sweep")
        # engulfing with a body of at least 0.08 daily ATR
        body, pbody = abs(b.c - b.o), abs(p.c - p.o)
        if body >= 0.08 * a and body > pbody:
            if p.c < p.o and b.c > b.o and b.o <= p.c and b.c >= p.o:
                fire(i, 1, "engulfing")
            if p.c > p.o and b.c < b.o and b.o >= p.c and b.c <= p.o:
                fire(i, -1, "engulfing")
        # inside bar breakout: mother m, inside bar m+1, first close beyond the mother within 3 bars
        for m in range(max(0, i - 4), i - 1):
            mo, ins = day[m], day[m + 1]
            if ins.h < mo.h and ins.l > mo.l and all(mo.l <= x.c <= mo.h for x in day[m + 2:i]):
                if b.c > mo.h:
                    fire(i, 1, "inside_bar")
                elif b.c < mo.l:
                    fire(i, -1, "inside_bar")
        # swing structure: pivot at i-2 with two bars each side, confirmed now
        if i >= 4:
            q = day[i - 2]
            if q.h > max(day[i - 4].h, day[i - 3].h, day[i - 1].h, b.h):
                swings_h.append(q.h)
                if len(swings_h) >= 2 and len(swings_l) >= 2 and swings_h[-1] < swings_h[-2] and swings_l[-1] < swings_l[-2]:
                    fire(i, -1, "structure")
            if q.l < min(day[i - 4].l, day[i - 3].l, day[i - 1].l, b.l):
                swings_l.append(q.l)
                if len(swings_l) >= 2 and len(swings_h) >= 2 and swings_l[-1] > swings_l[-2] and swings_h[-1] > swings_h[-2]:
                    fire(i, 1, "structure")
        # VWAP reclaim / loss after a run of closes on the other side; rejection / support on a touch
        v = ctx.vwap[i] if i < len(ctx.vwap) else None
        if v is not None and i >= VWAP_RUN:
            prev = [(day[j].c, ctx.vwap[j]) for j in range(i - VWAP_RUN, i)]
            if all(w is not None for _, w in prev):
                below = all(c < w for c, w in prev)
                above = all(c > w for c, w in prev)
                if below and b.c > v:
                    fire(i, 1, "vwap_reclaim")
                if above and b.c < v:
                    fire(i, -1, "vwap_reclaim")
                if below and b.h >= v and b.c < v:
                    fire(i, -1, "vwap_reject")
                if above and b.l <= v and b.c > v:
                    fire(i, 1, "vwap_reject")
        low_so_far = min(low_so_far, b.l)
        high_so_far = max(high_so_far, b.h)
    return sorted(out)


def flat_index(day: Sequence[Bar], flat_by: _dt.time) -> int:
    """Index of the bar whose OPEN closes every position (the first bar starting at or after flat_by), or
    the last bar when the session ends earlier."""
    for j, b in enumerate(day):
        if b.t.time() >= flat_by:
            return j
    return len(day) - 1
