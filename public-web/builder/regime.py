"""Market regime engine (daily). Labels each session from data up to that session's close only, so a decision
taken at the close or the next open may use it.

Labels (rules fixed before looking at any strategy result; they describe the market, they predict nothing):
  trend       strong_bull / weak_bull / sideways / weak_bear / strong_bear
  volatility  low / normal / high
  flags       gap_driven, choppy
Unavailable (reported, never filled in): index VWAP (index candles carry no volume) and event-driven market
(no verified historical calendar of market-wide events).

    py -m builder.regime build      # workspace/builder/regime/: regime.json.gz (all sessions), summary.json,
                                    # recent.json (dashboard)"""

from __future__ import annotations

import datetime as _dt
import gzip
import json
import statistics
import sys
from bisect import bisect_right
from pathlib import Path

from intraday import indicators as ind
from intraday import universe

from . import daily

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "workspace" / "builder" / "regime"
VERSION = "regime-v1 2026-12-25"

RULES = {
    "sideways": "ADX(14) below 20 and the 50-day average moved less than 1 % in 20 sessions",
    "direction": "bull side if at least 2 of: close > SMA 50, close > SMA 200, SMA 50 rising over 20 sessions",
    "strong_bull": "bull side, close > SMA 50 > SMA 200, ADX >= 25, at least 60 % of stocks above their SMA 50",
    "strong_bear": "bear side, close < SMA 50 < SMA 200, ADX >= 25, at most 40 % of stocks above their SMA 50",
    "weak_bull / weak_bear": "the rest of the bull / bear side",
    "volatility": "mean of the 1-year percentiles of ATR(14) % and India VIX: low <= 25, high >= 75",
    "gap_driven": "in at least 5 of the last 10 sessions NIFTY opened at least 0.5 x ATR(14) away from the "
                  "previous close",
    "choppy": "20-session efficiency ratio (net move / path) below 0.2 with volatility not low",
}


def pct_rank(window: list[float], x: float) -> float:
    """Share of window values <= x, 0-100."""
    return 100.0 * sum(1 for v in window if v <= x) / len(window)


def trailing_pct(values: list, n: int = 252, min_n: int = 126) -> list:
    out = []
    for i, x in enumerate(values):
        w = [v for v in values[max(0, i - n + 1): i + 1] if v is not None]
        out.append(round(pct_rank(w, x), 1) if x is not None and len(w) >= min_n else None)
    return out


def efficiency(closes: list[float], n: int = 20) -> list:
    out = []
    for i in range(len(closes)):
        if i < n:
            out.append(None)
            continue
        path = sum(abs(closes[j] - closes[j - 1]) for j in range(i - n + 1, i + 1))
        out.append(abs(closes[i] - closes[i - n]) / path if path else 0.0)
    return out


def breadth(stocks: dict[str, list[daily.DayBar]], days: list[_dt.date], n: int = 50,
            exclude: dict | None = None) -> tuple[dict, dict]:
    """Per day: % of stocks (with n sessions of history) closing above their n-day average, and
    advancers / decliners. Stocks are today's NIFTY 100 members (survivorship bias)."""
    above: dict[_dt.date, list[int]] = {d: [0, 0] for d in days}
    adv: dict[_dt.date, list[int]] = {d: [0, 0] for d in days}
    exclude = exclude or {}
    for s, bars in stocks.items():
        closes = [b.c for b in bars]
        ma = ind.sma(closes, n)
        skip = exclude.get(s, set())
        for i, b in enumerate(bars):
            if b.d not in above:
                continue
            if ma[i] is not None:
                above[b.d][1] += 1
                above[b.d][0] += b.c > ma[i]
            if i and b.d not in skip:
                ch = b.c - bars[i - 1].c
                adv[b.d][0] += ch > 0
                adv[b.d][1] += ch < 0
    pct = {d: (100.0 * a / t if t >= 20 else None) for d, (a, t) in above.items()}
    return pct, {d: tuple(v) for d, v in adv.items()}


def dispersion(sectors: dict[str, list[daily.DayBar]], days: list[_dt.date], n: int = 20) -> dict:
    """Cross-sectional standard deviation of the sector indices' n-session returns, in %."""
    rets: dict[_dt.date, list[float]] = {d: [] for d in days}
    for bars in sectors.values():
        for i in range(n, len(bars)):
            if bars[i].d in rets:
                rets[bars[i].d].append((bars[i].c / bars[i - n].c - 1) * 100)
    return {d: (round(statistics.pstdev(v), 2) if len(v) >= 8 else None) for d, v in rets.items()}


def classify(f: dict) -> dict:
    """One session's features -> labels. Missing inputs give None labels rather than guesses."""
    need = ("close", "sma50", "sma200", "slope50", "adx")
    if any(f.get(k) is None for k in need):
        return {"trend": None, "volatility": None, "gap_driven": None, "choppy": None}
    c, m50, m200, slope, adx = (f[k] for k in need)
    br = f.get("breadth50")
    if adx < 20 and abs(slope) < 1.0:
        trend = "sideways"
    else:
        votes = (c > m50) + (c > m200) + (slope > 0)
        if votes >= 2:
            strong = c > m50 > m200 and adx >= 25 and br is not None and br >= 60
            trend = "strong_bull" if strong else "weak_bull"
        else:
            strong = c < m50 < m200 and adx >= 25 and br is not None and br <= 40
            trend = "strong_bear" if strong else "weak_bear"
    vp = [x for x in (f.get("atr_pct_rank"), f.get("vix_rank")) if x is not None]
    vol = None
    if vp:
        v = sum(vp) / len(vp)
        vol = "low" if v <= 25 else "high" if v >= 75 else "normal"
    gap = f.get("gap_days10")
    er = f.get("er20")
    return {"trend": trend, "volatility": vol,
            "gap_driven": (gap >= 5) if gap is not None else None,
            "choppy": (er < 0.2 and vol not in (None, "low")) if er is not None else None}


def build(root: Path = daily.ROOT) -> list[dict]:
    nifty = daily.load("NIFTY50", root)
    if len(nifty) < 260:
        raise RuntimeError("NIFTY50 daily history missing: run py -m builder.daily sync")
    days = [b.d for b in nifty]
    closes = [b.c for b in nifty]
    sma50, sma200, ema20 = ind.sma(closes, 50), ind.sma(closes, 200), ind.ema(closes, 20)
    adx, _, _ = ind.adx(nifty, 14)
    atr = ind.atr(nifty, 14)
    atr_pct = [(a / c * 100) if a else None for a, c in zip(atr, closes)]
    atr_rank = trailing_pct(atr_pct)
    vix = {b.d: b.c for b in daily.load("INDIAVIX", root)}
    vix_series = [vix.get(d) for d in days]
    vix_rank = trailing_pct(vix_series)
    er = efficiency(closes)
    gapbig = [None] + [(abs(nifty[i].o / nifty[i - 1].c - 1) * nifty[i - 1].c >= 0.5 * atr[i - 1])
                       if atr[i - 1] else None for i in range(1, len(nifty))]
    stocks = {s["symbol"]: daily.load(s["symbol"], root) for s in universe.stocks()}
    ev = daily.events(root)
    br50, adv = breadth(stocks, days, 50, ev)
    br200, _ = breadth(stocks, days, 200, ev)
    sector_syms = sorted(set(universe.SECTOR_INDEX.values()))
    disp = dispersion({s: daily.load(s, root) for s in sector_syms}, days)
    rows = []
    for i, d in enumerate(days):
        g = gapbig[max(0, i - 9): i + 1]
        a, dcl = adv[d]
        f = {"d": d.isoformat(), "close": closes[i], "ema20": _r(ema20[i]), "sma50": _r(sma50[i]),
             "sma200": _r(sma200[i]),
             "slope50": _r((sma50[i] / sma50[i - 20] - 1) * 100 if i >= 20 and sma50[i] and sma50[i - 20] else None),
             "adx": _r(adx[i]), "atr_pct": _r(atr_pct[i]), "atr_pct_rank": atr_rank[i],
             "vix": vix_series[i], "vix_rank": vix_rank[i], "er20": _r(er[i], 3),
             "gap_days10": sum(1 for x in g if x) if len(g) == 10 and None not in g else None,
             "breadth50": _r(br50[d], 1), "breadth200": _r(br200[d], 1),
             "adv": a, "dec": dcl, "ad_ratio": _r(a / dcl if dcl else None), "sector_dispersion": disp[d]}
        f.update(classify(f))
        rows.append(f)
    return rows


def _r(x, n: int = 2):
    return round(x, n) if x is not None else None


def sector_regimes(day: _dt.date, root: Path = daily.ROOT, n: int = 20) -> list[dict]:
    """Per sector index on `day` (data up to that close): trend side and n-session return relative to NIFTY."""
    nifty = {b.d: b.c for b in daily.load("NIFTY50", root)}
    out = []
    for s in sorted(set(universe.SECTOR_INDEX.values())):
        bars = [b for b in daily.load(s, root) if b.d <= day]
        if len(bars) < 200 or bars[-1].d != day:
            continue
        closes = [b.c for b in bars]
        m50, m200 = ind.sma(closes, 50)[-1], ind.sma(closes, 200)[-1]
        past = bars[-1 - n].d
        rs = None
        if nifty.get(past) and nifty.get(day):
            rs = (closes[-1] / closes[-1 - n] - 1 - (nifty[day] / nifty[past] - 1)) * 100
        side = "bull" if (closes[-1] > m50) + (closes[-1] > m200) + (m50 > ind.sma(closes[:-n], 50)[-1]) >= 2 \
            else "bear"
        out.append({"sector": s, "side": side, "rs_vs_nifty_pct": _r(rs)})
    return sorted(out, key=lambda r: -(r["rs_vs_nifty_pct"] or -1e9))


class Lookup:
    """Regime on or before a date (the label known at that session's close)."""

    def __init__(self, rows: list[dict]):
        self.days = [_dt.date.fromisoformat(r["d"]) for r in rows]
        self.rows = rows

    def at(self, d: _dt.date) -> dict | None:
        i = bisect_right(self.days, d) - 1
        return self.rows[i] if i >= 0 else None


def load(out: Path = OUT) -> Lookup:
    with gzip.open(out / "regime.json.gz", "rt", encoding="utf-8") as fh:
        return Lookup(json.load(fh)["rows"])


def recent(rows: list[dict], sessions: int = 260, root: Path = daily.ROOT) -> dict:
    """Compact file for the dashboard: the latest session in full, the last year of labels, sector table."""
    keep = ("d", "close", "trend", "volatility", "gap_driven", "choppy", "adx", "breadth50", "vix")
    last = rows[-1]
    return {"version": VERSION, "asof": last["d"], "latest": last,
            "rows": [{k: r[k] for k in keep} for r in rows[-sessions:]],
            "sectors": sector_regimes(_dt.date.fromisoformat(last["d"]), root)}


def summary(rows: list[dict], horizon: int = 20) -> dict:
    """Share of sessions per label, by year, and NIFTY's next-`horizon`-session return per trend label.
    The forward return is descriptive (what followed), not a signal: the labels were not tuned on it."""
    lab = [r for r in rows if r["trend"]]
    closes = {r["d"]: r["close"] for r in rows}
    ds = [r["d"] for r in rows]
    pos = {d: i for i, d in enumerate(ds)}

    def share(key):
        cnt: dict = {}
        for r in lab:
            cnt[r[key]] = cnt.get(r[key], 0) + 1
        return {k: round(100 * v / len(lab), 1) for k, v in sorted(cnt.items(), key=lambda x: str(x[0]))}

    fwd: dict[str, list[float]] = {}
    for r in lab:
        j = pos[r["d"]] + horizon
        if j < len(ds):
            fwd.setdefault(r["trend"], []).append((closes[ds[j]] / r["close"] - 1) * 100)
    by_year: dict[str, dict] = {}
    for r in lab:
        y = by_year.setdefault(r["d"][:4], {})
        y[r["trend"]] = y.get(r["trend"], 0) + 1
    runs, prev, length = [], None, 0
    for r in lab:
        if r["trend"] == prev:
            length += 1
        else:
            if prev:
                runs.append((prev, length))
            prev, length = r["trend"], 1
    runs.append((prev, length))
    persist = {}
    for k in {t for t, _ in runs}:
        ls = [n for t, n in runs if t == k]
        persist[k] = {"spells": len(ls), "median_sessions": statistics.median(ls)}
    return {"version": VERSION, "first_labelled": lab[0]["d"] if lab else None, "sessions": len(lab),
            "trend_share_pct": share("trend"), "volatility_share_pct": share("volatility"),
            "gap_driven_pct": round(100 * sum(1 for r in lab if r["gap_driven"]) / len(lab), 1),
            "choppy_pct": round(100 * sum(1 for r in lab if r["choppy"]) / len(lab), 1),
            "persistence": persist,
            "forward_%d_sessions_pct" % horizon: {k: {"n": len(v), "mean": round(statistics.mean(v), 2),
                                                     "median": round(statistics.median(v), 2),
                                                     "up_share": round(100 * sum(1 for x in v if x > 0) / len(v), 1)}
                                                 for k, v in sorted(fwd.items())},
            "by_year": {y: {k: round(100 * v / sum(c.values())) for k, v in sorted(c.items())}
                        for y, c in sorted(by_year.items())},
            "rules": RULES,
            "unavailable": {"index_vwap": "index candles carry no volume",
                            "event_driven": "no verified historical calendar of market-wide events"},
            "bias": "breadth uses today's NIFTY 100 members for the whole history (survivorship)"}


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "build":
        print(__doc__)
        return 2
    rows = build()
    OUT.mkdir(parents=True, exist_ok=True)
    with gzip.open(OUT / "regime.json.gz", "wt", encoding="utf-8") as fh:
        json.dump({"version": VERSION, "rows": rows}, fh)
    s = summary(rows)
    (OUT / "summary.json").write_text(json.dumps(s, indent=1), encoding="utf-8")
    (OUT / "recent.json").write_text(json.dumps(recent(rows)), encoding="utf-8")
    print(json.dumps({k: s[k] for k in ("first_labelled", "sessions", "trend_share_pct", "volatility_share_pct",
                                        "gap_driven_pct", "choppy_pct", "persistence",
                                        "forward_20_sessions_pct")}, indent=1))
    print("latest:", {k: rows[-1][k] for k in ("d", "trend", "volatility", "gap_driven", "choppy", "adx",
                                               "breadth50", "vix", "slope50")})
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
