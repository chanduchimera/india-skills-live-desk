"""The engine's single set of indicator definitions.

Every series function returns a list aligned with its input, with None until there is enough history,
and value i uses only inputs 0..i (no look-ahead). Smoothing follows Wilder for RSI, ATR and ADX."""

from __future__ import annotations

import datetime as _dt
import math
from collections import deque
from typing import Sequence

from .bars import OPEN, Bar, by_day, minute_of_session

Series = list  # list[float | None]


def sma(values: Sequence[float], n: int) -> Series:
    out: Series = [None] * len(values)
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= n:
            s -= values[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(values: Sequence[float], n: int) -> Series:
    """Seeded with the SMA of the first n values, then alpha = 2 / (n + 1)."""
    out: Series = [None] * len(values)
    if len(values) < n:
        return out
    k = 2.0 / (n + 1)
    e = sum(values[:n]) / n
    out[n - 1] = e
    for i in range(n, len(values)):
        e = values[i] * k + e * (1 - k)
        out[i] = e
    return out


def _wilder(values: Sequence[float], n: int, start: int = 0) -> Series:
    """Wilder's average: mean of the first n values from `start`, then (prev * (n - 1) + x) / n."""
    out: Series = [None] * len(values)
    if len(values) - start < n:
        return out
    a = sum(values[start:start + n]) / n
    out[start + n - 1] = a
    for i in range(start + n, len(values)):
        a = (a * (n - 1) + values[i]) / n
        out[i] = a
    return out


def rsi(closes: Sequence[float], n: int = 14) -> Series:
    """Wilder RSI: first value at index n (needs n changes)."""
    out: Series = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = [0.0] + [max(closes[i] - closes[i - 1], 0.0) for i in range(1, len(closes))]
    losses = [0.0] + [max(closes[i - 1] - closes[i], 0.0) for i in range(1, len(closes))]
    ag, al = _wilder(gains, n, 1), _wilder(losses, n, 1)
    for i in range(n, len(closes)):
        g, l = ag[i], al[i]
        out[i] = 100.0 if l == 0 and g > 0 else 50.0 if l == 0 else 100.0 - 100.0 / (1 + g / l)
    return out


def true_range(bars: Sequence[Bar]) -> list[float]:
    """First bar: high - low; then max(h - l, |h - prev c|, |l - prev c|)."""
    out = []
    for i, b in enumerate(bars):
        if i == 0:
            out.append(b.h - b.l)
        else:
            pc = bars[i - 1].c
            out.append(max(b.h - b.l, abs(b.h - pc), abs(b.l - pc)))
    return out


def atr(bars: Sequence[Bar], n: int = 14) -> Series:
    return _wilder(true_range(bars), n)


def adx(bars: Sequence[Bar], n: int = 14) -> tuple[Series, Series, Series]:
    """Wilder ADX. -> (adx, +DI, -DI). DI from index n, ADX from index 2n - 1."""
    m = len(bars)
    adx_s: Series = [None] * m
    pdi: Series = [None] * m
    mdi: Series = [None] * m
    if m <= n:
        return adx_s, pdi, mdi
    tr = true_range(bars)
    pdm, mdm = [0.0], [0.0]
    for i in range(1, m):
        up = bars[i].h - bars[i - 1].h
        dn = bars[i - 1].l - bars[i].l
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
    s_tr, s_p, s_m = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    dx: list[float] = []
    for i in range(n, m):
        if i > n:
            s_tr = s_tr - s_tr / n + tr[i]
            s_p = s_p - s_p / n + pdm[i]
            s_m = s_m - s_m / n + mdm[i]
        p = 100 * s_p / s_tr if s_tr else 0.0
        q = 100 * s_m / s_tr if s_tr else 0.0
        pdi[i], mdi[i] = p, q
        dx.append(100 * abs(p - q) / (p + q) if p + q else 0.0)
        k = len(dx)
        if k == n:
            adx_s[i] = sum(dx) / n
        elif k > n:
            adx_s[i] = (adx_s[i - 1] * (n - 1) + dx[-1]) / n
    return adx_s, pdi, mdi


def macd(closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9) -> tuple[Series, Series, Series]:
    """-> (macd line, signal line, histogram)."""
    ef, es = ema(closes, fast), ema(closes, slow)
    line: Series = [f - s if f is not None and s is not None else None for f, s in zip(ef, es)]
    first = next((i for i, v in enumerate(line) if v is not None), None)
    sig: Series = [None] * len(closes)
    if first is not None:
        for j, v in enumerate(ema(line[first:], signal)):
            sig[first + j] = v
    hist: Series = [a - b if a is not None and b is not None else None for a, b in zip(line, sig)]
    return line, sig, hist


def bollinger(closes: Sequence[float], n: int = 20, k: float = 2.0) -> tuple[Series, Series, Series, Series]:
    """Population standard deviation. -> (mid, upper, lower, width as % of mid)."""
    mid = sma(closes, n)
    up: Series = [None] * len(closes)
    lo: Series = [None] * len(closes)
    wd: Series = [None] * len(closes)
    for i in range(n - 1, len(closes)):
        w = closes[i - n + 1:i + 1]
        sd = math.sqrt(sum((x - mid[i]) ** 2 for x in w) / n)
        up[i], lo[i] = mid[i] + k * sd, mid[i] - k * sd
        wd[i] = (up[i] - lo[i]) / mid[i] * 100 if mid[i] else None
    return mid, up, lo, wd


def supertrend(bars: Sequence[Bar], n: int = 10, mult: float = 3.0) -> tuple[Series, list[int | None]]:
    """-> (supertrend line, direction +1 up / -1 down)."""
    m = len(bars)
    line: Series = [None] * m
    d: list[int | None] = [None] * m
    a = atr(bars, n)
    fu = fl = None
    direction = 1
    for i in range(m):
        if a[i] is None:
            continue
        hl2 = (bars[i].h + bars[i].l) / 2
        bu, bl = hl2 + mult * a[i], hl2 - mult * a[i]
        pc = bars[i - 1].c if i else bars[i].c
        fu = bu if fu is None or bu < fu or pc > fu else fu
        fl = bl if fl is None or bl > fl or pc < fl else fl
        if i and line[i - 1] is not None:
            if direction == 1 and bars[i].c < fl:
                direction = -1
            elif direction == -1 and bars[i].c > fu:
                direction = 1
        line[i] = fl if direction == 1 else fu
        d[i] = direction
    return line, d


def session_vwap(bars: Sequence[Bar]) -> Series:
    """VWAP of typical price (h + l + c) / 3, reset each date. None while the day's volume is 0 (indices)."""
    out: Series = []
    day = None
    pv = vol = 0.0
    for b in bars:
        if b.t.date() != day:
            day, pv, vol = b.t.date(), 0.0, 0.0
        pv += (b.h + b.l + b.c) / 3 * b.v
        vol += b.v
        out.append(pv / vol if vol > 0 else None)
    return out


def pivots(h: float, l: float, c: float) -> dict[str, float]:
    """Classic floor pivots and CPR from the previous session's high, low, close."""
    p = (h + l + c) / 3
    bc = (h + l) / 2
    tc = 2 * p - bc
    return {"pivot": p, "bc": min(bc, tc), "tc": max(bc, tc), "cpr_width_pct": abs(tc - bc) / p * 100 if p else 0.0,
            "r1": 2 * p - l, "s1": 2 * p - h, "r2": p + (h - l), "s2": p - (h - l),
            "r3": h + 2 * (p - l), "s3": l - 2 * (h - p)}


def opening_range(day_bars: Sequence[Bar], minutes: int = 15) -> tuple[float, float] | None:
    """High and low of the bars that START before 09:15 + minutes (15m on 5-minute bars = the 09:15, 09:20
    and 09:25 bars). None when the window is incomplete. Known from 09:15 + minutes onward."""
    w = [b for b in day_bars if 0 <= minute_of_session(b.t) < minutes]
    if not w:
        return None
    step = (minute_of_session(day_bars[1].t) - minute_of_session(day_bars[0].t)) if len(day_bars) > 1 else 5
    if step <= 0 or len(w) < minutes // step:
        return None
    return max(b.h for b in w), min(b.l for b in w)


def relative_volume(bars: Sequence[Bar], days: int = 20, min_days: int = 10) -> Series:
    """Bar volume / average volume of the same time slot over the previous `days` sessions (this session
    excluded). None until `min_days` earlier sessions have that slot."""
    hist: dict[int, deque] = {}
    out: Series = []
    pending: list[tuple[int, float]] = []
    day = None
    for b in bars:
        if b.t.date() != day:
            for slot, v in pending:
                hist.setdefault(slot, deque(maxlen=days)).append(v)
            pending, day = [], b.t.date()
        slot = minute_of_session(b.t)
        h = hist.get(slot)
        avg = sum(h) / len(h) if h and len(h) >= min_days else None
        out.append(b.v / avg if avg else None)
        pending.append((slot, b.v))
    return out


def prev_day_levels(bars: Sequence[Bar]) -> dict[_dt.date, dict[str, float]]:
    """For each session after the first: the previous session's high, low, close, plus pivots/CPR."""
    days = by_day(bars)
    keys = sorted(days)
    out = {}
    for prev, cur in zip(keys, keys[1:]):
        rows = days[prev]
        h, l, c = max(b.h for b in rows), min(b.l for b in rows), rows[-1].c
        out[cur] = dict(pivots(h, l, c), pdh=h, pdl=l, pdc=c)
    return out


__all__ = ["OPEN", "sma", "ema", "rsi", "true_range", "atr", "adx", "macd", "bollinger", "supertrend",
           "session_vwap", "pivots", "opening_range", "relative_volume", "prev_day_levels"]
