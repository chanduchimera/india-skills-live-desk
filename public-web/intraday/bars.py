"""One bar type for the whole engine, plus session helpers and resampling.

Times are naive IST datetimes holding the bar's START (Upstox and Kite convention): the 09:15 5-minute
bar covers 09:15:00 to 09:19:59 and is only known once 09:20 has passed."""

from __future__ import annotations

import datetime as _dt
from typing import Iterable, NamedTuple

OPEN = _dt.time(9, 15)
CLOSE = _dt.time(15, 30)
SESSION_MINUTES = 375


class Bar(NamedTuple):
    t: _dt.datetime
    o: float
    h: float
    l: float
    c: float
    v: float = 0.0


def minute_of_session(t: _dt.datetime) -> int:
    """Minutes since 09:15 for the bar starting at t (09:15 -> 0, 15:25 -> 370)."""
    return (t.hour * 60 + t.minute) - (OPEN.hour * 60 + OPEN.minute)


def in_session(t: _dt.datetime) -> bool:
    m = minute_of_session(t)
    return 0 <= m < SESSION_MINUTES


def by_day(bars: Iterable[Bar]) -> dict[_dt.date, list[Bar]]:
    """Session bars grouped by date, in time order. Bars outside 09:15 to 15:30 (Upstox sends a 15:35 one
    on some days) are dropped."""
    out: dict[_dt.date, list[Bar]] = {}
    for b in sorted(bars, key=lambda x: x.t):
        if in_session(b.t):
            out.setdefault(b.t.date(), []).append(b)
    return out


def resample(bars: Iterable[Bar], minutes: int) -> list[Bar]:
    """5-minute bars -> `minutes`-minute bars anchored at 09:15 (15m: 09:15, 09:30 ...; 30m: 09:15, 09:45 ...).
    A resampled bar is only known when its LAST source bar has closed: a backtest must act on it at
    t + minutes, never earlier."""
    if minutes <= 0:
        raise ValueError("minutes must be positive")
    out: list[Bar] = []
    for day, rows in by_day(bars).items():
        buckets: dict[int, list[Bar]] = {}
        for b in rows:
            buckets.setdefault(minute_of_session(b.t) // minutes, []).append(b)
        for k in sorted(buckets):
            g = buckets[k]
            start = _dt.datetime.combine(day, OPEN) + _dt.timedelta(minutes=k * minutes)
            out.append(Bar(start, g[0].o, max(x.h for x in g), min(x.l for x in g), g[-1].c, sum(x.v for x in g)))
    return out
