"""Phase 4: walk-forward strategy discovery and validation per stock.

For one stock, every configuration of the library (17 families x 4 parameter sets x 3 timeframes x 2 sides x 4
exits = 1,632) is backtested once over all data; intraday trades never span days, so any date window's trades are
a slice. Then:

1. Walk-forward on the research period: train 12 months, validate the next 3, rolled every 3 months. On each
   train window the configuration with the highest lower bound of expectancy (mean net R minus one standard
   error; at least MIN_TRAIN trades, mean > 0, profit factor >= 1.1) is chosen, and only its trades in the next
   3 months are kept. Those kept trades are the out-of-sample record of the selection process.
2. The hold-out (config.HOLDOUT_START onward, never used before) is checked once with the configuration chosen
   on the 12 months just before it.
3. VALIDATED only if every check in CHECKS passes; otherwise NO TRADE with the failed checks named.

Everything tested is written to workspace/intraday/wf/: SYMBOL.json (the decision and its evidence) and
SYMBOL.configs.json.gz (every configuration's train, validation and hold-out results per fold)."""

from __future__ import annotations

import bisect
import datetime as _dt
import gzip
import json
import math
import random
import subprocess
import sys
from pathlib import Path

from . import backtest as bt, config, store, strategies as S, universe
from .stats import median

OUT = store.HERE.parent / "workspace" / "intraday" / "wf"
TRAIN_MONTHS = 12
STEP_MONTHS = 3
MIN_TRAIN = 30
MIN_PF_TRAIN = 1.1
MIN_WF_TRADES = 60
MIN_WF_PF = 1.2
MIN_FOLD_POSITIVE = 0.6
MIN_REGIME_TRADES = 10
MIN_HOLD_TRADES = 15
MIN_HOLD_PF = 1.1
BOOT = 2000
Z_LB = 1.645           # two-sided 90 % interval: the lower bound must be above zero

CHECKS = {
    "wf_trades": "at least %d out-of-sample walk-forward trades" % MIN_WF_TRADES,
    "wf_expectancy": "walk-forward expectancy > 0 with the bootstrap 90 % lower bound > 0",
    "wf_profit_factor": "walk-forward profit factor >= %.1f" % MIN_WF_PF,
    "wf_folds": "positive in at least %d %% of the folds that traded" % (MIN_FOLD_POSITIVE * 100),
    "wf_regimes": "positive when NIFTY 50 is above and when it is below its 50-day average (each with >= %d trades)"
                  % MIN_REGIME_TRADES,
    "wf_drawdown": "walk-forward drawdown no worse than 95 % of random orderings of the same trades",
    "beats_random": "walk-forward expectancy above random entries in the same engine",
    "holdout_trades": "at least %d hold-out trades" % MIN_HOLD_TRADES,
    "holdout_result": "hold-out expectancy > 0 and profit factor >= %.1f" % MIN_HOLD_PF,
}


def add_months(d: _dt.date, m: int) -> _dt.date:
    """The first day of the month m months after d's month."""
    y, mo = divmod(d.month - 1 + m, 12)
    return _dt.date(d.year + y, mo + 1, 1)


def folds(start: _dt.date = config.RESEARCH_START, end: _dt.date = config.HOLDOUT_START) -> list[dict]:
    """Train [t0, t1), validate [t1, t2) with t2 <= end; month-aligned from the first of start's month."""
    out = []
    t0 = _dt.date(start.year, start.month, 1)
    while True:
        t1 = add_months(t0, TRAIN_MONTHS)
        t2 = min(add_months(t1, STEP_MONTHS), end)
        if t1 >= end:
            break
        out.append({"train": [t0, t1], "validate": [t1, t2]})
        if t2 >= end:
            break
        t0 = add_months(t0, STEP_MONTHS)
    return out


class Trades:
    """One configuration's trades with prefix sums, so any day window's statistics are O(log n)."""
    __slots__ = ("day", "r", "net", "cr", "cr2", "cpos", "cneg")

    def __init__(self, trades: list[dict]):
        self.day = [t["day"] for t in trades]
        self.r = [t["net_r"] for t in trades]
        self.net = [t["net"] for t in trades]
        self.cr, self.cr2, self.cpos, self.cneg = [0.0], [0.0], [0.0], [0.0]
        for r, n in zip(self.r, self.net):
            self.cr.append(self.cr[-1] + r)
            self.cr2.append(self.cr2[-1] + r * r)
            self.cpos.append(self.cpos[-1] + max(n, 0.0))
            self.cneg.append(self.cneg[-1] + max(-n, 0.0))

    def span(self, a: int, b: int) -> tuple[int, int]:
        return bisect.bisect_left(self.day, a), bisect.bisect_left(self.day, b)

    def stats(self, a: int, b: int) -> dict:
        lo, hi = self.span(a, b)
        n = hi - lo
        if n == 0:
            return {"n": 0}
        s = self.cr[hi] - self.cr[lo]
        mean = s / n
        var = max((self.cr2[hi] - self.cr2[lo]) / n - mean * mean, 0.0) * n / (n - 1) if n > 1 else 0.0
        pos, neg = self.cpos[hi] - self.cpos[lo], self.cneg[hi] - self.cneg[lo]
        return {"n": n, "mean_r": mean, "sd": math.sqrt(var), "se": math.sqrt(var / n) if n > 1 else None,
                "pf": pos / neg if neg > 0 else None, "net": pos - neg}


def _key(name: str, params: dict, tf: int, side: int, exit_: str) -> str:
    return "%s|%s|%d|%s|%s" % (name, json.dumps(params, sort_keys=True), tf, "LONG" if side > 0 else "SHORT", exit_)


def describe(key: str) -> dict:
    name, params, tf, side, exit_ = key.split("|")
    return {"strategy": name, "label": S.STRATEGIES[name][0], "params": json.loads(params), "timeframe": int(tf),
            "side": side, "exit": exit_}


def select(cfgs: dict[str, Trades], a: int, b: int) -> tuple[str, dict] | None:
    best = None
    for k, tr in cfgs.items():
        st = tr.stats(a, b)
        if st["n"] < MIN_TRAIN or st["mean_r"] <= 0 or st["se"] is None:
            continue
        if (st["pf"] if st["pf"] is not None else math.inf) < MIN_PF_TRAIN:
            continue
        lb = st["mean_r"] - st["se"]
        if best is None or lb > best[1]["lb"]:
            best = (k, dict(st, lb=lb))
    return best


def bootstrap_mean(trades: list[tuple[int, float]], reps: int = BOOT, seed: int = 1) -> tuple[float, float]:
    """90 % interval of the mean net R, resampling whole days (trades on one day are not independent)."""
    days: dict[int, list[float]] = {}
    for d, r in trades:
        days.setdefault(d, []).append(r)
    groups = list(days.values())
    rnd = random.Random(seed)
    means = []
    for _ in range(reps):
        tot = cnt = 0
        for _ in range(len(groups)):
            g = groups[rnd.randrange(len(groups))]
            tot += sum(g)
            cnt += len(g)
        means.append(tot / cnt)
    means.sort()
    return means[int(0.05 * reps)], means[int(0.95 * reps) - 1]


def max_dd(rs: list[float]) -> float:
    eq = peak = dd = 0.0
    for r in rs:
        eq += r
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return dd


def dd_check(rs: list[float], reps: int = 500, seed: int = 2) -> tuple[float, float]:
    """Actual max drawdown (R) and the 95th percentile over random orderings of the same trades."""
    rnd = random.Random(seed)
    sims = []
    x = list(rs)
    for _ in range(reps):
        rnd.shuffle(x)
        sims.append(max_dd(x))
    sims.sort()
    return max_dd(rs), sims[int(0.95 * reps) - 1]


def nifty_trend(end: _dt.date) -> dict[_dt.date, bool]:
    """Session -> NIFTY 50 closed above its 50-day average on the previous session (known before the open)."""
    from .profile import daily_rows, sessions_of

    rows = daily_rows(sessions_of("NIFTY50", config.RESEARCH_START, end))
    closes = [r["c"] for r in rows]
    out = {}
    for k in range(51, len(rows)):
        sma = sum(closes[k - 51:k - 1]) / 50
        out[rows[k]["date"]] = closes[k - 1] > sma
    return out


def _r(x, d=4):
    return None if x is None else round(x, d)


def discover(sym: str, trend: dict[_dt.date, bool], end: _dt.date | None = None) -> dict:
    end = end or store.ist_today()
    base = bt.load_base(sym, config.RESEARCH_START, end)
    if len(base.days) < 300:
        return {"symbol": sym, "verdict": "NO TRADE", "failed": ["history"],
                "reason": "only %d sessions of history" % len(base.days)}
    frames = {tf: bt.Frame(base, tf) for tf in S.TIMEFRAMES}
    cfgs: dict[str, Trades] = {}
    for name, params, tf, side in S.configs():
        res = bt.run(base, frames, S.STRATEGIES[name][1], params, tf, side)
        for ex, tr in res.items():
            cfgs[_key(name, params, tf, side, ex)] = Trades(tr)
    didx = lambda d: bisect.bisect_left(base.days, d)  # noqa: E731
    hold_a, hold_b = didx(config.HOLDOUT_START), len(base.days)

    fold_rows, oos, all_cfg = [], [], {k: {"folds": []} for k in cfgs}
    for f in folds():
        ta, tb = didx(f["train"][0]), didx(f["train"][1])
        va, vb = didx(f["validate"][0]), didx(f["validate"][1])
        if tb - ta < 120:
            continue
        sel = select(cfgs, ta, tb)
        row = {"train": [x.isoformat() for x in f["train"]], "validate": [x.isoformat() for x in f["validate"]],
               "train_sessions": tb - ta, "configs_tried": len(cfgs)}
        for k, tr in cfgs.items():
            st, sv = tr.stats(ta, tb), tr.stats(va, vb)
            all_cfg[k]["folds"].append([st["n"], _r(st.get("mean_r")), _r(st.get("sd")),
                                        sv["n"], _r(sv.get("mean_r")), _r(sv.get("sd"))])
        if sel:
            k, st = sel
            tr = cfgs[k]
            lo, hi = tr.span(va, vb)
            kept = [(tr.day[j], tr.r[j], tr.net[j]) for j in range(lo, hi)]
            oos += [(d, r, n, len(fold_rows)) for d, r, n in kept]
            sv = tr.stats(va, vb)
            row.update(chosen=describe(k), key=k, train_stats={x: _r(v) for x, v in st.items()},
                       validate_stats={x: _r(v) for x, v in sv.items()})
        else:
            row.update(chosen=None, note="nothing passed the train filter: no trades this fold")
        fold_rows.append(row)

    # final choice on the 12 months before the hold-out, checked once on the hold-out
    fa = didx(add_months(_dt.date(config.HOLDOUT_START.year, config.HOLDOUT_START.month, 1), -TRAIN_MONTHS))
    final = select(cfgs, fa, hold_a)
    for k, tr in cfgs.items():
        sh = tr.stats(hold_a, hold_b)
        all_cfg[k]["holdout"] = [sh["n"], _r(sh.get("mean_r")), _r(sh.get("sd"))]

    checks: dict[str, bool] = {}
    ev: dict = {}
    rs = [r for _, r, _, _ in oos]
    n = len(rs)
    checks["wf_trades"] = n >= MIN_WF_TRADES
    if n:
        mean = sum(rs) / n
        lo, hi = bootstrap_mean([(d, r) for d, r, _, _ in oos]) if n >= 2 else (None, None)
        pos = sum(x for _, _, x, _ in oos if x > 0)
        neg = -sum(x for _, _, x, _ in oos if x <= 0)
        pf = pos / neg if neg > 0 else None
        by_fold: dict[int, float] = {}
        for _, _, x, fi in oos:
            by_fold[fi] = by_fold.get(fi, 0.0) + x
        fold_pos = sum(1 for v in by_fold.values() if v > 0) / len(by_fold)
        reg = {"nifty_up": [], "nifty_down": []}
        for d, r, _, _ in oos:
            up = trend.get(base.days[d])
            if up is not None:
                reg["nifty_up" if up else "nifty_down"].append(r)
        dd, dd95 = dd_check(rs)
        rand = bt.random_baseline(base, frames[5], seeds=1)
        rand_r = median([v["net_r"] for v in rand.values() if v["net_r"] is not None])
        checks["wf_expectancy"] = mean > 0 and lo is not None and lo > 0
        checks["wf_profit_factor"] = (pf if pf is not None else (math.inf if pos > 0 else 0)) >= MIN_WF_PF
        checks["wf_folds"] = fold_pos >= MIN_FOLD_POSITIVE
        checks["wf_regimes"] = all(len(v) >= MIN_REGIME_TRADES and sum(v) / len(v) > 0 for v in reg.values())
        checks["wf_drawdown"] = dd <= dd95
        checks["beats_random"] = rand_r is not None and mean > rand_r
        ev["walk_forward"] = {
            "trades": n, "days": len({d for d, *_ in oos}), "expectancy_r": _r(mean), "ci90_r": [_r(lo), _r(hi)],
            "profit_factor": _r(pf, 2), "net_rupees": round(pos - neg, 2), "win_rate": _r(sum(1 for r in rs if r > 0) / n * 100, 1),
            "folds_traded": len(by_fold), "folds_positive_pct": _r(fold_pos * 100, 1),
            "regimes": {k: {"n": len(v), "expectancy_r": _r(sum(v) / len(v)) if v else None} for k, v in reg.items()},
            "max_drawdown_r": _r(dd, 2), "drawdown_95pct_random_order_r": _r(dd95, 2),
            "max_losing_streak": bt.metrics([{"day": d, "date": base.days[d].isoformat(), "net": x, "net_pct": 0,
                                              "net_r": r, "mfe_r": 0, "mae_r": 0, "reason": ""}
                                             for d, r, x, _ in oos])["max_losing_streak"],
            "random_entry_expectancy_r": _r(rand_r),
            "families_chosen": _count([row["chosen"]["strategy"] for row in fold_rows if row.get("chosen")]),
        }
    else:
        for c in ("wf_expectancy", "wf_profit_factor", "wf_folds", "wf_regimes", "wf_drawdown", "beats_random"):
            checks[c] = False

    hold = None
    if final:
        k, st = final
        sh = cfgs[k].stats(hold_a, hold_b)
        lo, hi = cfgs[k].span(hold_a, hold_b)
        hold_tr = [{"date": base.days[cfgs[k].day[j]].isoformat(), "net_r": _r(cfgs[k].r[j], 3),
                    "net": round(cfgs[k].net[j], 2)} for j in range(lo, hi)]
        hold = {"chosen": describe(k), "key": k, "train_window": [base.days[fa].isoformat(), base.days[hold_a - 1].isoformat()],
                "train_stats": {x: _r(v) for x, v in st.items()},
                "holdout": {"from": config.HOLDOUT_START.isoformat(), "to": base.days[-1].isoformat(),
                            "sessions": hold_b - hold_a, **{x: _r(v) for x, v in sh.items()}},
                "holdout_trades": hold_tr}
        checks["holdout_trades"] = sh["n"] >= MIN_HOLD_TRADES
        checks["holdout_result"] = sh["n"] > 0 and sh["mean_r"] > 0 and (
            sh["pf"] if sh["pf"] is not None else math.inf) >= MIN_HOLD_PF
    else:
        checks["holdout_trades"] = checks["holdout_result"] = False
        hold = {"chosen": None, "note": "nothing passed the train filter on the 12 months before the hold-out"}

    failed = [c for c in CHECKS if not checks.get(c)]
    doc = {
        "symbol": sym, "generated": store.ist_now().isoformat(timespec="seconds"), "code": _git_rev(),
        "data": {"from": base.days[0].isoformat(), "to": base.days[-1].isoformat(), "sessions": len(base.days),
                 "holdout_from": config.HOLDOUT_START.isoformat()},
        "configs_tested": len(cfgs), "verdict": "VALIDATED" if not failed else "NO TRADE",
        "checks": {c: {"rule": CHECKS[c], "pass": bool(checks.get(c))} for c in CHECKS}, "failed": failed,
        "strategy": hold if not failed else None, "final_choice": hold, "folds": fold_rows, **ev,
    }
    OUT.mkdir(parents=True, exist_ok=True)
    with gzip.open(OUT / ("%s.configs.json.gz" % sym), "wt", encoding="utf-8") as fh:
        json.dump({"symbol": sym, "folds": [r["validate"] for r in fold_rows],
                   "fold_columns": ["train_n", "train_mean_r", "train_sd_r", "validate_n", "validate_mean_r",
                                    "validate_sd_r"],
                   "holdout_columns": ["n", "mean_r", "sd_r"], "configs": all_cfg}, fh)
    return doc


def _count(xs: list[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for x in xs:
        out[x] = out.get(x, 0) + 1
    return dict(sorted(out.items(), key=lambda kv: -kv[1]))


_REV = None


def _git_rev() -> str | None:
    global _REV
    if _REV is None:
        try:
            _REV = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=store.HERE, text=True).strip()
        except (OSError, subprocess.CalledProcessError):
            _REV = ""
    return _REV or None


_TREND = None


def _one(sym: str) -> tuple[str, dict]:
    global _TREND
    if _TREND is None:
        _TREND = nifty_trend(store.ist_today())
    try:
        doc = discover(sym, _TREND)
    except Exception as e:  # noqa: BLE001
        doc = {"symbol": sym, "verdict": "ERROR", "failed": ["error"], "reason": "%s: %s" % (type(e).__name__, e)}
    (OUT / ("%s.json" % sym)).parent.mkdir(parents=True, exist_ok=True)
    (OUT / ("%s.json" % sym)).write_text(json.dumps(doc, indent=1, default=str), encoding="utf-8")
    return sym, doc


def universe_baseline(docs: list[dict]) -> None:
    """For each validated stock: the same configuration's hold-out expectancy across all other stocks."""
    pooled: dict[str, list[tuple[int, float]]] = {}
    for d in docs:                               # idempotent: re-judge stocks that failed only this check
        if d.get("final_choice") and d.get("failed") == ["beats_universe"]:
            d["failed"], d["verdict"], d["strategy"] = [], "VALIDATED", d["final_choice"]
    keys = {d["final_choice"]["key"] for d in docs if d.get("verdict") == "VALIDATED"}
    if not keys:
        return
    for f in OUT.glob("*.configs.json.gz"):
        sym = f.name.split(".")[0]
        with gzip.open(f, "rt", encoding="utf-8") as fh:
            cf = json.load(fh)["configs"]
        for k in keys:
            n, m = (cf.get(k, {}).get("holdout") or [0, None])[:2]
            if n and m is not None:
                pooled.setdefault(k, []).append((n, m, sym))
    for d in docs:
        if d.get("verdict") != "VALIDATED":
            continue
        k = d["final_choice"]["key"]
        others = [(n, m) for n, m, s in pooled.get(k, []) if s != d["symbol"]]
        tot = sum(n for n, _ in others)
        uni = sum(n * m for n, m in others) / tot if tot else None
        own = d["final_choice"]["holdout"].get("mean_r")
        d["universe_holdout_expectancy_r"] = _r(uni)
        ok = uni is None or (own is not None and own > uni)
        d["checks"]["beats_universe"] = {"rule": "hold-out expectancy above the same configuration on all other stocks",
                                         "pass": ok}
        if not ok:
            d["verdict"], d["strategy"] = "NO TRADE", None
            d["failed"].append("beats_universe")
        (OUT / ("%s.json" % d["symbol"])).write_text(json.dumps(d, indent=1, default=str), encoding="utf-8")


# ---------------------------------------------------------------- sector / universe level (pooled)

POOL_SE = 2.0          # trades in different stocks on one day are correlated: a wider band than per stock
POOL_MIN_TRAIN = 300
POOL_MIN_STOCKS = 4


def _pool(parts: list[list]) -> tuple[int, float | None, float | None]:
    """Combine per-stock (n, mean, sd) into the pooled n, mean and sd."""
    parts = [p for p in parts if p and p[0] and p[1] is not None]
    n = sum(p[0] for p in parts)
    if not n:
        return 0, None, None
    mean = sum(p[0] * p[1] for p in parts) / n
    ss = sum((p[0] - 1) * (p[2] or 0.0) ** 2 + p[0] * (p[1] - mean) ** 2 for p in parts)
    return n, mean, math.sqrt(ss / (n - 1)) if n > 1 else None


def _load_configs(symbols: list[str]) -> dict[str, dict]:
    out = {}
    for s in symbols:
        f = OUT / ("%s.configs.json.gz" % s)
        if f.exists():
            with gzip.open(f, "rt", encoding="utf-8") as fh:
                doc = json.load(fh)
            if len(doc.get("fold_columns", [])) == 6:   # older files lack the standard deviations needed to pool
                out[s] = doc
    return out


def _by_window(cf: dict[str, dict], stocks: list[str], k: str) -> dict[tuple, list[list]]:
    """Fold rows of configuration k per validation window (stocks with short histories skip early folds)."""
    out: dict[tuple, list[list]] = {}
    for s in stocks:
        for w, row in zip(cf[s]["folds"], cf[s]["configs"][k]["folds"]):
            out.setdefault(tuple(w), []).append(row)
    return out


def pooled(group: str, symbols: list[str], cf: dict[str, dict]) -> dict:
    """Walk-forward on the pooled trades of a group of stocks: per fold the configuration with the best pooled
    lower bound on train, its pooled result on validate; judged on the spread of the fold results (robust to
    same-day correlation), then once on the hold-out."""
    stocks = [s for s in symbols if s in cf]
    if len(stocks) < POOL_MIN_STOCKS:
        return {"group": group, "stocks": stocks, "verdict": "NO TRADE", "failed": ["too few stocks"]}
    keys = list(cf[stocks[0]]["configs"])
    win = {k: _by_window(cf, stocks, k) for k in keys}
    windows = sorted(win[keys[0]])
    rows, val_means, val_n = [], [], 0
    for w in windows:
        best = None
        for k in keys:
            n, m, sd = _pool([r[0:3] for r in win[k][w]])
            if n < POOL_MIN_TRAIN or m is None or m <= 0 or not sd:
                continue
            lb = m - POOL_SE * sd / math.sqrt(n)
            if best is None or lb > best[1]:
                best = (k, lb, n, m)
        if not best:
            rows.append({"validate": list(w), "chosen": None})
            continue
        k = best[0]
        vn, vm, _ = _pool([r[3:6] for r in win[k][w]])
        rows.append({"validate": list(w), "chosen": describe(k), "key": k, "train_n": best[2],
                     "train_mean_r": _r(best[3]), "validate_n": vn, "validate_mean_r": _r(vm)})
        if vn and vm is not None:
            val_means.append(vm)
            val_n += vn
    out = {"group": group, "stocks": stocks, "folds": rows, "wf_trades": val_n}
    checks = {}
    if len(val_means) >= 4:
        mu = sum(val_means) / len(val_means)
        sd = math.sqrt(sum((x - mu) ** 2 for x in val_means) / (len(val_means) - 1))
        lb = mu - Z_LB * sd / math.sqrt(len(val_means))
        out.update(wf_fold_mean_r=_r(mu), wf_fold_lb90_r=_r(lb),
                   wf_folds_positive_pct=_r(sum(1 for x in val_means if x > 0) / len(val_means) * 100, 1))
        checks["wf_expectancy"] = lb > 0
        checks["wf_folds"] = sum(1 for x in val_means if x > 0) / len(val_means) >= MIN_FOLD_POSITIVE
    else:
        checks["wf_expectancy"] = checks["wf_folds"] = False
    # final choice on the last fold's train + validate windows together (April 2025 to the hold-out)
    best = None
    for k in keys:
        last = win[k][windows[-1]]
        n1, m1, s1 = _pool([r[0:3] for r in last])
        n2, m2, s2 = _pool([r[3:6] for r in last])
        n, m, sd = _pool([[n1, m1, s1], [n2, m2, s2]])
        if n < POOL_MIN_TRAIN or m is None or m <= 0 or not sd:
            continue
        lb = m - POOL_SE * sd / math.sqrt(n)
        if best is None or lb > best[1]:
            best = (k, lb, n, m)
    if best:
        k = best[0]
        hn, hm, hs = _pool([cf[s]["configs"][k]["holdout"] for s in stocks])
        hlb = hm - POOL_SE * hs / math.sqrt(hn) if hn and hm is not None and hs else None
        per_stock = {}
        stock_wf = {s: _pool([f[3:6] for f in cf[s]["configs"][k]["folds"]]) for s in stocks}
        _, group_m, _ = _pool([list(v) for v in stock_wf.values()])
        for s in stocks:
            n_s, m_s, sd_s = stock_wf[s]
            h = cf[s]["configs"][k]["holdout"]
            ok = bool(n_s >= 15 and m_s is not None and sd_s and group_m is not None
                      and m_s >= group_m - Z_LB * sd_s / math.sqrt(n_s))
            per_stock[s] = {"wf_n": n_s, "wf_mean_r": _r(m_s), "holdout_n": h[0], "holdout_mean_r": h[1],
                            "applies": ok}
        out["final_choice"] = {"chosen": describe(k), "key": k, "train_n": best[2], "train_mean_r": _r(best[3]),
                               "holdout_n": hn, "holdout_mean_r": _r(hm), "holdout_lb_r": _r(hlb),
                               "per_stock": per_stock}
        checks["holdout_trades"] = hn >= MIN_HOLD_TRADES
        checks["holdout_result"] = hlb is not None and hlb > 0
    else:
        checks["holdout_trades"] = checks["holdout_result"] = False
        out["final_choice"] = None
    out["checks"] = checks
    out["failed"] = [c for c, v in checks.items() if not v]
    out["verdict"] = "VALIDATED" if not out["failed"] else "NO TRADE"
    if out["verdict"] == "VALIDATED":
        out["applies_to"] = [s for s, v in out["final_choice"]["per_stock"].items() if v["applies"]]
    return out


def pooled_all(symbols: list[str]) -> dict:
    cf = _load_configs(symbols)
    groups = {"NIFTY 100 (all stocks)": list(cf)}
    meta = {s["symbol"]: s for s in universe.stocks()}
    for s in cf:
        sec = universe.SECTOR_INDEX.get(meta.get(s, {}).get("industry", ""))
        if sec:
            groups.setdefault(sec, []).append(s)
    res = [pooled(g, v, cf) for g, v in groups.items()]
    doc = {"generated": store.ist_now().isoformat(timespec="seconds"), "groups": res,
           "rules": {"choice": "per fold, the configuration with the highest pooled mean net R minus %.0f standard "
                               "errors on train (>= %d pooled trades)" % (POOL_SE, POOL_MIN_TRAIN),
                     "wf_expectancy": "the 90 % lower bound of the mean of the fold results > 0",
                     "wf_folds": "positive in at least %d %% of folds" % (MIN_FOLD_POSITIVE * 100),
                     "holdout": "configuration chosen on the last fold, pooled hold-out mean minus %.0f standard "
                                "errors > 0 with >= %d trades" % (POOL_SE, MIN_HOLD_TRADES),
                     "applies": "a stock uses it only if its own walk-forward mean with it is not significantly "
                                "below the group's (one-sided 95 %), with >= 15 trades"}}
    (OUT / "_pooled.json").write_text(json.dumps(doc, indent=1, default=str), encoding="utf-8")
    return doc


def summary(docs: list[dict]) -> dict:
    rows = []
    for d in docs:
        fc = d.get("final_choice") or {}
        wf = d.get("walk_forward") or {}
        rows.append({"symbol": d["symbol"], "verdict": d["verdict"], "failed": d.get("failed", []),
                     "reason": d.get("reason"),
                     "strategy": (fc.get("chosen") or {}) if d["verdict"] == "VALIDATED" else None,
                     "final_choice": fc.get("chosen"), "wf_trades": wf.get("trades"),
                     "wf_expectancy_r": wf.get("expectancy_r"), "wf_ci90_r": wf.get("ci90_r"),
                     "wf_profit_factor": wf.get("profit_factor"), "wf_folds_positive_pct": wf.get("folds_positive_pct"),
                     "holdout": (fc.get("holdout") or None)})
    return {"generated": store.ist_now().isoformat(timespec="seconds"), "holdout_from": config.HOLDOUT_START.isoformat(),
            "checks": CHECKS, "count": len(rows),
            "validated": sum(1 for r in rows if r["verdict"] == "VALIDATED"), "rows": rows}


def finish(docs: list[dict]) -> dict:
    """Universe baseline, the pooled sector / universe pass, the summary and the run registry."""
    for d in docs:
        if d.get("checks"):
            for c, v in d["checks"].items():
                v["rule"] = CHECKS.get(c, v["rule"])
            (OUT / ("%s.json" % d["symbol"])).write_text(json.dumps(d, indent=1, default=str), encoding="utf-8")
    universe_baseline(docs)
    pool = pooled_all([d["symbol"] for d in docs])
    groups = {g["group"]: g for g in pool["groups"] if g["verdict"] == "VALIDATED"}
    s = summary(docs)
    for row in s["rows"]:
        if row["verdict"] == "VALIDATED":
            continue
        for name, g in sorted(groups.items(), key=lambda kv: kv[0].startswith("NIFTY 100")):
            if row["symbol"] in g.get("applies_to", []):
                row["verdict"] = "VALIDATED (group)"
                row["group"] = name
                row["strategy"] = g["final_choice"]["chosen"]
                break
    s["validated_group"] = sum(1 for r in s["rows"] if r["verdict"] == "VALIDATED (group)")
    s["pooled_groups"] = [{k: g.get(k) for k in ("group", "verdict", "failed", "wf_trades", "wf_fold_mean_r",
                                                 "wf_fold_lb90_r", "wf_folds_positive_pct")} |
                          {"final_choice": (g.get("final_choice") or {}).get("chosen"),
                           "holdout_mean_r": (g.get("final_choice") or {}).get("holdout_mean_r"),
                           "stocks": len(g.get("stocks", []))} for g in pool["groups"]]
    (OUT / "_summary.json").write_text(json.dumps(s, indent=1, default=str), encoding="utf-8")
    with (OUT / "registry.jsonl").open("a", encoding="utf-8") as fh:
        fh.write(json.dumps({"run": store.ist_now().isoformat(timespec="seconds"), "code": _git_rev(),
                             "stocks": len(docs), "validated": s["validated"], "validated_group": s["validated_group"],
                             "configs_per_stock": 17 * 4 * 3 * 2 * len(bt.EXITS),
                             "rules": CHECKS, "holdout_from": config.HOLDOUT_START.isoformat()}) + "\n")
    return s


def main(argv: list[str]) -> int:
    from concurrent.futures import ProcessPoolExecutor

    if argv[:1] == ["pooled"]:
        docs = [json.loads(f.read_text(encoding="utf-8")) for f in sorted(OUT.glob("*.json"))
                if not f.name.startswith("_")]
        s = finish(docs)
        print("validated: %d own, %d through a group, of %d" % (s["validated"], s["validated_group"], len(docs)))
        return 0
    syms = argv or [s["symbol"] for s in universe.stocks()]
    OUT.mkdir(parents=True, exist_ok=True)
    docs = []
    with ProcessPoolExecutor(6) as ex:
        for k, (sym, doc) in enumerate(ex.map(_one, syms), 1):
            docs.append(doc)
            wf = doc.get("walk_forward") or {}
            print("%3d/%d %-12s %-10s wf n=%s exp=%s failed=%s" % (k, len(syms), sym, doc["verdict"], wf.get("trades"),
                                                                    wf.get("expectancy_r"), ",".join(doc.get("failed", []))),
                  flush=True)
    if not argv:
        s = finish(docs)
        print("validated: %d own, %d through a group, of %d" % (s["validated"], s["validated_group"], len(docs)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
