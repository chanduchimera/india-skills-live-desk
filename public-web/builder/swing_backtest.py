"""Daily swing backtester (long only, delivery) for the NIFTY 100: one Panel of index-aligned series per stock,
strategy signals at the close, fills at the next open, costs from intraday/costs.py (Zerodha delivery + tiered
slippage), summaries through intraday.backtest.metrics plus swing-specific extras.

Timing and fills (documented so they cannot drift towards the better result):
- A signal on day i uses data up to the close of i. Entry at the OPEN of i+1 plus slippage. Skipped when that
  open is at or below the stop, or more than 1 ATR above the signal close (the move was missed).
- The stop is the strategy's structural level, widened to at least 1 ATR below the signal close; a wider stop
  than the strategy's max (3 ATR unless stated) skips the trade.
- Each day: an open through the stop fills at the open; a low through the stop fills at the stop; a target is
  filled at the target (or the open if it gapped above). A day touching both counts as the stop, including the
  entry day. Trailing stops and rule exits use the close and act from the next open. Time exits at the open.
- Signals within 60 sessions after a corporate-action discontinuity or inside an unreliable data period are
  skipped; a trade whose life spans such a day is dropped (counted, never silently kept).
- One position per stock per configuration; each trade is one Rs 1 lakh order (no portfolio limit here).

    py -m builder.swing_backtest run          # every configuration on the TRAIN period only (Phase 4)
"""

from __future__ import annotations

import bisect
import collections
import datetime as _dt
import gzip
import json
import math
import sys
import time
from pathlib import Path

from intraday import catalysts, costs, stats, universe
from intraday import indicators as ind
from intraday.backtest import metrics as _metrics

from . import daily, regime

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "workspace" / "builder" / "backtest"
VERSION = "swing-bt-v1 2026-12-25"

# Chronological research split, fixed before any swing result was looked at (about 60 / 20 / 20 of the
# labelled history). Phase 4 reports TRAIN only; VALIDATION and TEST stay unseen until Phase 5.
SPLITS = {"train": (_dt.date(2011, 1, 1), _dt.date(2020, 6, 30)),
          "validation": (_dt.date(2020, 7, 1), _dt.date(2023, 6, 30)),
          "test": (_dt.date(2023, 7, 1), _dt.date(2099, 12, 31))}

MIN_STOP_ATR = 1.0
MAX_STOP_ATR = 3.0
GAP_AWAY_ATR = 1.0
CA_BLOCK = 60
WARMUP = 250

# exit name -> (target in R, trailing ATR multiple on the highest close, use the strategy's rule exit, max hold)
EXITS = {
    "target_2R": (2.0, None, False, 20),
    "target_3R": (3.0, None, False, 40),
    "trail_3ATR": (None, 3.0, False, 60),
    "time_10": (None, None, False, 10),
    "time_20": (None, None, False, 20),
    "rule": (None, None, True, 40),
    "rule_long": (None, None, True, 120),
    "rule_15": (None, None, True, 15),
    "time_21": (None, None, False, 21),
}


def rolling_extreme(xs: list[float], n: int, hi: bool = True) -> list[float | None]:
    """Max (or min) of the n values BEFORE each index (today excluded); None until n values exist."""
    out: list[float | None] = [None] * len(xs)
    dq: collections.deque = collections.deque()
    for i, x in enumerate(xs):
        if i >= n:
            out[i] = xs[dq[0]]
        while dq and dq[0] <= i - n:
            dq.popleft()
        while dq and (xs[dq[-1]] <= x if hi else xs[dq[-1]] >= x):
            dq.pop()
        dq.append(i)
        if dq[0] <= i - n:
            dq.popleft()
    return out


def prior_mean(xs: list[float], n: int) -> list[float | None]:
    """Mean of the n values before each index (today excluded)."""
    out: list[float | None] = [None] * len(xs)
    s = 0.0
    for i, x in enumerate(xs):
        if i >= n:
            out[i] = s / n
            s -= xs[i - n]
        s += x
    return out


class Panel:
    """Daily series of one stock; every value at index i uses bars up to and including i."""

    def __init__(self, sym: str, bars: list[daily.DayBar], nifty: dict, sector: dict | None = None,
                 sector_name: str = "", events: set | None = None, unreliable: list | None = None,
                 cat: dict | None = None, regime_of=None, market_ok: dict | None = None):
        self.sym, self.sector_name = sym, sector_name
        self.d = [b.d for b in bars]
        self.o = [b.o for b in bars]
        self.h = [b.h for b in bars]
        self.l = [b.l for b in bars]
        self.c = [b.c for b in bars]
        self.v = [b.v for b in bars]
        n = len(bars)
        c = self.c
        self.ema = {k: ind.ema(c, k) for k in (20, 50, 200)}
        self.sma = {k: ind.sma(c, k) for k in (10, 50, 200)}
        self.atr = ind.atr(bars, 14)
        self.tr = ind.true_range(bars)
        self.rsi14 = ind.rsi(c, 14)
        self.rsi2 = ind.rsi(c, 2)
        self.vavg20 = prior_mean(self.v, 20)
        self.vavg50 = prior_mean(self.v, 50)
        self.hh = {k: rolling_extreme(self.h, k, True) for k in (10, 20, 50, 250)}
        self.ll = {k: rolling_extreme(self.l, k, False) for k in (5, 10, 20)}
        self.ret = {k: [(c[i] / c[i - k] - 1) * 100 if i >= k else None for i in range(n)] for k in (20, 60, 120)}

        def rel(series, k):
            out = [None] * n
            if not series:
                return out
            for i in range(k, n):
                a, b = series.get(self.d[i - k]), series.get(self.d[i])
                if a and b:
                    out[i] = self.ret[k][i] - (b / a - 1) * 100
            return out

        self.rs = {k: rel(nifty, k) for k in (20, 60, 120)}
        srs = {}
        for k in (20, 60):
            sr, nr = rel(sector, k), rel(nifty, k)
            srs[k] = [None if a is None or b is None else a - b for a, b in zip(nr, sr)]   # sector minus NIFTY
        self.srs = srs
        tv = [x * y for x, y in zip(c, self.v)]
        self.value20 = [sorted(tv[i - 19: i + 1])[10] if i >= 19 else None for i in range(n)]
        self.rank: dict[str, list] = {}
        ev = sorted(events or ())
        bad = list(unreliable or ())
        self.ca_days = {i for i, d in enumerate(self.d) if d in (events or ())}
        self.blocked = [False] * n
        for i, d in enumerate(self.d):
            k = bisect.bisect_right(ev, d)
            if k and (i - self._index(ev[k - 1])) < CA_BLOCK:
                self.blocked[i] = True
            if any(a <= d <= b for a, b in bad):
                self.blocked[i] = True
        self.bad_days = {i for i, d in enumerate(self.d) if any(a <= d <= b for a, b in bad)} | self.ca_days
        cat = cat or {}
        self.cat = [cat.get(d, frozenset()) for d in self.d]
        self.regime = [None] * n
        if regime_of is not None:
            for i, d in enumerate(self.d):
                r = regime_of(d)
                self.regime[i] = r.get("trend") if r else None
        mk = market_ok or {}
        self.market_ok = [mk.get(d) for d in self.d]
        self.ready = [i >= WARMUP and self.atr[i] is not None and self.ema[200][i] is not None for i in range(n)]
        self._pivot_lo = [i >= 5 and i + 5 < n and self.l[i] <= min(self.l[i - 5: i + 6]) for i in range(n)]

    def _index(self, d: _dt.date) -> int:
        return bisect.bisect_left(self.d, d)

    def pivot_lows(self, i: int, lookback: int = 120) -> list[float]:
        """Swing lows confirmed by day i (a pivot at j needs bars j+1..j+5, so j <= i - 5)."""
        return [self.l[j] for j in range(max(5, i - lookback), i - 4) if self._pivot_lo[j]]


def rank_panels(panels: list[Panel], keys=(("rs", 60), ("ret", 60), ("rs", 120), ("ret", 120))) -> None:
    """Cross-sectional percentile (0-100) of each key among stocks with a value on the same date."""
    for attr, k in keys:
        name = "%s%d" % (attr, k)
        by_day: dict[_dt.date, list] = collections.defaultdict(list)
        for p in panels:
            vals = getattr(p, attr)[k]
            for i, d in enumerate(p.d):
                if vals[i] is not None:
                    by_day[d].append(vals[i])
        for vals in by_day.values():
            vals.sort()
        for p in panels:
            vals = getattr(p, attr)[k]
            out = [None] * len(p.d)
            for i, d in enumerate(p.d):
                x, pool = vals[i], by_day.get(p.d[i])
                if x is None or not pool or len(pool) < 20:
                    continue
                lo, hi = bisect.bisect_left(pool, x), bisect.bisect_right(pool, x)
                out[i] = 100.0 * ((lo + hi - 1) / 2) / (len(pool) - 1)
            p.rank[name] = out


def walk(P: Panel, e: int, stop: float, risk: float, exit_name: str, rule=None, params=None) -> dict:
    """Manage a long entered at the open of bar e. -> exit price / bar / reason, MFE and MAE in price."""
    target_r, trail, use_rule, max_hold = EXITS[exit_name]
    entry = P.o[e]
    target = entry + target_r * risk if target_r else None
    hc = entry
    mfe = mae = 0.0
    n = len(P.c)
    j = e
    while j < n:
        o, h, l = P.o[j], P.h[j], P.l[j]
        px = reason = None
        if j > e and o <= stop:
            px, reason = o, "stop"
        elif l <= stop:
            px, reason = stop, "stop"
        elif target is not None and j > e and o >= target:
            px, reason = o, "target"
        elif target is not None and h >= target:
            px, reason = target, "target"
        if px is not None:
            mfe = max(mfe, (px if reason == "target" else h) - entry)
            mae = max(mae, entry - (px if reason == "stop" else l))
            return {"exit": px, "j": j, "reason": reason, "mfe": mfe, "mae": mae}
        mfe, mae = max(mfe, h - entry), max(mae, entry - l)
        hc = max(hc, P.c[j])
        if trail and P.atr[j]:
            stop = max(stop, hc - trail * P.atr[j])
        held = j - e + 1
        nxt = j + 1
        if nxt >= n:
            break
        if use_rule and rule is not None and rule(P, j, params):
            return {"exit": P.o[nxt], "j": nxt, "reason": "rule", "mfe": mfe, "mae": mae}
        if held >= max_hold:
            return {"exit": P.o[nxt], "j": nxt, "reason": "time", "mfe": mfe, "mae": mae}
        j = nxt
    return {"exit": None, "j": n - 1, "reason": "open", "mfe": mfe, "mae": mae}


def signals(P: Panel, fn, params: dict, start: _dt.date, end: _dt.date, max_atr: float = MAX_STOP_ATR) -> list:
    """[(i, stop)] for signal days in [start, end] (entry day must exist), structural stop bounded."""
    out = []
    lo, hi = bisect.bisect_left(P.d, start), bisect.bisect_right(P.d, end)
    for i in range(max(lo, 1), min(hi, len(P.c) - 1)):
        if not P.ready[i] or P.blocked[i]:
            continue
        s = fn(P, i, params)
        if s is None:
            continue
        a, c = P.atr[i], P.c[i]
        if s >= c:
            continue
        s = min(s, c - MIN_STOP_ATR * a)
        if c - s > max_atr * a:
            continue
        out.append((i, s))
    return out


def simulate(P: Panel, sigs: list, exit_name: str, rule=None, params=None, tally: dict | None = None) -> list[dict]:
    trades, busy = [], -1
    tally = tally if tally is not None else {}
    for i, stop in sigs:
        e = i + 1
        if e <= busy:
            continue
        entry = P.o[e]
        if entry <= stop:
            tally["gap_below_stop"] = tally.get("gap_below_stop", 0) + 1
            continue
        if entry - P.c[i] > GAP_AWAY_ATR * P.atr[i]:
            tally["gapped_away"] = tally.get("gapped_away", 0) + 1
            continue
        risk = entry - stop
        w = walk(P, e, stop, risk, exit_name, rule, params)
        busy = w["j"]
        if w["reason"] == "open":
            tally["still_open"] = tally.get("still_open", 0) + 1
            continue
        if any(k in P.bad_days for k in range(e, w["j"] + 1)):
            tally["corporate_action_or_bad_data"] = tally.get("corporate_action_or_bad_data", 0) + 1
            continue
        qty = costs.quantity(entry)
        if qty <= 0:
            continue
        val = P.value20[i]
        es = costs.daily_slippage_bps(val)
        xs = costs.daily_slippage_bps(val, stop=w["reason"] == "stop")
        rt = costs.delivery_round_trip(entry, w["exit"], qty, es, xs)
        rt2 = costs.delivery_round_trip(entry, w["exit"], qty, es * 2, xs * 2)
        rt3 = costs.delivery_round_trip(entry, w["exit"], qty, es * 3, xs * 3)
        trades.append({
            "symbol": P.sym, "sector": P.sector_name, "date": P.d[i].isoformat(), "entry_date": P.d[e].isoformat(),
            "exit_date": P.d[w["j"]].isoformat(), "day": P.d[w["j"]].toordinal(), "hold": w["j"] - e + 1,
            "entry": entry, "stop": round(stop, 4), "risk": risk, "exit": w["exit"], "reason": w["reason"],
            "regime": P.regime[i], "gross": rt["gross"], "costs": round(rt["slippage"] + rt["charges"], 2),
            "net": rt["net"], "net_pct": rt["net"] / (entry * qty) * 100,
            "gross_r": (w["exit"] - entry) / risk, "net_r": rt["net"] / (risk * qty),
            "net_r_2x": rt2["net"] / (risk * qty), "net_r_3x": rt3["net"] / (risk * qty),
            "mfe_r": w["mfe"] / risk, "mae_r": w["mae"] / risk,
        })
    return trades


def summarize(trades: list[dict], tests: int = 1) -> dict:
    """Net-of-cost summary. The month-clustered interval is Bonferroni-adjusted for `tests` configurations."""
    if not trades:
        return {"n": 0}
    m = _metrics(trades)
    m.pop("sharpe", None)          # overlapping positions across stocks: a daily Sharpe would mislead
    n = len(trades)
    r = lambda x, k=3: None if x is None else round(x, k)  # noqa: E731
    by_month: dict[str, list] = collections.defaultdict(list)
    for t in trades:
        by_month[t["entry_date"][:7]].append(t["net_r"])
    ci = stats.clustered_mean(by_month.values(), stats.z_for(0.90, tests))
    gross = sum(t["gross"] for t in trades)
    cst = sum(t["costs"] for t in trades)
    by_reg: dict[str, list] = collections.defaultdict(list)
    for t in trades:
        by_reg[t["regime"] or "none"].append(t["net_r"])
    by_sym: dict[str, float] = collections.defaultdict(float)
    for t in trades:
        by_sym[t["symbol"]] += t["net"]
    total = sum(by_sym.values())
    top = max(by_sym.items(), key=lambda kv: kv[1])
    months_pos = sum(1 for v in by_month.values() if sum(v) > 0)
    win_r = sum(t["net_r"] for t in trades if t["net_r"] > 0)
    loss_r = -sum(t["net_r"] for t in trades if t["net_r"] <= 0)
    m.update({
        "profit_factor_r": r(win_r / loss_r, 2) if loss_r else None,
        "avg_win_r": r(win_r / max(1, sum(1 for t in trades if t["net_r"] > 0))),
        "avg_loss_r": r(-loss_r / max(1, sum(1 for t in trades if t["net_r"] <= 0))),
        "gross_r": r(sum(t["gross_r"] for t in trades) / n), "expectancy_r_2x_slip": r(sum(t["net_r_2x"] for t in trades) / n),
        "expectancy_r_3x_slip": r(sum(t["net_r_3x"] for t in trades) / n),
        "ci_low_r": r(ci["lo"]), "ci_high_r": r(ci["hi"]), "months": len(by_month),
        "positive_month_share": r(months_pos / len(by_month) * 100, 1),
        "cost_to_gross": r(cst / gross, 2) if gross > 0 else None,
        "avg_hold": r(sum(t["hold"] for t in trades) / n, 1), "stocks": len(by_sym),
        "top_stock": top[0], "top_stock_share": r(top[1] / total * 100, 1) if total > 0 else None,
        "by_regime": {k: {"n": len(v), "expectancy_r": r(sum(v) / len(v))} for k, v in sorted(by_reg.items())},
    })
    return m


# ---------------------------------------------------------------- data


def load_panels(root: Path = daily.ROOT, with_catalysts: bool = True, log=print) -> list[Panel]:
    nifty_bars = daily.load("NIFTY50", root)
    nifty = {b.d: b.c for b in nifty_bars}
    nc = [b.c for b in nifty_bars]
    s50, s200 = ind.sma(nc, 50), ind.sma(nc, 200)
    market_ok = {b.d: (s50[i] is not None and s200[i] is not None and b.c > s50[i] and b.c > s200[i])
                 for i, b in enumerate(nifty_bars)}
    try:
        reg = regime.load()
        regime_of = reg.at
    except (OSError, ValueError):
        regime_of = None
    ev, bad = daily.events(root), daily.unreliable(root)
    sectors: dict[str, dict] = {}
    panels = []
    for s in universe.stocks():
        sym = s["symbol"]
        bars = daily.load(sym, root)
        if len(bars) < WARMUP + 20:
            log("skip %s: %d sessions" % (sym, len(bars)))
            continue
        sec = s["sector_index"]
        if sec not in sectors:
            sectors[sec] = {b.d: b.c for b in daily.load(sec, root)}
        cat = catalysts.event_sessions(catalysts.load(sym), [b.d for b in bars]) if with_catalysts else {}
        panels.append(Panel(sym, bars, nifty, sectors[sec] or None, sec, ev.get(sym, set()), bad.get(sym, []),
                            cat, regime_of, market_ok))
    rank_panels(panels)
    return panels


def nifty_buy_hold(start: _dt.date, end: _dt.date, root: Path = daily.ROOT) -> dict:
    bars = [b for b in daily.load("NIFTY50", root) if start <= b.d <= end]
    if len(bars) < 2:
        return {}
    peak, dd = bars[0].c, 0.0
    for b in bars:
        peak = max(peak, b.c)
        dd = max(dd, (1 - b.c / peak) * 100)
    yrs = (bars[-1].d - bars[0].d).days / 365.25
    tot = bars[-1].c / bars[0].c
    return {"from": bars[0].d.isoformat(), "to": bars[-1].d.isoformat(), "total_pct": round((tot - 1) * 100, 1),
            "cagr_pct": round((tot ** (1 / yrs) - 1) * 100, 2), "max_drawdown_pct": round(dd, 1),
            "note": "price index (no dividends), no costs"}


# ---------------------------------------------------------------- research run


def run(split: str = "train", log=print) -> dict:
    from . import swing_strategies as S

    if split != "train":
        raise ValueError("Phase 4 reports the train period only; validation / test belong to Phase 5")
    start, end = SPLITS[split]
    t0 = time.time()
    panels = load_panels(log=log)
    log("%d panels in %.0fs" % (len(panels), time.time() - t0))
    configs = list(S.configs())
    rows, trades_out = [], {}
    for sid, pi, params, exit_name in configs:
        st = S.STRATEGIES[sid]
        tally: dict = {}
        trades = []
        for P in panels:
            sigs = signals(P, st["fn"], params, start, end, st.get("max_atr", MAX_STOP_ATR))
            trades += simulate(P, sigs, exit_name, st.get("exit_rule"), params, tally)
        trades.sort(key=lambda t: (t["exit_date"], t["symbol"]))
        summ = summarize(trades, tests=len(configs))
        rows.append({"strategy": sid, "name": st["name"], "kind": st["kind"], "param_set": pi, "params": params,
                     "exit": exit_name, "skipped": tally, **summ})
        trades_out["%s|%d|%s" % (sid, pi, exit_name)] = trades
        log("%-14s p%d %-10s n=%-5d exp_r=%s pf=%s" % (sid, pi, exit_name, summ.get("n", 0),
                                                    summ.get("expectancy_r"), summ.get("profit_factor")))
    S.apply_gates(rows)
    doc = {"version": VERSION, "strategies_version": S.VERSION, "split": split, "period": [start.isoformat(), end.isoformat()],
           "generated": _dt.datetime.now().isoformat(timespec="seconds"), "configs": len(rows), "rows": rows,
           "strategies": S.describe(), "exits": {k: dict(zip(("target_r", "trail_atr", "rule", "max_hold"), v))
                                                 for k, v in EXITS.items()},
           "nifty_buy_hold": nifty_buy_hold(start, end), "gates": S.GATES, "cost_version": costs.DELIVERY_RATES["version"],
           "splits": {k: [a.isoformat(), b.isoformat()] for k, (a, b) in SPLITS.items()},
           "notes": ["Train period only (Phase 4). Validation and test periods are untouched until Phase 5.",
                     "Today's NIFTY 100 members only: survivorship bias flatters every result.",
                     "Each trade is one Rs 1 lakh order; no portfolio limit or capital constraint yet.",
                     "Strategy 15 catalyst variants: NSE results / announcement history starts in 2021 / 2022, so "
                     "they have no train-period trades and stay insufficiently validated."]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "summary.json").write_text(json.dumps(doc), encoding="utf-8")
    with gzip.open(OUT / "trades_train.json.gz", "wt", encoding="utf-8") as fh:
        json.dump(trades_out, fh)
    log("done in %.0fs: %s" % (time.time() - t0, OUT / "summary.json"))
    return doc


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "run":
        print(__doc__)
        return 2
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
