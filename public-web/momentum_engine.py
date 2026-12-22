"""NIFTY 100 momentum engine: analyse every stock on its own, rank them, keep only the best calls.

Daily bars (Yahoo, with volume) for each NIFTY 100 stock, Nifty 50 and India VIX. For each stock:
trend (EMA 9/20/50/200, ADX, swing structure), RSI 14, MACD, 20-day rolling VWAP, ATR, volume,
support / resistance zones from confirmed swing pivots, breakout / breakdown / retest / pullback /
reversal patterns, relative strength against Nifty and against its sector, momentum acceleration,
and an entry / stop / target plan whose stop sits behind structure (never inside daily noise).

Two layers, because the backtests disagree with intuition:
  * Momentum rank (0-100): trend strength, 12-1 and 6-1 month relative strength, sector strength and
    volume. Over 10 years, sharp 2-day dips in stocks ranked 60+ returned about three times as much
    per trade as dips in lower-ranked stocks. CALLS are those "leader dips" (the Equity swing rules
    in swing_signals.py, restricted to leaders, capped per day and per sector).
  * Pattern setups (breakout, retest, pullback, reversal, breakdown) get a full plan and an
    8-factor score, but on 2022-2026 data they had no edge after costs, so they are shown as SETUP
    with their measured record, never as calls.
"""

from __future__ import annotations

import bisect
import csv
import io
import json
import os
import statistics
import time as _time
import urllib.parse
import urllib.request
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import swing_signals as sw

IST = timezone(timedelta(hours=5, minutes=30))
HERE = Path(__file__).resolve().parent
UNIVERSE_URL = "https://niftyindices.com/IndexConstituent/ind_nifty100list.csv"
UNIVERSE_FILE = HERE / "data" / "ind_nifty100list.csv"
JOURNAL = Path(os.environ.get("MOMENTUM_JOURNAL") or
               Path(os.environ.get("PUBLIC_WEB_WORKSPACE", HERE / "workspace")) / "momentum_journal.json")
BENCHMARK, VIX = "^NSEI", "^INDIAVIX"
BHAV_URL = "https://nsearchives.nseindia.com/products/content/sec_bhavdata_full_{:%d%m%Y}.csv"

# Momentum rank weights (sum 100). Price momentum lives inside relative strength (12-1 / 6-1 month returns).
RANK_WEIGHTS = {"trend": 40, "relative_strength": 35, "sector": 15, "volume": 10}
# Setup score weights, in the priority order of the brief (sum 100).
WEIGHTS = {"trend": 20, "relative_strength": 18, "momentum": 15, "volume": 12, "breakout": 12,
           "sector": 8, "market": 8, "reward_risk": 7}
DIP_CFG = {k: v for k, v in sw.SEGMENTS["equity"]["instruments"]["RELIANCE"].items() if k != "yahoo"}
DIP_COST = sw.SEGMENTS["equity"]["cost_pct"]

RULES: dict[str, Any] = {
    "min_rank": 60,           # momentum rank a stock needs before its dip becomes a call
    "min_score": 70,          # setup score for a SETUP (neutral market adds 5)
    "max_calls": 10,          # per day, across the whole universe (tighter caps cut the edge in backtest)
    "max_per_sector": 3,
    "min_turnover_cr": 25.0,  # 20-day average traded value, ₹ crore
    "min_rr": 1.8,            # reward to first target after capping it below overhead resistance
    "max_ext_atr": 2.5,       # no chasing: close at most this many ATRs beyond the 20-day EMA
    "stop_atr_min": 1.0,      # stop at least 1 daily ATR away (below that is noise)
    "stop_atr_max": 2.5,      # structure stop further than this = poor location, no call
    "t1_r": 2.0, "t2_r": 3.0,
    "max_days": 15, "trail_atr": 3.0,
    "cost_pct": 0.2,          # round-trip costs + slippage, cash delivery
    "allow_short": False,     # short setups lost in both halves of the test; F&O / intraday only if enabled
}

PATTERN_BASE = {"Breakout": 85, "Retest": 92, "Trend pullback": 75, "Reversal": 55,
                "Breakdown": 85, "Retest (short)": 92, "Rally into resistance": 75, "Reversal (short)": 55}
PIVOT_K = 3
WARMUP = 210

# --------------------------------------------------------------------------- data

_BARS: dict[str, tuple[float, list]] = {}
_UNI: dict[str, Any] = {"at": 0.0, "rows": []}
_BHAV: dict[str, dict[str, float]] = {}


def _market_open(now: datetime | None = None) -> bool:
    now = now or datetime.now(IST)
    return now.weekday() < 5 and (9, 15) <= (now.hour, now.minute) <= (15, 30)


def _get(url: str, timeout: int = 30) -> bytes:
    err: Exception | None = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "*/*"})
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except Exception as e:  # noqa: BLE001
            err = e
            _time.sleep(1 + attempt)
    raise RuntimeError(f"{url}: {err}")


def fetch_bars(symbol: str, rng: str = "3y") -> list[tuple]:
    """Daily (date, open, high, low, close, volume) from Yahoo, oldest first."""
    key = f"{symbol}|{rng}"
    hit = _BARS.get(key)
    if hit and _time.time() - hit[0] < (300 if _market_open() else 6 * 3600):
        return hit[1]
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}"
           f"?range={rng}&interval=1d&includePrePost=false")
    res = json.loads(_get(url))["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    out: list[tuple] = []
    for i, ts in enumerate(res.get("timestamp") or []):
        o, h, l, c, v = (q[k][i] for k in ("open", "high", "low", "close", "volume"))
        if None in (o, h, l, c):
            continue
        d = datetime.fromtimestamp(ts, IST).date()
        if out and out[-1][0] == d:
            p = out[-1]
            out[-1] = (d, p[1], max(p[2], h), min(p[3], l), c, max(p[5], v or 0))
        else:
            out.append((d, o, h, l, c, v or 0))
    _BARS[key] = (_time.time(), out)
    return out


def _fetch_many(symbols: list[str], rng: str) -> dict[str, list]:
    def one(s: str):
        try:
            return s, fetch_bars(s, rng)
        except Exception:  # noqa: BLE001
            return s, None
    with ThreadPoolExecutor(8) as ex:
        return {s: b for s, b in ex.map(one, symbols) if b}


def load_universe() -> list[dict[str, str]]:
    """NIFTY 100 constituents with their NSE industry; falls back to the bundled snapshot."""
    if _UNI["rows"] and _time.time() - _UNI["at"] < 86400:
        return _UNI["rows"]
    text = None
    try:
        raw = _get(UNIVERSE_URL, timeout=20).decode("utf-8", "replace")
        if "Symbol" in raw and len(raw.splitlines()) > 90:
            text = raw
            UNIVERSE_FILE.parent.mkdir(parents=True, exist_ok=True)
            UNIVERSE_FILE.write_text(raw, encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass
    if text is None:
        text = UNIVERSE_FILE.read_text(encoding="utf-8")
    rows = [{"symbol": r["Symbol"].strip(), "name": r["Company Name"].strip(), "sector": r["Industry"].strip()}
            for r in csv.DictReader(io.StringIO(text)) if (r.get("Symbol") or "").strip()]
    _UNI.update(at=_time.time(), rows=rows)
    return rows


def delivery_pct(days: list[date]) -> dict[str, list[float | None]]:
    """Delivery % per symbol for the given trading days (NSE bhavcopy); missing days give None."""
    def one(d: date):
        k = d.isoformat()
        if k not in _BHAV:
            try:
                raw = _get(BHAV_URL.format(d), timeout=20).decode("utf-8", "replace")
                m: dict[str, float] = {}
                for r in csv.DictReader(io.StringIO(raw.replace(", ", ","))):
                    if (r.get("SERIES") or "").strip() == "EQ":
                        try:
                            m[r["SYMBOL"].strip()] = float(r["DELIV_PER"])
                        except (TypeError, ValueError):
                            pass
                _BHAV[k] = m
            except Exception:  # noqa: BLE001
                return k, None
        return k, _BHAV[k]
    with ThreadPoolExecutor(5) as ex:
        books = dict(ex.map(one, days))
    out: dict[str, list[float | None]] = defaultdict(list)
    syms = set().union(*[set(b) for b in books.values() if b]) if any(books.values()) else set()
    for s in syms:
        out[s] = [(books.get(d.isoformat()) or {}).get(s) for d in days]
    return out


# --------------------------------------------------------------------------- indicators

def ema(xs: list[float], p: int) -> list:
    out: list = [None] * len(xs)
    if len(xs) < p:
        return out
    k, e = 2 / (p + 1), sum(xs[:p]) / p
    out[p - 1] = e
    for i in range(p, len(xs)):
        e = xs[i] * k + e * (1 - k)
        out[i] = e
    return out


def rsi(c: list[float], p: int = 14) -> list:
    n = len(c)
    out: list = [None] * n
    if n <= p:
        return out
    g = sum(max(c[i] - c[i - 1], 0) for i in range(1, p + 1)) / p
    lo = sum(max(c[i - 1] - c[i], 0) for i in range(1, p + 1)) / p
    out[p] = 100.0 if lo == 0 else 100 - 100 / (1 + g / lo)
    for i in range(p + 1, n):
        d = c[i] - c[i - 1]
        g = (g * (p - 1) + max(d, 0)) / p
        lo = (lo * (p - 1) + max(-d, 0)) / p
        out[i] = 100.0 if lo == 0 else 100 - 100 / (1 + g / lo)
    return out


def _true_range(h: list, l: list, c: list) -> list:
    return [h[0] - l[0]] + [max(h[i] - l[i], abs(h[i] - c[i - 1]), abs(l[i] - c[i - 1])) for i in range(1, len(c))]


def atr(h: list, l: list, c: list, p: int = 14) -> list:
    tr, n = _true_range(h, l, c), len(c)
    out: list = [None] * n
    if n < p:
        return out
    a = sum(tr[:p]) / p
    out[p - 1] = a
    for i in range(p, n):
        a = (a * (p - 1) + tr[i]) / p
        out[i] = a
    return out


def adx(h: list, l: list, c: list, p: int = 14) -> list:
    n = len(c)
    out: list = [None] * n
    if n < 2 * p + 1:
        return out
    tr = _true_range(h, l, c)
    pdm, ndm = [0.0] * n, [0.0] * n
    for i in range(1, n):
        up, dn = h[i] - h[i - 1], l[i - 1] - l[i]
        pdm[i] = up if up > dn and up > 0 else 0.0
        ndm[i] = dn if dn > up and dn > 0 else 0.0
    s_tr, s_p, s_n = sum(tr[1:p + 1]), sum(pdm[1:p + 1]), sum(ndm[1:p + 1])
    dx: list = [None] * n
    for i in range(p, n):
        if i > p:
            s_tr, s_p, s_n = s_tr - s_tr / p + tr[i], s_p - s_p / p + pdm[i], s_n - s_n / p + ndm[i]
        pdi = 100 * s_p / s_tr if s_tr else 0.0
        ndi = 100 * s_n / s_tr if s_tr else 0.0
        dx[i] = 100 * abs(pdi - ndi) / (pdi + ndi) if pdi + ndi else 0.0
    a = sum(dx[p:2 * p]) / p
    out[2 * p - 1] = a
    for i in range(2 * p, n):
        a = (a * (p - 1) + dx[i]) / p
        out[i] = a
    return out


def macd(c: list[float]) -> tuple[list, list, list]:
    e12, e26 = ema(c, 12), ema(c, 26)
    line = [a - b if a is not None and b is not None else None for a, b in zip(e12, e26)]
    start = 25
    sig = [None] * start + ema([x for x in line[start:]], 9)
    hist = [a - b if a is not None and b is not None else None for a, b in zip(line, sig)]
    return line, sig, hist


def rolling_vwap(h: list, l: list, c: list, v: list, p: int = 20) -> list:
    n = len(c)
    out: list = [None] * n
    pv = [(h[i] + l[i] + c[i]) / 3 * v[i] for i in range(n)]
    for i in range(p - 1, n):
        sv = sum(v[i - p + 1:i + 1])
        out[i] = sum(pv[i - p + 1:i + 1]) / sv if sv else None
    return out


def _rolling_extreme(xs: list, p: int, fn) -> list:
    """fn of xs[i-p:i] (the p bars before i, excluding i)."""
    return [fn(xs[i - p:i]) if i >= p else None for i in range(len(xs))]


class Series:
    """One instrument's bars plus every indicator series, computed once."""

    def __init__(self, symbol: str, bars: list[tuple], sector: str = "", name: str = ""):
        self.symbol, self.sector, self.name = symbol, sector, name
        self.bars = bars
        self.d = [b[0] for b in bars]
        self.o = [b[1] for b in bars]
        self.h = [b[2] for b in bars]
        self.l = [b[3] for b in bars]
        self.c = [b[4] for b in bars]
        self.v = [float(b[5] or 0) for b in bars]
        self.idx = {d: i for i, d in enumerate(self.d)}
        self.e9, self.e20, self.e50, self.e200 = (ema(self.c, p) for p in (9, 20, 50, 200))
        self.rsi = rsi(self.c)
        self.atr = atr(self.h, self.l, self.c)
        self.adx = adx(self.h, self.l, self.c)
        self.macd, self.macd_sig, self.macd_hist = macd(self.c)
        self.vwap = rolling_vwap(self.h, self.l, self.c, self.v)
        self.hi20 = _rolling_extreme(self.h, 20, max)
        self.lo20 = _rolling_extreme(self.l, 20, min)
        n, k = len(self.c), PIVOT_K
        self.ph = [j for j in range(k, n - k) if self.h[j] == max(self.h[j - k:j + k + 1])]
        self.pl = [j for j in range(k, n - k) if self.l[j] == min(self.l[j - k:j + k + 1])]
        self.dip = sw._indicators([b[:5] for b in bars], DIP_CFG) if n > 1 else {}

    def roc(self, i: int, p: int) -> float | None:
        return self.c[i] / self.c[i - p] - 1 if i >= p and self.c[i - p] else None

    def pivots_before(self, i: int, lookback: int = 150) -> tuple[list[int], list[int]]:
        """Swing highs / lows confirmed by bar i (a pivot needs PIVOT_K bars after it)."""
        cut = i - PIVOT_K
        hs = self.ph[bisect.bisect_left(self.ph, i - lookback):bisect.bisect_right(self.ph, cut)]
        ls = self.pl[bisect.bisect_left(self.pl, i - lookback):bisect.bisect_right(self.pl, cut)]
        return hs, ls


def rank_inputs(s: Series, i: int) -> dict[str, Any] | None:
    """The cheap per-stock inputs of the momentum rank (used live and across 10 years of backtest)."""
    if i < 60 or s.adx[i] is None or s.e200[i] is None:
        return None
    avg_v50 = sum(s.v[i - 50:i]) / 50
    return {
        "adx": s.adx[i],
        "align3": sum((s.c[i] > s.e50[i], s.e20[i] > s.e50[i], s.e50[i] > s.e200[i])),
        "m12": s.c[i - 21] / s.c[i - 252] - 1 if i >= 252 else None,
        "m6": s.c[i - 21] / s.c[i - 126] - 1 if i >= 126 else None,
        "vol_5_50": (sum(s.v[i - 4:i + 1]) / 5) / avg_v50 if avg_v50 else 1.0,
        "turnover_cr": sum(s.c[j] * s.v[j] for j in range(i - 20, i)) / 20 / 1e7,
    }


def momentum_rank(inputs: dict[str, dict], sectors: dict[str, str]) -> dict[str, dict[str, float]]:
    """Cross-sectional momentum rank 0-100 per symbol, with its parts."""
    m12 = [x["m12"] for x in inputs.values() if x["m12"] is not None]
    m6 = [x["m6"] for x in inputs.values() if x["m6"] is not None]
    by_sec: dict[str, list[float]] = defaultdict(list)
    for sym, x in inputs.items():
        if x["m6"] is not None:
            by_sec[sectors[sym]].append(x["m6"])
    sec_med = {k: statistics.median(v) for k, v in by_sec.items()}
    sec_vals = list(sec_med.values())
    out = {}
    for sym, x in inputs.items():
        p12 = _pct_rank(x["m12"], m12) if x["m12"] is not None else 50.0
        p6 = _pct_rank(x["m6"], m6) if x["m6"] is not None else 50.0
        parts = {
            "trend": 0.5 * min(x["adx"], 50) / 50 * 100 + 0.5 * x["align3"] / 3 * 100,
            "relative_strength": 0.6 * p12 + 0.4 * p6,
            "sector": _pct_rank(sec_med[sectors[sym]], sec_vals) if sectors[sym] in sec_med else 50.0,
            "volume": min(100.0, x["vol_5_50"] / 1.5 * 100),
        }
        parts = {k: round(v, 1) for k, v in parts.items()}
        parts["total"] = round(sum(parts[k] * w for k, w in RANK_WEIGHTS.items()) / 100, 1)
        parts["m12_pct"], parts["m6_pct"] = round(p12, 1), round(p6, 1)
        out[sym] = parts
    return out


def dip_plan(s: Series, i: int) -> dict[str, Any] | None:
    """Leader-dip trigger (Equity swing rules): above the 200-day average and 2-day RSI under the threshold."""
    d = s.dip
    if not d or d["trend"][i] is None or d["rsi"][i] is None or d["atr"][i] is None or d["exit"][i] is None:
        return None
    c = s.c[i]
    if not (c > d["trend"][i] and d["rsi"][i] < DIP_CFG["rsi"]):
        return None
    stop = c - DIP_CFG["stop_atr"] * d["atr"][i]
    exit_ma = d["exit"][i]
    return {
        "ok": True, "side": "BUY", "entry": round(c, 2), "stop": round(stop, 2),
        "stop_pct": round((c - stop) / c * 100, 2), "rsi2": round(d["rsi"][i], 1),
        "sma200": round(d["trend"][i], 2), "exit_ma": round(exit_ma, 2),
        "target1": round(exit_ma, 2) if exit_ma > c else None,
        "rr": round((exit_ma - c) / (c - stop), 2) if exit_ma > c else None,
        "management": (f"Sell at the first close above the {DIP_CFG['exit_ma']}-day average (now {exit_ma:.2f}) "
                       f"or after {DIP_CFG['max_days']} trading days; safety stop {DIP_CFG['stop_atr']:.0f} ATR "
                       f"below entry. High win rate, small reward per trade: size by the stop, not by conviction."),
    }


def simulate_dip(s: Series, i: int) -> dict[str, Any] | None:
    """Same exits as swing_signals.simulate: stop, close above the exit average, or the time limit."""
    d = s.dip
    entry = s.c[i]
    stop = entry - DIP_CFG["stop_atr"] * d["atr"][i]
    for j in range(i + 1, len(s.c)):
        if s.l[j] <= stop:
            x, why = min(s.o[j], stop), "stop"
        elif s.c[j] > d["exit"][j]:
            x, why = s.c[j], "exit average"
        elif j - i >= DIP_CFG["max_days"]:
            x, why = s.c[j], "time"
        else:
            continue
        ret = (x / entry - 1) * 100 - DIP_COST
        return {"entry": round(entry, 2), "exit": round(x, 2), "exit_date": str(s.d[j]), "reason": why,
                "days": j - i, "ret_pct": round(ret, 2), "R": round(ret / ((entry - stop) / entry * 100), 3)}
    if i + 1 >= len(s.c):
        return None
    ret = (s.c[-1] / entry - 1) * 100 - DIP_COST
    return {"open": True, "entry": round(entry, 2), "now": round(s.c[-1], 2), "days": len(s.c) - 1 - i,
            "ret_pct": round(ret, 2), "R": round(ret / ((entry - stop) / entry * 100), 3)}


def nifty_above_200(nifty: Series, ni: int) -> bool:
    t = nifty.dip["trend"][ni] if nifty.dip else None
    return t is not None and nifty.c[ni] > t


# --------------------------------------------------------------------------- per-stock analysis

def zones(s: Series, i: int) -> list[dict[str, Any]]:
    """Support / resistance zones: swing pivots clustered within half an ATR."""
    hs, ls = s.pivots_before(i)
    pts = sorted([(s.h[j], j) for j in hs] + [(s.l[j], j) for j in ls])
    tol = 0.5 * (s.atr[i] or 0)
    out: list[dict[str, Any]] = []
    for px, j in pts:
        if out and px - out[-1]["hi"] <= tol:
            z = out[-1]
            z["hi"], z["touches"], z["last"] = px, z["touches"] + 1, max(z["last"], j)
            z["sum"] += px
        else:
            out.append({"lo": px, "hi": px, "touches": 1, "last": j, "sum": px})
    for z in out:
        z["level"] = round(z.pop("sum") / z["touches"], 2)
        z["lo"], z["hi"] = round(z["lo"], 2), round(z["hi"], 2)
        z["age"] = i - z.pop("last")
    return out


def structure(s: Series, i: int) -> str:
    hs, ls = s.pivots_before(i)
    if len(hs) < 2 or len(ls) < 2:
        return "unclear"
    h1, h2, l1, l2 = s.h[hs[-2]], s.h[hs[-1]], s.l[ls[-2]], s.l[ls[-1]]
    if h2 > h1 and l2 > l1:
        return "higher highs & higher lows"
    if h2 < h1 and l2 < l1:
        return "lower highs & lower lows"
    return "mixed"


def divergence(s: Series, i: int) -> str | None:
    hs, ls = s.pivots_before(i, 60)
    if len(ls) >= 2:
        a, b = ls[-2], ls[-1]
        if s.l[b] < s.l[a] and (s.rsi[b] or 0) > (s.rsi[a] or 0) + 2:
            return "bullish"
    if len(hs) >= 2:
        a, b = hs[-2], hs[-1]
        if s.h[b] > s.h[a] and (s.rsi[b] or 100) < (s.rsi[a] or 100) - 2:
            return "bearish"
    return None


def features(s: Series, i: int, vol_scale: float = 1.0) -> dict[str, Any] | None:
    """Everything about one stock on bar i that does not need the rest of the universe."""
    if i < WARMUP or s.atr[i] is None or s.e200[i] is None or s.adx[i] is None or s.macd_hist[i - 2] is None:
        return None
    c, a = s.c[i], s.atr[i]
    e9, e20, e50, e200 = s.e9[i], s.e20[i], s.e50[i], s.e200[i]
    slope50 = e50 / s.e50[i - 10] - 1
    avg_v20 = sum(s.v[i - 20:i]) / 20
    avg_v50 = sum(s.v[i - 50:i]) / 50
    v_now = s.v[i] * vol_scale
    up_v = sum(s.v[j] for j in range(i - 19, i + 1) if s.c[j] > s.c[j - 1])
    dn_v = sum(s.v[j] for j in range(i - 19, i + 1) if s.c[j] < s.c[j - 1])
    roc10_now, roc10_prev = s.roc(i, 10), s.roc(i - 5, 10)
    hist = s.macd_hist
    rng = s.h[i] - s.l[i]
    st = structure(s, i)
    bull = c > e50 and e20 > e50 and e50 > e200 and slope50 > 0 and st != "lower highs & lower lows"
    bear = c < e50 and e20 < e50 and e50 < e200 and slope50 < 0 and st != "higher highs & higher lows"
    f = {
        "date": s.d[i], "price": c, "atr": a, "atr_pct": a / c * 100,
        "ema9": e9, "ema20": e20, "ema50": e50, "ema200": e200, "slope50_pct": slope50 * 100,
        "align_long": sum((c > e9, e9 > e20, e20 > e50, e50 > e200, c > e200)),
        "align_short": sum((c < e9, e9 < e20, e20 < e50, e50 < e200, c < e200)),
        "adx": s.adx[i], "structure": st,
        "trend": "bullish" if bull else ("bearish" if bear else "sideways"),
        "rsi": s.rsi[i], "macd": s.macd[i], "macd_signal": s.macd_sig[i], "macd_hist": hist[i],
        "hist_rising": hist[i] > hist[i - 1] > hist[i - 2], "hist_falling": hist[i] < hist[i - 1] < hist[i - 2],
        "vwap20": s.vwap[i],
        "vol_ratio": v_now / avg_v20 if avg_v20 else 0.0,
        "vol_5_50": (sum(s.v[i - 4:i]) + v_now) / 5 / avg_v50 if avg_v50 else 0.0,
        "updown_vol": up_v / dn_v if dn_v else 3.0,
        "turnover_cr": sum(s.c[j] * s.v[j] for j in range(i - 20, i)) / 20 / 1e7,
        "roc20": s.roc(i, 20), "roc60": s.roc(i, 60), "roc120": s.roc(i, 120),
        "accel": (roc10_now - roc10_prev) if roc10_now is not None and roc10_prev is not None else 0.0,
        "hi20": s.hi20[i], "lo20": s.lo20[i],
        "hi252": max(s.h[max(0, i - 251):i + 1]), "lo252": min(s.l[max(0, i - 251):i + 1]),
        "close_loc": (c - s.l[i]) / rng if rng else 0.5,
        "ext_atr": (c - e20) / a,
        "divergence": divergence(s, i),
        "rank_in": rank_inputs(s, i),
    }
    f["momentum_state"] = _momentum_state(f)
    return f


def _momentum_state(f: dict[str, Any]) -> str:
    side = 1 if f["trend"] == "bullish" else (-1 if f["trend"] == "bearish" else (1 if (f["roc20"] or 0) >= 0 else -1))
    weak = ((side == 1 and (f["hist_falling"] or f["divergence"] == "bearish" or f["rsi"] > 75)) or
            (side == -1 and (f["hist_rising"] or f["divergence"] == "bullish" or f["rsi"] < 25)))
    strong = side * f["accel"] > 0 and ((side == 1 and f["hist_rising"]) or (side == -1 and f["hist_falling"]))
    return "weakening" if weak else ("accelerating" if strong else "steady")


def patterns(s: Series, i: int, f: dict[str, Any]) -> list[dict[str, Any]]:
    """Confirmed setups on bar i, long and short. Each carries the level its stop hangs on."""
    c, a, out = s.c[i], f["atr"], []
    hi20, lo20 = f["hi20"], f["lo20"]
    base_ok_long = f["trend"] == "bullish" or (c > f["ema200"] and f["slope50_pct"] >= 0)
    base_ok_short = f["trend"] == "bearish" or (c < f["ema200"] and f["slope50_pct"] <= 0)

    if base_ok_long and c > hi20 and f["vol_ratio"] >= 1.5 and f["close_loc"] >= 0.6:
        out.append({"name": "Breakout", "side": 1, "level": hi20, "stop_ref": hi20 - 0.5 * a,
                    "text": f"Closed above the 20-day high {hi20:.2f} on {f['vol_ratio']:.1f}x volume"})
    if base_ok_short and c < lo20 and f["vol_ratio"] >= 1.5 and f["close_loc"] <= 0.4:
        out.append({"name": "Breakdown", "side": -1, "level": lo20, "stop_ref": lo20 + 0.5 * a,
                    "text": f"Closed below the 20-day low {lo20:.2f} on {f['vol_ratio']:.1f}x volume"})

    for b in range(i - 12, i - 2):
        if b < 21 or s.hi20[b] is None:
            continue
        lvl = s.hi20[b]
        if f["trend"] == "bullish" and s.c[b] > lvl and s.v[b] >= 1.3 * (sum(s.v[b - 20:b]) / 20):
            lows = min(s.l[b + 1:i + 1])
            if lows <= lvl + 0.5 * a and min(s.c[b + 1:i + 1]) >= lvl - 0.25 * a and c > lvl and c > s.c[i - 1]:
                out.append({"name": "Retest", "side": 1, "level": lvl, "stop_ref": lows - 0.25 * a,
                            "text": f"Broke out {i - b} days ago above {lvl:.2f}, pulled back to it and held"})
                break
        lvl = s.lo20[b]
        if f["trend"] == "bearish" and s.c[b] < lvl and s.v[b] >= 1.3 * (sum(s.v[b - 20:b]) / 20):
            highs = max(s.h[b + 1:i + 1])
            if highs >= lvl - 0.5 * a and max(s.c[b + 1:i + 1]) <= lvl + 0.25 * a and c < lvl and c < s.c[i - 1]:
                out.append({"name": "Retest (short)", "side": -1, "level": lvl, "stop_ref": highs + 0.25 * a,
                            "text": f"Broke down {i - b} days ago below {lvl:.2f}, rallied back to it and failed"})
                break

    e20 = f["ema20"]
    if (f["trend"] == "bullish" and min(s.l[i - 2:i + 1]) <= e20 + 0.25 * a and c > e20 and c > s.c[i - 1]
            and 40 <= f["rsi"] <= 62):
        out.append({"name": "Trend pullback", "side": 1, "level": e20, "stop_ref": min(s.l[i - 2:i + 1]) - 0.25 * a,
                    "text": f"Uptrend dipped to the 20-day EMA {e20:.2f} and turned up (RSI reset to {f['rsi']:.0f})"})
    if (f["trend"] == "bearish" and max(s.h[i - 2:i + 1]) >= e20 - 0.25 * a and c < e20 and c < s.c[i - 1]
            and 38 <= f["rsi"] <= 60):
        out.append({"name": "Rally into resistance", "side": -1, "level": e20,
                    "stop_ref": max(s.h[i - 2:i + 1]) + 0.25 * a,
                    "text": f"Downtrend bounced into the 20-day EMA {e20:.2f} and turned down"})

    below = sum(1 for j in range(i - 10, i) if s.c[j] < s.e20[j])
    above = sum(1 for j in range(i - 10, i) if s.c[j] > s.e20[j])
    hs, ls = s.pivots_before(i, 60)
    if (c > e20 and s.c[i - 1] <= s.e20[i - 1] and below >= 6 and c > f["ema200"] and ls
            and (f["divergence"] == "bullish" or (f["macd_hist"] > 0 >= s.macd_hist[i - 1]))):
        out.append({"name": "Reversal", "side": 1, "level": e20, "stop_ref": min(s.l[ls[-1]], min(s.l[i - 3:i + 1])) - 0.25 * a,
                    "text": "Reclaimed the 20-day EMA after a pullback, with "
                            + ("bullish RSI divergence" if f["divergence"] == "bullish" else "MACD turning up")})
    if (c < e20 and s.c[i - 1] >= s.e20[i - 1] and above >= 6 and c < f["ema200"] and hs
            and (f["divergence"] == "bearish" or (f["macd_hist"] < 0 <= s.macd_hist[i - 1]))):
        out.append({"name": "Reversal (short)", "side": -1, "level": e20,
                    "stop_ref": max(s.h[hs[-1]], max(s.h[i - 3:i + 1])) + 0.25 * a,
                    "text": "Lost the 20-day EMA after a bounce, with "
                            + ("bearish RSI divergence" if f["divergence"] == "bearish" else "MACD turning down")})
    return out


def watch_setup(f: dict[str, Any]) -> str | None:
    """Not a call: a stock coiling just under its breakout level in an uptrend."""
    if f["trend"] == "bullish" and f["hi20"] and 0 <= f["hi20"] - f["price"] <= f["atr"] and f["vol_ratio"] < 1.5:
        return f"Coiling within 1 ATR under the 20-day high {f['hi20']:.2f}; a breakout needs a close above it on volume"
    if f["trend"] == "bearish" and f["lo20"] and 0 <= f["price"] - f["lo20"] <= f["atr"] and f["vol_ratio"] < 1.5:
        return f"Pressing within 1 ATR of the 20-day low {f['lo20']:.2f}; a breakdown needs a close below it on volume"
    return None


def trade_plan(s: Series, i: int, f: dict[str, Any], pat: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any]:
    """Entry / stop / targets for a pattern. Returns {'ok': False, 'why': ...} when the location is poor."""
    sd, entry, a = pat["side"], f["price"], f["atr"]
    dist = sd * (entry - pat["stop_ref"])
    if dist > rules["stop_atr_max"] * a:
        return {"ok": False, "why": f"structure stop {dist / a:.1f} ATR away (max {rules['stop_atr_max']}): poor location"}
    dist = max(dist, rules["stop_atr_min"] * a)
    stop = entry - sd * dist
    t1, t2 = entry + sd * rules["t1_r"] * dist, entry + sd * rules["t2_r"] * dist
    zs = zones(s, i)
    ahead = [z for z in zs if sd * (z["level"] - entry) > 0.25 * a and z["touches"] >= 2
             and not (pat["name"] in ("Breakout", "Breakdown") and abs(z["level"] - pat["level"]) <= 0.5 * a)]
    extreme = f["hi252"] if sd == 1 else f["lo252"]
    obstacle = min(ahead, key=lambda z: sd * (z["level"] - entry))["level"] if ahead else None
    if sd * (extreme - entry) > 0.25 * a and (obstacle is None or sd * (extreme - obstacle) < 0):
        obstacle = extreme
    capped = False
    if obstacle is not None and sd * (obstacle - t1) < 0:
        t1, capped = obstacle - sd * 0.1 * a, True
    rr = sd * (t1 - entry) / dist
    if sd * (t2 - t1) < 0:
        t2 = t1
    if not (sd * (entry - stop) > 0 and sd * (t1 - entry) > 0 and sd * (t2 - t1) >= 0):
        return {"ok": False, "why": "levels not in order (stop / entry / target)"}
    supports = sorted((z for z in zs if z["level"] < entry), key=lambda z: -z["level"])[:2]
    resists = sorted((z for z in zs if z["level"] > entry), key=lambda z: z["level"])[:2]
    return {
        "ok": True, "side": "BUY" if sd == 1 else "SELL", "entry": round(entry, 2),
        "buy_zone": [round(entry, 2), round(entry + sd * 0.3 * a, 2)],
        "stop": round(stop, 2), "stop_pct": round(dist / entry * 100, 2), "stop_atr": round(dist / a, 2),
        "target1": round(t1, 2), "target2": round(t2, 2), "rr": round(rr, 2), "rr_t2": round(sd * (t2 - entry) / dist, 2),
        "obstacle": round(obstacle, 2) if obstacle is not None else None, "t1_capped": capped,
        "supports": [z["level"] for z in supports], "resistances": [z["level"] for z in resists],
        "management": (f"Book half at T1, move the stop to entry, trail the rest {rules['trail_atr']:.0f} ATR "
                       f"behind the best price; exit everything at T2 or after {rules['max_days']} trading days."),
    }


# --------------------------------------------------------------------------- cross-section + scoring

def _pct_rank(v: float, vals: list[float]) -> float:
    if len(vals) < 2:
        return 50.0
    return 100.0 * sum(1 for x in vals if x < v) / (len(vals) - 1)


def market_context(nifty: Series, ni: int, feats: dict[str, dict], vix: float | None) -> dict[str, Any]:
    c, e50, e200 = nifty.c[ni], nifty.e50[ni], nifty.e200[ni]
    breadth = 100.0 * sum(1 for f in feats.values() if f["price"] > f["ema50"]) / max(len(feats), 1)
    if (c < e50 and c < e200) or breadth < 30:
        regime = "bear"
    elif c > e50 > e200 and breadth >= 50:
        regime = "bull"
    else:
        regime = "neutral"
    return {"regime": regime, "nifty": round(c, 2), "nifty_ema50": round(e50, 2), "nifty_ema200": round(e200, 2),
            "nifty_above_200dma": nifty_above_200(nifty, ni),
            "breadth_above_ema50": round(breadth, 1), "vix": round(vix, 2) if vix else None,
            "nifty_roc20": nifty.roc(ni, 20), "nifty_roc60": nifty.roc(ni, 60)}


def cross_section(feats: dict[str, dict], series: dict[str, Series], mkt: dict[str, Any]) -> None:
    """Adds relative strength, sector strength and universe percentiles to every feature dict."""
    n20, n60 = mkt["nifty_roc20"] or 0.0, mkt["nifty_roc60"] or 0.0
    by_sector: dict[str, list[float]] = defaultdict(list)
    for sym, f in feats.items():
        f["rs20"] = (f["roc20"] or 0) - n20
        f["rs60"] = (f["roc60"] or 0) - n60
        f["rs_combo"] = 0.4 * f["rs20"] + 0.6 * f["rs60"]
        f["mom_combo"] = 0.5 * (f["roc20"] or 0) + 0.3 * (f["roc60"] or 0) + 0.2 * (f["roc120"] or 0)
        by_sector[series[sym].sector].append(f["roc20"] or 0)
    sec_med = {k: statistics.median(v) for k, v in by_sector.items()}
    sec_vals = list(sec_med.values())
    rs_vals = [f["rs_combo"] for f in feats.values()]
    mom_vals = [f["mom_combo"] for f in feats.values()]
    for sym, f in feats.items():
        sec = series[sym].sector
        f["sector"] = sec
        f["sector_roc20"] = sec_med[sec]
        f["rs_sector20"] = (f["roc20"] or 0) - sec_med[sec]
        f["sector_pct"] = _pct_rank(sec_med[sec], sec_vals)
        f["rs_pct"] = _pct_rank(f["rs_combo"], rs_vals)
        f["mom_pct"] = _pct_rank(f["mom_combo"], mom_vals)


def score(f: dict[str, Any], sd: int, pat: dict[str, Any] | None, plan: dict[str, Any] | None,
          mkt: dict[str, Any]) -> dict[str, float]:
    long = sd == 1
    align = f["align_long"] if long else f["align_short"]
    trend = min(100.0, align * 12 + max(0.0, min(40.0, (f["adx"] - 15) * 1.6)))
    rs = f["rs_pct"] if long else 100 - f["rs_pct"]
    rs = min(100.0, rs + (10 if (f["rs_sector20"] > 0) == long else 0))
    mom = f["mom_pct"] if long else 100 - f["mom_pct"]
    mom += {"accelerating": 10, "weakening": -20}.get(f["momentum_state"], 0)
    mom -= 15 if sd * f["ext_atr"] > 2 else 0
    flow = f["updown_vol"] if long else (1 / f["updown_vol"] if f["updown_vol"] else 3)
    vol = (0.5 * min(100, f["vol_ratio"] / 2 * 100) + 0.3 * min(100, f["vol_5_50"] / 1.5 * 100)
           + 0.2 * min(100, flow / 1.5 * 100))
    dl = f.get("delivery")
    if dl and dl.get("latest") is not None and dl.get("avg") is not None:
        vol += 5 if dl["latest"] > max(dl["avg"], 45) else (-5 if dl["latest"] < dl["avg"] * 0.8 else 0)
    brk = 0.0
    if pat:
        loc = f["close_loc"] if long else 1 - f["close_loc"]
        brk = PATTERN_BASE.get(pat["name"], 50) + (loc - 0.5) * 30 + (10 if f["vol_ratio"] >= 2 else 0)
    sector = f["sector_pct"] if long else 100 - f["sector_pct"]
    regime = mkt["regime"]
    market = ({"bull": 100, "neutral": 60, "bear": 10} if long else {"bear": 100, "neutral": 50, "bull": 10})[regime]
    if mkt.get("vix") and mkt["vix"] > 22:
        market -= 20
    rr = min(100.0, max(0.0, (plan["rr"] - 1) / 2 * 100)) if plan and plan.get("ok") else 0.0
    parts = {"trend": trend, "relative_strength": rs, "momentum": mom, "volume": vol, "breakout": brk,
             "sector": sector, "market": market, "reward_risk": rr}
    parts = {k: round(max(0.0, min(100.0, v)), 1) for k, v in parts.items()}
    parts["total"] = round(sum(parts[k] * w for k, w in WEIGHTS.items()) / 100, 1)
    return parts


def gates(f: dict[str, Any], sd: int, plan: dict[str, Any] | None, sc: dict[str, float], mkt: dict[str, Any],
          rules: dict[str, Any]) -> list[str]:
    """Every reason this setup may not be a call; empty list = it may."""
    why = []
    long = sd == 1
    if f["turnover_cr"] < rules["min_turnover_cr"]:
        why.append(f"turnover ₹{f['turnover_cr']:.0f} cr < ₹{rules['min_turnover_cr']:.0f} cr")
    if long and mkt["regime"] == "bear":
        why.append("market regime is bearish: no new longs")
    if not long and (mkt["regime"] == "bull" or not rules["allow_short"]):
        why.append("market regime is bullish: no shorts")
    if long and not (50 <= f["rsi"] <= 75):
        why.append(f"RSI {f['rsi']:.0f} outside 50–75")
    if not long and not (25 <= f["rsi"] <= 50):
        why.append(f"RSI {f['rsi']:.0f} outside 25–50")
    if sd * f["ext_atr"] > rules["max_ext_atr"]:
        why.append(f"extended {sd * f['ext_atr']:.1f} ATR from the 20-day EMA: do not chase")
    if f["momentum_state"] == "weakening":
        why.append("momentum weakening (MACD fading / divergence / RSI extreme)")
    if (f["rs20"] < 0) if long else (f["rs20"] > 0):
        why.append("lagging Nifty over 20 days" if long else "outperforming Nifty over 20 days")
    if plan is None or not plan.get("ok"):
        why.append((plan or {}).get("why") or "no confirmed pattern")
    elif plan["rr"] < rules["min_rr"]:
        why.append(f"reward:risk {plan['rr']} to first target (resistance {plan['obstacle']}) < {rules['min_rr']}")
    need = rules["min_score"] + (5 if mkt["regime"] == "neutral" else 0)
    if sc["total"] < need:
        why.append(f"score {sc['total']} < {need}")
    return why


def evaluate(series: dict[str, Series], nifty: Series, day: date, rules: dict[str, Any] | None = None,
             vix: float | None = None, vol_scale: float = 1.0, enrich: dict[str, dict] | None = None) -> dict[str, Any]:
    """Analyse every stock on `day`, then pick the calls. Used by both the live scan and the backtest."""
    rules = rules or RULES
    ni = nifty.idx.get(day)
    if ni is None or ni < WARMUP:
        return {"market": None, "rows": [], "calls": []}
    feats: dict[str, dict] = {}
    for sym, s in series.items():
        i = s.idx.get(day)
        if i is None:
            continue
        f = features(s, i, vol_scale)
        if f:
            if enrich and sym in enrich:
                f.update(enrich[sym])
            feats[sym] = f
    if len(feats) < 10:
        return {"market": None, "rows": [], "calls": []}
    mkt = market_context(nifty, ni, feats, vix)
    cross_section(feats, series, mkt)
    ranks = momentum_rank({sym: f["rank_in"] for sym, f in feats.items()}, {sym: series[sym].sector for sym in feats})

    rows = []
    for sym, f in feats.items():
        s = series[sym]
        i = s.idx[day]
        f["rank"] = ranks[sym]
        best = None
        for pat in patterns(s, i, f):
            plan = trade_plan(s, i, f, pat, rules)
            sc = score(f, pat["side"], pat, plan, mkt)
            fails = gates(f, pat["side"], plan, sc, mkt, rules)
            cand = {"pattern": pat, "plan": plan, "score": sc, "fails": fails}
            if best is None or (not fails, sc["total"]) > (not best["fails"], best["score"]["total"]):
                best = cand
        side = (best["pattern"]["side"] if best else
                (1 if f["trend"] == "bullish" else -1 if f["trend"] == "bearish" else (1 if f["rs20"] >= 0 else -1)))
        sc = best["score"] if best else score(f, side, None, None, mkt)
        dip = dip_plan(s, i)
        dip_fails = []
        if dip:
            if not mkt["nifty_above_200dma"]:
                dip_fails.append("Nifty below its 200-day average: no new dip buys")
            if f["rank"]["total"] < rules["min_rank"]:
                dip_fails.append(f"momentum rank {f['rank']['total']} < {rules['min_rank']}: not a leader")
            if f["turnover_cr"] < rules["min_turnover_cr"]:
                dip_fails.append(f"turnover ₹{f['turnover_cr']:.0f} cr < ₹{rules['min_turnover_cr']:.0f} cr")
        rows.append({"symbol": sym, "name": s.name, "f": f, "side": side, "score": sc, "best": best,
                     "dip": dip, "dip_fails": dip_fails, "watch": watch_setup(f) if not best else None})

    calls, per_sector = [], defaultdict(int)
    for r in sorted((r for r in rows if r["dip"] and not r["dip_fails"]), key=lambda r: -r["f"]["rank"]["total"]):
        sec = r["f"]["sector"]
        if len(calls) >= rules["max_calls"]:
            r["dip_fails"].append(f"not in today's top {rules['max_calls']} by momentum rank")
        elif per_sector[sec] >= rules["max_per_sector"]:
            r["dip_fails"].append(f"already {rules['max_per_sector']} calls in {sec}")
        else:
            per_sector[sec] += 1
            r["is_call"] = True
            calls.append(r)
    for r in rows:
        r["verdict"] = ("CALL" if r.get("is_call") else
                        "SETUP" if r["best"] and not r["best"]["fails"] else
                        "WATCH" if r["dip"] or (r["best"] and r["score"]["total"] >= 55) or r["watch"] else "AVOID")
    order = {"CALL": 3, "SETUP": 2, "WATCH": 1, "AVOID": 0}
    rows.sort(key=lambda r: (-order[r["verdict"]], -r["f"]["rank"]["total"]))
    return {"market": mkt, "rows": rows, "calls": calls}


# --------------------------------------------------------------------------- live scan

def _load_series(rng: str = "3y") -> tuple[dict[str, Series], Series, Series | None, list[str]]:
    uni = load_universe()
    yahoo = {u["symbol"]: u["symbol"] + ".NS" for u in uni}
    data = _fetch_many(list(yahoo.values()) + [BENCHMARK, VIX], rng)
    if BENCHMARK not in data:
        raise RuntimeError("Nifty 50 bars unavailable from Yahoo")
    series, missing = {}, []
    for u in uni:
        bars = data.get(yahoo[u["symbol"]])
        if bars and len(bars) > WARMUP + 5:
            series[u["symbol"]] = Series(u["symbol"], bars, u["sector"], u["name"])
        else:
            missing.append(u["symbol"])
    vix = Series(VIX, data[VIX]) if VIX in data else None
    return series, Series(BENCHMARK, data[BENCHMARK]), vix, missing


def _patch_live(series: dict[str, Series], today: date) -> tuple[bool, float]:
    """Replace today's last price with Groww live LTP; returns (patched, volume projection factor)."""
    now = datetime.now(IST)
    if not _market_open(now):
        return False, 1.0
    try:
        import groww
        live = groww.stock_ltp(list(series))
    except Exception:  # noqa: BLE001
        return False, 1.0
    patched = False
    for sym, px in (live or {}).items():
        s = series.get(sym)
        if not s or not px or s.d[-1] != today:
            continue
        d, o, h, l, _c, v = s.bars[-1]
        s.bars[-1] = (d, o, max(h, px), min(l, px), px, v)
        series[sym] = Series(sym, s.bars, s.sector, s.name)
        patched = True
    elapsed = (now.hour * 60 + now.minute) - (9 * 60 + 15)
    return patched, 375 / max(min(elapsed, 375), 15)


def _news_flags(symbols: list[str]) -> dict[str, dict[str, Any]]:
    """Recent filings / headlines for the final calls only, via the india-news skill."""
    if not symbols:
        return {}
    try:
        from skill_runner import SKILLS, run_skill
        res = run_skill(SKILLS["news"], ["--symbols", *symbols, "--hours", "72", "--all", "--dry-run",
                                         "--no-moves", "--json"], timeout=120)
        items = (res.get("json") or {}).get("items") or []
    except Exception as e:  # noqa: BLE001
        return {s: {"checked": False, "note": f"news check failed: {e}"} for s in symbols}
    out: dict[str, dict[str, Any]] = {s: {"checked": True, "items": [], "risk": False} for s in symbols}
    for it in items:
        sym = (it.get("ticker") or "").upper()
        if sym not in out:
            continue
        tags = set(it.get("tags") or [])
        out[sym]["items"].append({"title": it.get("title"), "time": it.get("time_ist"), "link": it.get("link"),
                                  "tags": sorted(tags), "important": bool(it.get("important"))})
        if tags & {"risk", "regulatory"}:
            out[sym]["risk"] = True
    for v in out.values():
        v["items"] = v["items"][:4]
    return out


def _delivery_enrich(series: dict[str, Series], days: list[date]) -> dict[str, dict]:
    try:
        dp = delivery_pct(days)
    except Exception:  # noqa: BLE001
        return {}
    out = {}
    for sym in series:
        vals = [x for x in dp.get(sym, []) if x is not None]
        if len(vals) >= 2:
            out[sym] = {"delivery": {"latest": vals[-1], "avg": round(sum(vals[:-1]) / len(vals[:-1]), 1),
                                     "days": len(vals)}}
    return out


def _row_view(r: dict[str, Any]) -> dict[str, Any]:
    f, b = r["f"], r["best"]
    def rd(x, n=2):
        return round(x, n) if isinstance(x, (int, float)) else x
    out = {
        "symbol": r["symbol"], "name": r["name"], "sector": f["sector"], "verdict": r["verdict"],
        "side": "BUY" if r["side"] == 1 else "SELL", "score": r["score"]["total"],
        "scores": {k: v for k, v in r["score"].items() if k != "total"},
        "price": rd(f["price"]), "trend": f["trend"], "structure": f["structure"],
        "ema": {"9": rd(f["ema9"]), "20": rd(f["ema20"]), "50": rd(f["ema50"]), "200": rd(f["ema200"])},
        "rsi": rd(f["rsi"], 1), "macd_hist": rd(f["macd_hist"], 3), "vwap20": rd(f["vwap20"]),
        "atr_pct": rd(f["atr_pct"]), "adx": rd(f["adx"], 1), "vol_ratio": rd(f["vol_ratio"]),
        "vol_5_50": rd(f["vol_5_50"]), "updown_vol": rd(f["updown_vol"]), "turnover_cr": rd(f["turnover_cr"], 0),
        "roc20_pct": rd((f["roc20"] or 0) * 100), "roc60_pct": rd((f["roc60"] or 0) * 100),
        "rs20_pct": rd(f["rs20"] * 100), "rs60_pct": rd(f["rs60"] * 100), "rs_sector20_pct": rd(f["rs_sector20"] * 100),
        "sector_roc20_pct": rd(f["sector_roc20"] * 100), "momentum": f["momentum_state"],
        "divergence": f["divergence"], "ext_atr": rd(f["ext_atr"]), "delivery": f.get("delivery"),
        "from_52w_high_pct": rd((f["hi252"] - f["price"]) / f["hi252"] * 100),
        "rank": f["rank"]["total"], "rank_parts": {k: v for k, v in f["rank"].items() if k != "total"},
    }
    if r["dip"]:
        out["dip"] = r["dip"]
        out["dip_blocked_by"] = r["dip_fails"]
    if b:
        out["pattern"] = b["pattern"]["name"]
        out["pattern_text"] = b["pattern"]["text"]
        out["plan"] = b["plan"] if b["plan"].get("ok") else None
        out["blocked_by"] = b["fails"]
    elif r["watch"]:
        out["watch"] = r["watch"]
    return out


def _call_view(r: dict[str, Any], mkt: dict[str, Any]) -> dict[str, Any]:
    v = _row_view(r)
    f, rk, dp = r["f"], r["f"]["rank"], r["dip"]
    v["plan"] = dp
    v["pattern"] = "Leader dip"
    v["why"] = [
        f"Momentum rank {rk['total']}/100 (needs {RULES['min_rank']}): trend {rk['trend']:.0f}, "
        f"relative strength {rk['relative_strength']:.0f} (12-month top {100 - rk['m12_pct']:.0f}%), "
        f"sector {rk['sector']:.0f}, volume {rk['volume']:.0f}",
        f"Sharp 2-day dip: 2-day RSI {dp['rsi2']} while above the 200-day average {dp['sma200']}",
        f"Trend {f['trend']} ({f['structure']}), ADX {f['adx']:.0f}; RSI 14 {f['rsi']:.0f}",
        f"Market: Nifty {mkt['nifty']} above its 200-day average; regime {mkt['regime']}, "
        f"{mkt['breadth_above_ema50']}% of NIFTY 100 above the 50-day EMA",
    ]
    if r["best"]:
        v["why"].append(f"Also a {r['best']['pattern']['name'].lower()} setup: {r['best']['pattern']['text']}")
    if f.get("delivery"):
        v["why"].append(f"Delivery {f['delivery']['latest']:.0f}% vs {f['delivery']['avg']:.0f}% average of prior days")
    v["how"] = ("Cash / delivery, bought near the close (15:15–15:25) or at tomorrow's open if it is still near "
                "the signal price. Exit on a close above the exit average, at the stop, or at the time limit.")
    v["confidence"] = "high" if rk["total"] >= 70 else "medium"
    return v


_SCAN: dict[str, Any] = {"at": 0.0, "data": None}


def scan(force: bool = False, news: bool = True, delivery: bool = True) -> dict[str, Any]:
    if _SCAN["data"] and not force and _time.time() - _SCAN["at"] < (300 if _market_open() else 1800):
        return _SCAN["data"]
    now = datetime.now(IST)
    series, nifty, vix_s, missing = _load_series()
    day = nifty.d[-1]
    live, vol_scale = _patch_live(series, now.date()) if day == now.date() else (False, 1.0)
    enrich = _delivery_enrich(series, [d for d in nifty.d[-6:] if d < now.date() or not _market_open(now)][-5:]) \
        if delivery else {}
    vix = vix_s.c[-1] if vix_s else None
    res = evaluate(series, nifty, day, RULES, vix, vol_scale if live else 1.0, enrich)
    if res["market"] is None:
        raise RuntimeError("not enough data to evaluate")
    mkt = res["market"]
    calls = [_call_view(r, mkt) for r in res["calls"]]
    flags = _news_flags([c["symbol"] for c in calls]) if news and calls else {}
    demoted = {c["symbol"] for c in calls if (flags.get(c["symbol"]) or {}).get("risk")}
    for c in calls:
        c["news"] = flags.get(c["symbol"])
    calls = [c for c in calls if c["symbol"] not in demoted]
    rows = [_row_view(r) for r in res["rows"]]
    for row in rows:
        if row["symbol"] in flags:
            row["news"] = flags[row["symbol"]]
        if row["symbol"] in demoted:
            row["verdict"] = "WATCH"
            row.setdefault("blocked_by", []).append("risk / regulatory news in the last 72 hours")
    out = {
        "ok": True, "as_of": now.strftime("%Y-%m-%d %H:%M"), "bar_date": str(day),
        "price_source": "Groww live + Yahoo daily" if live else "Yahoo daily",
        "volume_note": ("Market open: today's volume is projected to a full session from the time elapsed; "
                        "confirm breakouts at the close.") if live else None,
        "market": {k: (round(v * 100, 2) if k.startswith("nifty_roc") and v is not None else v) for k, v in mkt.items()},
        "universe": len(series) + len(missing), "analysed": len(res["rows"]), "missing": missing,
        "calls": calls,
        "setups": [r for r in rows if r["verdict"] == "SETUP"],
        "leaders": sorted(rows, key=lambda r: -r["rank"])[:15],
        "watch": [r for r in rows if r["verdict"] == "WATCH"][:25],
        "rows": rows, "weights": WEIGHTS, "rank_weights": RANK_WEIGHTS, "rules": RULES, "dip_rules": DIP_CFG,
        "when": ("Market open: calls use the live price. Act near the close (15:15–15:25) if the call still holds "
                 "at that time." if live else
                 "Calls are from the last daily close. Enter at tomorrow's open only if the price is still close "
                 "to the signal price."),
    }
    if not live:
        try:
            record_calls(out)
        except Exception:  # noqa: BLE001
            pass
    _SCAN.update(at=_time.time(), data=out)
    return out


def analyse(symbol: str) -> dict[str, Any]:
    """Full single-stock analysis from the latest scan (runs one if needed)."""
    data = scan()
    sym = symbol.upper()
    for r in data["rows"]:
        if r["symbol"] == sym:
            return {"ok": True, "market": data["market"], "as_of": data["as_of"], **r}
    return {"ok": False, "error": f"{sym} is not in the NIFTY 100 universe or had no data"}


# --------------------------------------------------------------------------- backtest

def simulate(s: Series, i: int, plan: dict[str, Any], rules: dict[str, Any]) -> dict[str, Any] | None:
    """Enter at the next open (skip gaps through the stop or more than 0.3 ATR past the zone),
    book half at T1 and move the stop to entry, trail the rest, exit at T2 / stop / time."""
    sd = 1 if plan["side"] == "BUY" else -1
    n = len(s.c)
    if i + 1 >= n:
        return None
    a = s.atr[i]
    o1 = s.o[i + 1]
    stop, t1, t2 = plan["stop"], plan["target1"], plan["target2"]
    if sd * (o1 - stop) <= 0:
        return {"skipped": "opened through the stop"}
    if sd * (o1 - plan["buy_zone"][1]) > 0:
        return {"skipped": "opened beyond the buy zone"}
    entry = o1
    risk = sd * (entry - stop)
    if risk <= 0 or sd * (t1 - entry) <= 0:
        return {"skipped": "entry beyond target"}
    left, realised, half, best = 1.0, 0.0, False, entry
    exit_px, why, j = None, None, i + 1
    for j in range(i + 1, n):
        o, hi, lo, cl = s.o[j], s.h[j], s.l[j], s.c[j]
        adverse = lo if sd == 1 else hi
        if sd * (adverse - stop) <= 0:
            exit_px = stop if j == i + 1 or sd * (o - stop) > 0 else o
            why = "stop" if not half else ("breakeven" if stop == entry else "trail")
            break
        fav = hi if sd == 1 else lo
        if not half and sd * (fav - t1) >= 0:
            realised += 0.5 * sd * (t1 - entry) / risk
            left, half = 0.5, True
            stop = entry
        if half and sd * (fav - t2) >= 0:
            exit_px, why = t2, "target 2"
            break
        best = max(best, hi) if sd == 1 else min(best, lo)
        if half:
            trail = best - sd * rules["trail_atr"] * a
            stop = max(stop, trail) if sd == 1 else min(stop, trail)
        if j - i >= rules["max_days"]:
            exit_px, why = cl, "time"
            break
    if exit_px is None:
        return {"open": True, "entry": round(entry, 2), "days": n - 1 - i,
                "R": round(realised + left * sd * (s.c[-1] - entry) / risk, 2)}
    r = realised + left * sd * (exit_px - entry) / risk - rules["cost_pct"] / 100 * entry / risk
    return {"entry": round(entry, 2), "exit": round(exit_px, 2), "exit_date": str(s.d[j]), "reason": why,
            "days": j - i, "R": round(r, 3), "half_at_t1": half,
            "ret_pct": round(r * risk / entry * 100, 2)}


def _stats(trades: list[dict[str, Any]]) -> dict[str, Any]:
    rs = [t["R"] for t in trades]
    if not rs:
        return {"trades": 0}
    wins = [r for r in rs if r > 0]
    loss = [r for r in rs if r <= 0]
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = min(dd, eq - peak)
    h = len(rs) // 2 or 1
    return {"trades": len(rs), "win_rate": round(len(wins) / len(rs) * 100, 1),
            "avg_R": round(sum(rs) / len(rs), 3), "total_R": round(sum(rs), 1),
            "profit_factor": round(sum(wins) / -sum(loss), 2) if loss and sum(loss) else None,
            "avg_win_R": round(sum(wins) / len(wins), 2) if wins else None,
            "avg_loss_R": round(sum(loss) / len(loss), 2) if loss else None,
            "max_drawdown_R": round(dd, 1),
            "avg_ret_pct": round(sum(t["ret_pct"] for t in trades) / len(trades), 2),
            "first_half_avg_R": round(sum(rs[:h]) / h, 3),
            "second_half_avg_R": round(sum(rs[h:]) / max(len(rs) - h, 1), 3)}


_BT: dict[str, Any] = {"at": 0.0, "data": None}


def backtest(force: bool = False) -> dict[str, Any]:
    """Record of the calls (leader dips, 10 years) and of the pattern setups (walk-forward, 3 years)."""
    if _BT["data"] and not force and _time.time() - _BT["at"] < 12 * 3600:
        return _BT["data"]
    out = {"ok": True, "calls": backtest_calls(), "setups": backtest_setups()}
    _BT.update(at=_time.time(), data=out)
    return out


def backtest_calls(rules: dict[str, Any] | None = None, rng: str = "10y") -> dict[str, Any]:
    """Every day: find 2-day-RSI dips (Nifty above its 200-day average), take the ones in stocks
    ranked >= min_rank, top max_calls by rank, at most max_per_sector per sector. Baseline = every dip."""
    rules = rules or RULES
    uni = load_universe()
    data = _fetch_many([u["symbol"] + ".NS" for u in uni] + [BENCHMARK], rng)
    if BENCHMARK not in data:
        raise RuntimeError("Nifty 50 bars unavailable from Yahoo")
    series = {u["symbol"]: Series(u["symbol"], data[u["symbol"] + ".NS"], u["sector"], u["name"])
              for u in uni if len(data.get(u["symbol"] + ".NS") or []) > 300}
    nifty = Series(BENCHMARK, data[BENCHMARK])
    sectors = {sym: s.sector for sym, s in series.items()}
    calls, base, busy_c, busy_a = [], [], {}, {}
    for ni, d in enumerate(nifty.d):
        if ni < 252 or not nifty_above_200(nifty, ni):
            continue
        trig = [(sym, s.idx[d]) for sym, s in series.items() if d in s.idx and s.idx[d] >= 200 and dip_plan(s, s.idx[d])]
        if not trig:
            continue
        inputs = {sym: x for sym, s in series.items() if d in s.idx and (x := rank_inputs(s, s.idx[d]))}
        ranks = momentum_rank(inputs, sectors)
        for sym, i in trig:
            if busy_a.get(sym, -1) < i and sym in ranks:
                t = simulate_dip(series[sym], i)
                if t and not t.get("open"):
                    busy_a[sym] = i + t["days"]
                    base.append({"symbol": sym, "date": str(d), "rank": ranks[sym]["total"], **t})
        cands = sorted((x for x in trig if x[0] in ranks and ranks[x[0]]["total"] >= rules["min_rank"]
                        and inputs[x[0]]["turnover_cr"] >= rules["min_turnover_cr"]),
                       key=lambda x: -ranks[x[0]]["total"])
        taken, per_sec = 0, defaultdict(int)
        for sym, i in cands:
            if taken >= rules["max_calls"] or per_sec[sectors[sym]] >= rules["max_per_sector"]:
                continue
            taken += 1
            per_sec[sectors[sym]] += 1
            if busy_c.get(sym, -1) >= i:
                continue
            t = simulate_dip(series[sym], i)
            if t and not t.get("open"):
                busy_c[sym] = i + t["days"]
                calls.append({"symbol": sym, "sector": sectors[sym], "date": str(d), "rank": ranks[sym]["total"], **t})
    calls.sort(key=lambda t: t["date"])
    base.sort(key=lambda t: t["date"])
    buckets = defaultdict(list)
    for t in base:
        buckets[f"{int(t['rank'] // 10 * 10):02d}–{int(t['rank'] // 10 * 10 + 9)}"].append(t)
    return {
        "period": f"{calls[0]['date']} to {calls[-1]['date']}" if calls else "",
        "universe": len(series), "calls": _stats(calls), "all_dips": _stats(base),
        "by_year": {k: _stats(v) for k, v in sorted(_group(calls, lambda t: t["date"][:4]).items())},
        "all_dips_by_rank": {k: _stats(v) for k, v in sorted(buckets.items())},
        "trades": calls[::-1][:300],
        "note": (f"Signal at the daily close, entry at that close; exit at the first close above the "
                 f"{DIP_CFG['exit_ma']}-day average, a {DIP_CFG['stop_atr']:.0f} ATR stop, or after "
                 f"{DIP_CFG['max_days']} days. {DIP_COST}% round-trip costs deducted. Universe is today's NIFTY 100, "
                 "so stocks that left the index are missing (survivorship bias, which flatters strong-momentum "
                 "names most). Past results do not guarantee future returns."),
    }


def backtest_setups(rules: dict[str, Any] | None = None, days: int | None = None) -> dict[str, Any]:
    """Walk forward day by day: setups that pass every gate vs every confirmed pattern."""
    rules = rules or RULES
    series, nifty, vix_s, missing = _load_series("3y")
    dates = [d for d in nifty.d[WARMUP + 1:]]
    if days:
        dates = dates[-days:]
    busy_sel: dict[str, int] = {}
    busy_all: dict[str, int] = {}
    selected, baseline, skipped = [], [], defaultdict(int)
    for d in dates:
        vix = vix_s.c[vix_s.idx[d]] if vix_s and d in vix_s.idx else None
        res = evaluate(series, nifty, d, rules, vix)
        if res["market"] is None:
            continue
        for r in res["rows"]:
            b = r["best"]
            if not b or not b["plan"].get("ok"):
                continue
            s = series[r["symbol"]]
            i = s.idx[d]
            pools = [(baseline, busy_all, True)]
            if not b["fails"]:
                pools.append((selected, busy_sel, False))
            for pool, busy, is_base in pools:
                if busy.get(r["symbol"], -1) >= i:
                    continue
                t = simulate(s, i, b["plan"], rules)
                if not t:
                    continue
                if t.get("skipped"):
                    if not is_base:
                        skipped[t["skipped"]] += 1
                    continue
                if t.get("open"):
                    continue
                busy[r["symbol"]] = i + t["days"]
                pool.append({"symbol": r["symbol"], "sector": r["f"]["sector"], "date": str(d),
                             "side": b["plan"]["side"], "pattern": b["pattern"]["name"],
                             "score": r["score"]["total"], "regime": res["market"]["regime"],
                             "stop": b["plan"]["stop"], "target1": b["plan"]["target1"], **t})
    by = lambda key: {k: _stats(v) for k, v in sorted(_group(selected, key).items())}  # noqa: E731
    buckets = defaultdict(list)
    for t in baseline:
        buckets[f"{int(t['score'] // 10 * 10)}–{int(t['score'] // 10 * 10 + 9)}"].append(t)
    out = {
        "ok": True, "period": f"{dates[0]} to {dates[-1]}" if dates else "",
        "universe": len(series), "missing": missing,
        "selected": _stats(selected), "baseline_all_patterns": _stats(baseline),
        "by_pattern": by("pattern"), "by_side": by("side"), "by_regime": by("regime"),
        "by_year": by(lambda t: t["date"][:4]),
        "baseline_by_score": {k: _stats(v) for k, v in sorted(buckets.items())},
        "skipped_entries": dict(skipped),
        "trades": sorted(selected, key=lambda t: t["date"], reverse=True)[:300],
        "rules": rules,
        "note": ("Signal at the daily close, entry at the next open (skipped if it opens beyond the buy zone or "
                 "through the stop). Half booked at T1, stop to entry, rest trailed. "
                 f"{rules['cost_pct']}% round-trip costs deducted. Universe is today's NIFTY 100, so stocks that "
                 "left the index are missing (survivorship bias). Past results do not guarantee future returns."),
    }
    return out


def _group(trades: list[dict[str, Any]], key) -> dict[str, list]:
    g: dict[str, list] = defaultdict(list)
    for t in trades:
        g[key(t) if callable(key) else t[key]].append(t)
    return g


# --------------------------------------------------------------------------- call journal

def record_calls(scan_out: dict[str, Any]) -> None:
    """Keep every call with its full factor snapshot so outcomes can be measured and learned from."""
    j = json.loads(JOURNAL.read_text(encoding="utf-8")) if JOURNAL.is_file() else {"calls": []}
    have = {c["key"] for c in j["calls"]}
    for c in scan_out["calls"]:
        key = f"{scan_out['bar_date']}|{c['symbol']}|{c['side']}"
        if key in have or not c.get("plan"):
            continue
        j["calls"].append({"key": key, "date": scan_out["bar_date"], "symbol": c["symbol"], "side": c["side"],
                           "sector": c["sector"], "pattern": c.get("pattern"), "rank": c["rank"],
                           "rank_parts": c["rank_parts"], "setup_score": c["score"], "plan": c["plan"],
                           "regime": scan_out["market"]["regime"], "adx": c["adx"], "atr_pct": c["atr_pct"],
                           "status": "open"})
    JOURNAL.parent.mkdir(parents=True, exist_ok=True)
    JOURNAL.write_text(json.dumps(j, indent=1, default=str), encoding="utf-8")


def resolve_journal() -> dict[str, Any]:
    """Mark journal calls to market with the same exit rules as the backtest."""
    if not JOURNAL.is_file():
        return {"calls": [], "stats": {"trades": 0}}
    j = json.loads(JOURNAL.read_text(encoding="utf-8"))
    open_ = [c for c in j["calls"] if c["status"] == "open"]
    if open_:
        data = _fetch_many(sorted({c["symbol"] + ".NS" for c in open_}), "1y")
        for c in open_:
            bars = data.get(c["symbol"] + ".NS")
            if not bars:
                continue
            s = Series(c["symbol"], bars)
            i = s.idx.get(date.fromisoformat(c["date"]))
            if i is None:
                continue
            t = simulate_dip(s, i)
            if not t:
                continue
            if t.get("open"):
                c.update(R_now=t["R"], ret_now=t["ret_pct"], now=t["now"], days=t["days"])
            else:
                c.update(status="closed", **t)
        JOURNAL.write_text(json.dumps(j, indent=1, default=str), encoding="utf-8")
    closed = [c for c in j["calls"] if c["status"] == "closed"]
    return {"calls": j["calls"][::-1][:200], "stats": _stats(closed)}


if __name__ == "__main__":
    import sys
    if len(sys.argv) > 1 and sys.argv[1] == "backtest":
        bc = backtest_calls()
        print("CALLS", bc["period"])
        print("  leader dips", bc["calls"])
        print("  all dips   ", bc["all_dips"])
        for k in ("by_year", "all_dips_by_rank"):
            print(" ", k)
            for name, st in bc[k].items():
                print("    ", name, st)
        bs = backtest_setups()
        print("SETUPS", bs["period"])
        print("  passing gates", bs["selected"])
        print("  all patterns ", bs["baseline_all_patterns"])
    else:
        out = scan(force=True, news="--no-news" not in sys.argv)
        print(json.dumps({k: out[k] for k in ("as_of", "bar_date", "market", "analysed", "missing")}, default=str, indent=1))
        for c in out["calls"]:
            print("CALL", c["symbol"], "rank", c["rank"], c["plan"])
        for c in out["setups"]:
            print("SETUP", c["side"], c["symbol"], c["pattern"], c["score"], c["plan"])
        for w in out["leaders"][:10]:
            print("LEADER", w["symbol"], w["rank"], w["rank_parts"], w["verdict"], w.get("dip_blocked_by"))
        for w in out["watch"][:8]:
            print("WATCH", w["symbol"], w["rank"], w.get("pattern") or w.get("watch") or "dip",
                  (w.get("dip_blocked_by") or w.get("blocked_by") or [])[:2])
