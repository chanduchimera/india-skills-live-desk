"""Small statistics helpers (stdlib only).

Samples taken from the same session are not independent, so means come with day-clustered standard
errors: each session contributes its sum and count, and the variance is computed across sessions."""

from __future__ import annotations

import math
from statistics import NormalDist
from typing import Iterable, Sequence


def z_for(conf: float = 0.90, tests: int = 1) -> float:
    """Two-sided normal quantile for `conf`, Bonferroni-adjusted for `tests` comparisons."""
    alpha = (1 - conf) / max(tests, 1)
    return NormalDist().inv_cdf(1 - alpha / 2)


def clustered_mean(groups: Iterable[Sequence[float]], z: float = 1.645) -> dict:
    """groups: one list of values per cluster (session). -> n, days, mean, se, lo, hi, hit (share > 0).
    se is the cluster-robust (CR1) standard error of the pooled mean."""
    sums, counts, pos = [], [], 0
    for g in groups:
        if g:
            sums.append(sum(g))
            counts.append(len(g))
            pos += sum(1 for v in g if v > 0)
    n, d = sum(counts), len(counts)
    if n == 0:
        return {"n": 0, "days": 0, "mean": None, "se": None, "lo": None, "hi": None, "hit": None}
    mean = sum(sums) / n
    if d < 2:
        se = None
    else:
        resid = sum((s - mean * c) ** 2 for s, c in zip(sums, counts))
        se = math.sqrt(d / (d - 1) * resid) / n
    lo = mean - z * se if se is not None else None
    hi = mean + z * se if se is not None else None
    return {"n": n, "days": d, "mean": mean, "se": se, "lo": lo, "hi": hi, "hit": pos / n}


def corr(x: Sequence[float], y: Sequence[float]) -> float | None:
    n = len(x)
    if n < 3:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    sxx = sum((a - mx) ** 2 for a in x)
    syy = sum((b - my) ** 2 for b in y)
    if sxx <= 0 or syy <= 0:
        return None
    return sxy / math.sqrt(sxx * syy)


def beta(y: Sequence[float], x: Sequence[float]) -> float | None:
    n = len(x)
    if n < 3:
        return None
    mx, my = sum(x) / n, sum(y) / n
    sxx = sum((a - mx) ** 2 for a in x)
    return sum((a - mx) * (b - my) for a, b in zip(x, y)) / sxx if sxx > 0 else None


def residuals(y: Sequence[float], x: Sequence[float]) -> list[float]:
    b = beta(y, x) or 0.0
    n = len(x)
    mx, my = sum(x) / n, sum(y) / n
    a = my - b * mx
    return [v - (a + b * u) for u, v in zip(x, y)]


def r2_two(y: Sequence[float], x1: Sequence[float], x2: Sequence[float]) -> float | None:
    """R-squared of y on x1 and x2 (with intercept)."""
    n = len(y)
    if n < 5:
        return None
    m = [sum(v) / n for v in (y, x1, x2)]
    yc = [v - m[0] for v in y]
    a = [v - m[1] for v in x1]
    b = [v - m[2] for v in x2]
    saa = sum(v * v for v in a)
    sbb = sum(v * v for v in b)
    sab = sum(u * v for u, v in zip(a, b))
    say = sum(u * v for u, v in zip(a, yc))
    sby = sum(u * v for u, v in zip(b, yc))
    syy = sum(v * v for v in yc)
    det = saa * sbb - sab * sab
    if det <= 0 or syy <= 0:
        return None
    ba = (say * sbb - sby * sab) / det
    bb = (sby * saa - say * sab) / det
    return (ba * say + bb * sby) / syy


def median(xs: Sequence[float]) -> float | None:
    s = sorted(xs)
    n = len(s)
    if not n:
        return None
    return s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2


def quantile(xs: Sequence[float], q: float) -> float | None:
    s = sorted(xs)
    if not s:
        return None
    k = (len(s) - 1) * q
    f = math.floor(k)
    c = min(f + 1, len(s) - 1)
    return s[f] + (s[c] - s[f]) * (k - f)


def rnd(x, d: int = 3):
    return None if x is None else round(x, d)
