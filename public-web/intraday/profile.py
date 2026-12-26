"""Phase 2: one behaviour profile per NIFTY 100 stock, computed only from research-period data
(config.RESEARCH_START to the day before config.HOLDOUT_START). No field is filled by hand: each is a
measurement with its sample size, or 'pending' when it needs the Phase 3 backtests.

Sections
  behaviour   ranges, gaps, trend days, time of day, momentum vs mean reversion
  dependency  NIFTY 50 / sector index / S&P 500, up and down capture, market regimes
  indicators  does each indicator's state predict the next 30 minutes or the rest of the day?
  patterns    forward returns, MFE / MAE and net-of-cost result of 11 price-action patterns, per side
  catalysts   results days and tagged announcements: move size, share of big days, post-results drift
  driver      technical / indicator / pattern / news / sector / market / mixed, from the measurements

Units: moves are in multiples of the previous sessions' daily ATR ('ATR'), so stocks compare fairly.
Significance: 90 % day-clustered intervals, Bonferroni-adjusted for the number of tests in a section.

    py -m intraday.profile [SYMBOL ...]       # all stocks when none given"""

from __future__ import annotations

import bisect
import datetime as _dt
import json
import sys
import urllib.request
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from . import catalysts, config, costs, indicators as ind, patterns, store, universe
from .bars import Bar, by_day, minute_of_session
from .stats import clustered_mean, corr, beta, median, quantile, r2_two, residuals, rnd, z_for

OUT = store.HERE.parent / "workspace" / "intraday" / "profiles"
GLOBAL = store.HERE.parent / "workspace" / "global"
MIN_BARS = 60                  # a normal session; shorter ones (special sessions, halts) are skipped
SAMPLE_STEP = 3                # indicator samples every 15 minutes
SAMPLE_FROM, SAMPLE_TO = 30, 315   # 09:45 to 14:30 bar starts
H30 = 6
H60 = 12
VIX_BANDS = (13.0, 18.0)


# ---------------------------------------------------------------- data

def sessions_of(sym: str, start: _dt.date = config.RESEARCH_START,
                end: _dt.date | None = None) -> dict[_dt.date, list[Bar]]:
    end = end or config.HOLDOUT_START - _dt.timedelta(days=1)
    special = store.special_sessions()
    return {d: v for d, v in by_day(store.load(sym, start, end)).items() if d not in special and len(v) >= MIN_BARS}


def daily_rows(sess: dict[_dt.date, list[Bar]]) -> list[dict]:
    rows = []
    for d in sorted(sess):
        v = sess[d]
        rows.append({"date": d, "o": v[0].o, "h": max(b.h for b in v), "l": min(b.l for b in v), "c": v[-1].c})
    dbars = [Bar(_dt.datetime.combine(r["date"], _dt.time(9, 15)), r["o"], r["h"], r["l"], r["c"]) for r in rows]
    atr = ind.atr(dbars, 14)
    for k, r in enumerate(rows):
        r["atr_prev"] = atr[k - 1] if k else None
        r["prev"] = rows[k - 1] if k else None
    return rows


def us_closes() -> dict[_dt.date, float]:
    """S&P 500 daily closes from Yahoo (cached a day in workspace/global)."""
    GLOBAL.mkdir(parents=True, exist_ok=True)
    p = GLOBAL / "GSPC.json"
    if p.exists() and (store.ist_now() - _dt.datetime.fromtimestamp(p.stat().st_mtime)).days < 1:
        doc = json.loads(p.read_text(encoding="utf-8"))
    else:
        url = "https://query1.finance.yahoo.com/v8/finance/chart/%5EGSPC?range=10y&interval=1d"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 (compatible; india-intraday/1.0)"})
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                doc = json.load(r)
            p.write_text(json.dumps(doc), encoding="utf-8")
        except Exception:  # noqa: BLE001
            if not p.exists():
                return {}
            doc = json.loads(p.read_text(encoding="utf-8"))
    res = doc["chart"]["result"][0]
    out = {}
    for ts, c in zip(res["timestamp"], res["indicators"]["quote"][0]["close"]):
        if c is not None:
            out[(_dt.datetime.utcfromtimestamp(ts) - _dt.timedelta(hours=5)).date()] = c
    return out


# ---------------------------------------------------------------- behaviour

def behaviour(rows: list[dict], sess: dict[_dt.date, list[Bar]], cost_pct: float) -> dict:
    rng = [(r["h"] - r["l"]) / r["o"] * 100 for r in rows]
    eff = [abs(r["c"] - r["o"]) / (r["h"] - r["l"]) for r in rows if r["h"] > r["l"]]
    atrp = [r["atr_prev"] / r["prev"]["c"] * 100 for r in rows if r["atr_prev"] and r["prev"]]
    gaps, fill, cont = [], [], []
    for r in rows:
        p = r["prev"]
        if not p:
            continue
        g = (r["o"] / p["c"] - 1) * 100
        gaps.append(g)
        if abs(g) >= 0.5:
            fill.append(r["l"] <= p["c"] if g > 0 else r["h"] >= p["c"])
            cont.append((r["c"] > r["o"]) if g > 0 else (r["c"] < r["o"]))
    first_hour, hod, lod = [], [], []
    buckets = ((0, 60, "09:15-10:15"), (60, 165, "10:15-12:00"), (165, 285, "12:00-14:00"), (285, 375, "14:00-15:30"))
    r5, ac_x, ac_y, v6 = [], [], [], []
    for d, v in sess.items():
        dh, dl = max(b.h for b in v), min(b.l for b in v)
        if dh > dl:
            fh = [b for b in v if minute_of_session(b.t) < 60]
            first_hour.append((max(b.h for b in fh) - min(b.l for b in fh)) / (dh - dl))
        hod.append(minute_of_session(next(b.t for b in v if b.h == dh)))
        lod.append(minute_of_session(next(b.t for b in v if b.l == dl)))
        rets = [b.c / a.c - 1 for a, b in zip(v, v[1:]) if a.c]
        r5 += rets
        ac_x += rets[:-1]
        ac_y += rets[1:]
        v6 += [sum(rets[k:k + 6]) for k in range(0, len(rets) - 5, 6)]
    var5 = sum(x * x for x in r5) / len(r5) if r5 else None
    var30 = sum(x * x for x in v6) / len(v6) if v6 else None

    def share(xs):
        return {lab: rnd(sum(1 for x in xs if lo <= x < hi) / len(xs) * 100, 1) for lo, hi, lab in buckets} if xs else {}

    vr = var30 / (6 * var5) if var5 and var30 else None
    return {
        "sessions": len(rows),
        "range_pct": {"median": rnd(median(rng), 2), "p90": rnd(quantile(rng, 0.9), 2)},
        "atr_pct_median": rnd(median(atrp), 2),
        "range_cost_ratio": rnd(median(rng) / cost_pct, 1) if cost_pct else None,
        "gap": {"median_abs_pct": rnd(median([abs(g) for g in gaps]), 2),
                "share_over_1pct": rnd(sum(1 for g in gaps if abs(g) > 1) / len(gaps) * 100, 1) if gaps else None,
                "fill_rate_pct": rnd(sum(fill) / len(fill) * 100, 1) if fill else None,
                "continuation_pct": rnd(sum(cont) / len(cont) * 100, 1) if cont else None, "n_gaps_over_half_pct": len(fill)},
        "efficiency_median": rnd(median(eff), 3),
        "trend_day_pct": rnd(sum(1 for e in eff if e >= 0.6) / len(eff) * 100, 1) if eff else None,
        "first_hour_share_of_range": rnd(median(first_hour), 3),
        "day_high_set_pct": share(hod), "day_low_set_pct": share(lod),
        "autocorr_5m": rnd(corr(ac_x, ac_y), 4), "variance_ratio_30m": rnd(vr, 3),
        "character": ("trending (moves extend)" if vr and vr > 1.1 else
                      "mean-reverting (moves fade)" if vr and vr < 0.9 else "neutral"),
    }


# ---------------------------------------------------------------- dependency

def _c2c(rows: list[dict]) -> dict[_dt.date, float]:
    return {r["date"]: (r["c"] / r["prev"]["c"] - 1) * 100 for r in rows if r["prev"]}


def dependency(rows: list[dict], nifty: list[dict], sector: list[dict] | None, us: dict[_dt.date, float],
               sess: dict, nsess: dict, vix: dict[_dt.date, float]) -> dict:
    s, n = _c2c(rows), _c2c(nifty)
    sc = _c2c(sector) if sector else {}
    days = sorted(set(s) & set(n) & (set(sc) if sc else set(n)))
    ys, xn = [s[d] for d in days], [n[d] for d in days]
    out = {"days": len(days), "corr_nifty": rnd(corr(ys, xn)), "beta_nifty": rnd(beta(ys, xn)),
           "r2_nifty": rnd((corr(ys, xn) or 0) ** 2)}
    if sc:
        xs = [sc[d] for d in days]
        out["corr_sector"] = rnd(corr(ys, xs))
        out["beta_sector"] = rnd(beta(ys, xs))
        r2 = r2_two(ys, xn, xs)
        out["r2_nifty_sector"] = rnd(r2)
        out["sector_beyond_nifty_corr"] = rnd(corr(residuals(ys, xn), residuals(xs, xn)))
        out["independence"] = rnd(1 - r2) if r2 is not None else None
    up = [d for d in days if n[d] > 0.5]
    dn = [d for d in days if n[d] < -0.5]
    if up and dn:
        out["up_capture"] = rnd(sum(s[d] for d in up) / sum(n[d] for d in up), 2)
        out["down_capture"] = rnd(sum(s[d] for d in dn) / sum(n[d] for d in dn), 2)
        out["n_up_days"], out["n_down_days"] = len(up), len(dn)
    # 5-minute co-movement inside the session
    xi, yi = [], []
    for d in days[-250:]:
        a, b = sess.get(d), nsess.get(d)
        if not a or not b:
            continue
        nb = {x.t: x.c for x in b}
        prev_s = prev_n = None
        for x in a:
            if x.t in nb:
                if prev_s is not None:
                    yi.append(x.c / prev_s - 1)
                    xi.append(nb[x.t] / prev_n - 1)
                prev_s, prev_n = x.c, nb[x.t]
    out["corr_nifty_5m_last_250d"] = rnd(corr(yi, xi))
    # global: S&P 500 last session before the Indian open vs the stock's (and Nifty's) opening gap
    us_days = sorted(us)
    us_ret = {d2: (us[d2] / us[d1] - 1) * 100 for d1, d2 in zip(us_days, us_days[1:])}
    gx, gy, gn = [], [], []
    for r in rows:
        if not r["prev"]:
            continue
        k = bisect.bisect_left(us_days, r["date"]) - 1
        if k < 1 or (r["date"] - us_days[k]).days > 4:
            continue
        gx.append(us_ret[us_days[k]])
        gy.append((r["o"] / r["prev"]["c"] - 1) * 100)
    nmap = {x["date"]: x for x in nifty}
    for r in rows:
        x = nmap.get(r["date"])
        if x and x["prev"]:
            k = bisect.bisect_left(us_days, r["date"]) - 1
            if k >= 1 and (r["date"] - us_days[k]).days <= 4:
                gn.append(((x["o"] / x["prev"]["c"] - 1) * 100, us_ret[us_days[k]]))
    out["corr_gap_vs_sp500"] = rnd(corr(gx, gy))
    out["nifty_corr_gap_vs_sp500"] = rnd(corr([b for _, b in gn], [a for a, _ in gn]))
    out["n_gap_days"] = len(gx)
    # regimes known before the session: Nifty trend (close vs EMA 20 / 50) and India VIX band
    ncl = [x["c"] for x in nifty]
    e20, e50 = ind.ema(ncl, 20), ind.ema(ncl, 50)
    reg = {}
    for k in range(1, len(nifty)):
        c, a, b = ncl[k - 1], e20[k - 1], e50[k - 1]
        if a is None or b is None:
            continue
        reg[nifty[k]["date"]] = "up" if c > a > b else ("down" if c < a < b else "sideways")
    table = {}
    for r in rows:
        d = r["date"]
        keys = []
        if d in reg:
            keys.append("nifty " + reg[d])
        pv = vix.get(d)
        if pv is not None:
            keys.append("VIX " + ("low" if pv < VIX_BANDS[0] else "high" if pv > VIX_BANDS[1] else "normal"))
        mv = abs(r["c"] - r["o"]) / r["o"] * 100
        for kk in keys:
            table.setdefault(kk, []).append((mv, (r["h"] - r["l"]) / r["o"] * 100, (r["c"] - r["o"]) / r["o"] * 100))
    out["regimes"] = {k: {"days": len(v), "median_directional_move_pct": rnd(median([a for a, _, _ in v]), 2),
                          "median_range_pct": rnd(median([b for _, b, _ in v]), 2),
                          "mean_open_to_close_pct": rnd(sum(c for _, _, c in v) / len(v), 3)}
                      for k, v in sorted(table.items()) if len(v) >= 20}
    trend_rows = {k: v for k, v in out["regimes"].items() if k.startswith("nifty")}
    if trend_rows:
        best = max(trend_rows, key=lambda k: trend_rows[k]["median_directional_move_pct"] or 0)
        out["best_regime_for_movement"] = best
    return out


# ---------------------------------------------------------------- indicators

SIGNALS = ["ema9_vs_20", "ema20_vs_50", "price_vs_ema200", "price_vs_vwap", "rsi_60_40", "macd_hist",
           "adx_di", "supertrend", "bollinger_break", "rel_volume_bar", "cpr", "pivot_r1_s1"]


def _series(flat: list[Bar]) -> dict:
    cl = [b.c for b in flat]
    adx, pdi, mdi = ind.adx(flat, 14)
    mid, up, lo, _ = ind.bollinger(cl, 20, 2)
    return {"ema9": ind.ema(cl, 9), "ema20": ind.ema(cl, 20), "ema50": ind.ema(cl, 50), "ema200": ind.ema(cl, 200),
            "rsi": ind.rsi(cl, 14), "macd": ind.macd(cl)[2], "adx": adx, "pdi": pdi, "mdi": mdi,
            "st": ind.supertrend(flat, 10, 3)[1], "bbu": up, "bbl": lo, "vwap": ind.session_vwap(flat),
            "rvol": ind.relative_volume(flat, 20, 10)}


def _sgn(x) -> int:
    return 0 if x is None or x == 0 else (1 if x > 0 else -1)


def signal_values(s: dict, g: int, b: Bar, lv: dict) -> dict[str, int]:
    def diff(a, c):
        return None if a is None or c is None else a - c
    adx = s["adx"][g]
    rv = s["rvol"][g]
    return {
        "ema9_vs_20": _sgn(diff(s["ema9"][g], s["ema20"][g])),
        "ema20_vs_50": _sgn(diff(s["ema20"][g], s["ema50"][g])),
        "price_vs_ema200": _sgn(diff(b.c, s["ema200"][g])),
        "price_vs_vwap": _sgn(diff(b.c, s["vwap"][g])),
        "rsi_60_40": 0 if s["rsi"][g] is None else (1 if s["rsi"][g] > 60 else -1 if s["rsi"][g] < 40 else 0),
        "macd_hist": _sgn(s["macd"][g]),
        "adx_di": 0 if adx is None or adx <= 25 else _sgn(diff(s["pdi"][g], s["mdi"][g])),
        "supertrend": s["st"][g] or 0,
        "bollinger_break": 0 if s["bbu"][g] is None else (1 if b.c > s["bbu"][g] else -1 if b.c < s["bbl"][g] else 0),
        "rel_volume_bar": 0 if rv is None or rv < 1.5 else _sgn(b.c - b.o),
        "cpr": 0 if not lv else (1 if b.c > lv["tc"] else -1 if b.c < lv["bc"] else 0),
        "pivot_r1_s1": 0 if not lv else (1 if b.c > lv["r1"] else -1 if b.c < lv["s1"] else 0),
    }


def indicator_study(sess: dict, rows: list[dict], cost_atr: float) -> dict:
    days = sorted(sess)
    flat = [b for d in days for b in sess[d]]
    s = _series(flat)
    lvmap = {}
    rmap = {r["date"]: r for r in rows}
    for r in rows:
        if r["prev"]:
            p = r["prev"]
            lvmap[r["date"]] = ind.pivots(p["h"], p["l"], p["c"])
    samples = []
    base_mfe, base_mae = [], []
    off = 0
    for d in days:
        v = sess[d]
        a = rmap[d]["atr_prev"]
        j = patterns.flat_index(v, config.FLAT_BY)
        if a:
            for i in range(len(v)):
                m = minute_of_session(v[i].t)
                if m < SAMPLE_FROM or m > SAMPLE_TO or (m - SAMPLE_FROM) % (5 * SAMPLE_STEP) or i + H30 >= j:
                    continue
                e = v[i + 1].o
                samples.append((d, signal_values(s, off + i, v[i], lvmap.get(d)),
                                (v[i + H30].c - e) / a, (v[j].o - e) / a))
                win = v[i + 1:j]
                if win:
                    base_mfe.append((max(x.h for x in win) - e) / a)
                    base_mae.append((e - min(x.l for x in win)) / a)
        off += len(v)
    # remove the stock's own drift so a trend-following state does not look predictive just because the
    # stock rose (or fell) over the period
    drift30 = sum(x[2] for x in samples) / len(samples) if samples else 0.0
    driftcl = sum(x[3] for x in samples) / len(samples) if samples else 0.0
    acc = {k: {"30m": {}, "close": {}} for k in SIGNALS}
    for d, sig, f30, fcl in samples:
        for k, val in sig.items():
            if val:
                acc[k]["30m"].setdefault(d, []).append(val * (f30 - drift30))
                acc[k]["close"].setdefault(d, []).append(val * (fcl - driftcl))
    tests = len(SIGNALS) * 2
    zb = z_for(0.90, tests)
    out = {}
    for k in SIGNALS:
        res = {}
        for h in ("30m", "close"):
            g = list(acc[k][h].values())
            st = clustered_mean(g, config.Z90)
            stb = clustered_mean(g, zb)
            verdict = "no edge"
            if stb["lo"] is not None and stb["lo"] > 0:
                verdict = "follow"
            elif stb["hi"] is not None and stb["hi"] < 0:
                verdict = "fade"
            res[h] = {"n": st["n"], "days": st["days"], "mean_atr": rnd(st["mean"], 4), "lo90": rnd(st["lo"], 4),
                      "hi90": rnd(st["hi"], 4), "hit_pct": rnd(st["hit"] * 100, 1) if st["hit"] is not None else None,
                      "verdict": verdict, "beats_cost": bool(st["mean"] is not None and abs(st["mean"]) > cost_atr)}
        out[k] = res
    return {"signals": out, "tests": tests, "cost_atr": rnd(cost_atr, 4),
            "drift_removed_atr": {"30m": rnd(drift30, 4), "close": rnd(driftcl, 4)},
            "baseline_any_time": {"n": len(base_mfe), "mfe_to_close_median_atr": rnd(median(base_mfe), 3),
                                  "mae_to_close_median_atr": rnd(median(base_mae), 3)},
            "significant": [k for k in SIGNALS if any(out[k][h]["verdict"] != "no edge" for h in out[k])],
            "useful": [k for k in SIGNALS if any(out[k][h]["verdict"] != "no edge"
                                                 and abs(out[k][h]["mean_atr"] or 0) >= cost_atr / 2 for h in out[k])]}


# ---------------------------------------------------------------- patterns

def pattern_study(sess: dict, rows: list[dict], cost_atr_of, event_days: set) -> dict:
    days = sorted(sess)
    flat = [b for d in days for b in sess[d]]
    vw = ind.session_vwap(flat)
    rmap = {r["date"]: r for r in rows}
    acc: dict[tuple[str, int], dict] = {}
    off = 0
    for d in days:
        v = sess[d]
        r = rmap[d]
        p = r["prev"]
        a = r["atr_prev"]
        if p and a:
            lv = ind.pivots(p["h"], p["l"], p["c"])
            ctx = patterns.Ctx(p["h"], p["l"], p["c"], lv["r1"], lv["s1"], a, vw[off:off + len(v)])
            j = patterns.flat_index(v, config.FLAT_BY)
            for ev in patterns.detect(v, ctx):
                if ev.i + 1 >= j:
                    continue
                e = v[ev.i + 1].o
                win = v[ev.i + 1:j]
                w60 = win[:H60]
                sd = ev.side

                def fav(ws):
                    return (max(x.h for x in ws) - e) / a if sd > 0 else (e - min(x.l for x in ws)) / a

                def adv(ws):
                    return (e - min(x.l for x in ws)) / a if sd > 0 else (max(x.h for x in ws) - e) / a
                r30 = sd * (win[min(H30, len(win)) - 1].c - e) / a
                r60 = sd * (w60[-1].c - e) / a
                rcl = sd * (v[j].o - e) / a
                c_atr = cost_atr_of(e, a)
                slot = acc.setdefault((ev.name, sd), {"r30": {}, "r60": {}, "net": {}, "mfe": [], "mae": [],
                                                      "mfe60": [], "mae60": [], "ev_net": {}, "times": []})
                slot["r30"].setdefault(d, []).append(r30)
                slot["r60"].setdefault(d, []).append(r60)
                slot["net"].setdefault(d, []).append(rcl - c_atr)
                if d in event_days:
                    slot["ev_net"].setdefault(d, []).append(rcl - c_atr)
                slot["mfe"].append(fav(win))
                slot["mae"].append(adv(win))
                slot["mfe60"].append(fav(w60))
                slot["mae60"].append(adv(w60))
                slot["times"].append(minute_of_session(v[ev.i + 1].t))
        off += len(v)
    tests = max(len(acc), 1)
    zb = z_for(0.90, tests)
    out = []
    for (name, sd), sl in sorted(acc.items()):
        net = clustered_mean(list(sl["net"].values()), config.Z90)
        netb = clustered_mean(list(sl["net"].values()), zb)
        r60 = clustered_mean(list(sl["r60"].values()), config.Z90)
        r30 = clustered_mean(list(sl["r30"].values()), config.Z90)
        evn = clustered_mean(list(sl["ev_net"].values()), config.Z90)
        verdict = "no edge"
        if netb["lo"] is not None and netb["lo"] > 0:
            verdict = "edge after costs"
        elif netb["hi"] is not None and netb["hi"] < 0:
            verdict = "loses after costs"
        out.append({"pattern": name, "label": patterns.NAMES[name], "side": "LONG" if sd > 0 else "SHORT",
                    "n": net["n"], "days": net["days"], "per_year": rnd(net["n"] / max(len(days), 1) * 248, 1),
                    "ret30_atr": rnd(r30["mean"], 4), "ret60_atr": rnd(r60["mean"], 4),
                    "net_to_close_atr": rnd(net["mean"], 4), "net_lo90": rnd(net["lo"], 4), "net_hi90": rnd(net["hi"], 4),
                    "win_pct": rnd(net["hit"] * 100, 1) if net["hit"] is not None else None,
                    "mfe_median_atr": rnd(median(sl["mfe"]), 3), "mae_median_atr": rnd(median(sl["mae"]), 3),
                    "mfe60_median_atr": rnd(median(sl["mfe60"]), 3), "mae60_median_atr": rnd(median(sl["mae60"]), 3),
                    "median_entry": _hhmm(median(sl["times"])),
                    "event_day_n": evn["n"], "event_day_net_atr": rnd(evn["mean"], 4), "verdict": verdict})
    return {"tests": tests, "rows": out,
            "edges": [f"{x['label']} {x['side']}" for x in out if x["verdict"] == "edge after costs"]}


def _hhmm(m) -> str | None:
    if m is None:
        return None
    t = 9 * 60 + 15 + int(m)
    return "%02d:%02d" % (t // 60, t % 60)


# ---------------------------------------------------------------- catalysts

def catalyst_study(rows: list[dict], evmap: dict[_dt.date, set], nifty_rows: list[dict] | None = None,
                   beta: float | None = None) -> dict:
    c2c = {r["date"]: abs(r["c"] / r["prev"]["c"] - 1) * 100 for r in rows if r["prev"]}
    signed = {r["date"]: (r["c"] / r["prev"]["c"] - 1) * 100 for r in rows if r["prev"]}
    nret = {r["date"]: (r["c"] / r["prev"]["c"] - 1) * 100 for r in (nifty_rows or []) if r["prev"]}
    # stock-specific move: what is left after the market's share (beta x NIFTY 50)
    own = {d: abs(v - (beta or 0) * nret[d]) for d, v in signed.items() if d in nret} if beta is not None else {}
    rng = {r["date"]: (r["h"] - r["l"]) / r["o"] * 100 for r in rows}
    days = sorted(c2c)
    res_days = [d for d in days if "results" in evmap.get(d, ())]
    any_days = [d for d in days if evmap.get(d)]
    quiet = [d for d in days if not evmap.get(d)]
    out = {"results_days": len(res_days), "event_days": len(any_days), "quiet_days": len(quiet)}
    if res_days and quiet:
        out["results_move_ratio"] = rnd(median([c2c[d] for d in res_days]) / median([c2c[d] for d in quiet]), 2)
        out["results_range_ratio"] = rnd(median([rng[d] for d in res_days]) / median([rng[d] for d in quiet]), 2)
        out["results_median_move_pct"] = rnd(median([c2c[d] for d in res_days]), 2)
    if any_days and quiet:
        out["event_move_ratio"] = rnd(median([c2c[d] for d in any_days]) / median([c2c[d] for d in quiet]), 2)
    if days:
        cut = quantile([c2c[d] for d in days], 0.9)
        big = [d for d in days if c2c[d] >= cut]
        out["big_move_days"] = len(big)
        out["big_raw_days_with_event_pct"] = rnd(sum(1 for d in big if evmap.get(d)) / len(big) * 100, 1) if big else None
        out["base_event_day_pct"] = rnd(len(any_days) / len(days) * 100, 1)
    if own:
        cut = quantile(list(own.values()), 0.9)
        big = [d for d in own if own[d] >= cut]
        out["big_own_move_days"] = len(big)
        out["big_days_with_event_pct"] = rnd(sum(1 for d in big if evmap.get(d)) / len(big) * 100, 1) if big else None
        res = [own[d] for d in res_days if d in own]
        qo = [own[d] for d in quiet if d in own]
        if res and qo:
            out["results_own_move_ratio"] = rnd(median(res) / median(qo), 2)
    idx = {d: k for k, d in enumerate(days)}
    cont = []
    for d in res_days:
        k = idx[d]
        if k + 3 < len(days) and abs(signed[d]) >= 1:
            nxt = sum(signed[days[k + q]] for q in (1, 2, 3))
            cont.append((signed[d] > 0) == (nxt > 0))
    out["post_results_continuation_pct"] = rnd(sum(cont) / len(cont) * 100, 1) if cont else None
    out["post_results_n"] = len(cont)
    tag_counts: dict[str, int] = {}
    for d in days:
        for t in evmap.get(d, ()):
            tag_counts[t] = tag_counts.get(t, 0) + 1
    out["events_by_tag"] = dict(sorted(tag_counts.items(), key=lambda kv: -kv[1]))
    return out


# ---------------------------------------------------------------- driver class

RULES = {
    "market": "R-squared of daily returns on NIFTY 50 >= 0.45",
    "sector": "correlation with the sector index beyond NIFTY 50 >= 0.40",
    "news": "results days move >= 1.8x quiet days AND >= 35 % of the biggest 10 % stock-specific moves "
            "(return minus beta x NIFTY 50) fall on results or announcement days",
    "indicator": ">= 2 indicators with a significant edge (follow or fade) after correction that is at least half "
                 "the round-trip cost",
    "pattern": ">= 1 pattern with a significant edge after costs after correction",
}


def driver(dep: dict, ind_s: dict, pat: dict, cat: dict) -> dict:
    hits = []
    if (dep.get("r2_nifty") or 0) >= 0.45:
        hits.append("market")
    if (dep.get("sector_beyond_nifty_corr") or 0) >= 0.40:
        hits.append("sector")
    if (cat.get("results_move_ratio") or 0) >= 1.8 and (cat.get("big_days_with_event_pct") or 0) >= 35:
        hits.append("news")
    if len(ind_s["useful"]) >= 2:
        hits.append("indicator")
    if pat["edges"]:
        hits.append("pattern")
    tech = "indicator" in hits and "pattern" in hits
    others = [h for h in hits if h not in ("indicator", "pattern")]
    if tech and not others:
        cls = "Technical-driven"
    elif len(hits) == 1:
        cls = {"market": "Market-driven", "sector": "Sector-driven", "news": "News-driven",
               "indicator": "Indicator-driven", "pattern": "Pattern-driven"}[hits[0]]
    elif hits:
        cls = "Mixed-driven"
    else:
        cls = "Mixed-driven (no single driver measured)"
    return {"class": cls, "drivers": hits, "rules": RULES}


# ---------------------------------------------------------------- build

def build(sym: str, refs: dict | None = None) -> dict:
    meta = next((s for s in universe.stocks() if s["symbol"] == sym), None)
    if not meta:
        raise ValueError("%s is not in the NIFTY 100 list" % sym)
    refs = refs or load_refs()
    sess = sessions_of(sym)
    if len(sess) < 120:
        return {"symbol": sym, "ok": False, "reason": "only %d research sessions (need 120)" % len(sess)}
    rows = daily_rows(sess)
    price = rows[-1]["c"]
    bar_vals = [(b.h + b.l + b.c) / 3 * b.v for d in list(sess)[-60:] for b in sess[d]]
    med_bar = median(bar_vals)
    cost_pct = costs.cost_pct(price, med_bar)
    atr_now = rows[-1]["atr_prev"] or 0
    slip = costs.slippage_bps(med_bar)

    def cost_atr_of(entry: float, a: float) -> float:
        q = costs.quantity(entry)
        if not q:
            return 0.0
        rt = costs.round_trip("BUY", entry, entry, q, slip, slip)
        return -rt["net"] / q / a

    cost_atr = cost_atr_of(price, atr_now) if atr_now else 0.0
    sector_sym = meta["sector_index"]
    sect = refs["daily"].get(sector_sym)
    sessions_sorted = sorted(sess)
    evmap = catalysts.event_sessions(catalysts.load(sym), sessions_sorted)
    beh = behaviour(rows, sess, cost_pct)
    dep = dependency(rows, refs["daily"]["NIFTY50"], sect, refs["us"], sess, refs["nifty_sess"], refs["vix"])
    ins = indicator_study(sess, rows, cost_atr)
    pat = pattern_study(sess, rows, cost_atr_of, set(evmap))
    cat = catalyst_study(rows, evmap, refs["daily"]["NIFTY50"], dep.get("beta_nifty")) if catalysts.load(sym) else {"missing": "run `py -m intraday.catalysts sync`"}
    drv = driver(dep, ins, pat, cat)
    best = max((x for x in pat["rows"] if x["verdict"] == "edge after costs"),
               key=lambda x: x["net_to_close_atr"] or 0, default=None)
    top = max(pat["rows"], key=lambda x: x["net_to_close_atr"] if x["n"] >= 30 else -9, default=None)
    pend = "pending Phase 3 backtest"
    summary = {
        "best_performing_setup": (f"{best['label']} {best['side']} (event study, n={best['n']})" if best else
                                  "none significant after costs in the research period; " + pend),
        "best_pattern_by_mean": (f"{top['label']} {top['side']}: {top['net_to_close_atr']:+.3f} ATR net, n={top['n']}"
                                 if top and top["n"] >= 30 else None),
        "preferred_market_regime": (f"{dep['best_regime_for_movement']} (largest median open-to-close move)"
                                    if dep.get("best_regime_for_movement") else None),
        "typical_intraday_volatility": f"median day range {beh['range_pct']['median']}%, daily ATR {beh['atr_pct_median']}%",
        "most_effective_timeframe": pend,
        "best_indicator_combination": pend,
        "useful_single_indicators": ins["useful"],
        "significant_but_small_indicators": [k for k in ins["significant"] if k not in ins["useful"]],
        "news_sensitivity": (f"results days move {cat['results_move_ratio']}x quiet days (n={cat['results_days']})"
                             if cat.get("results_move_ratio") else "not measured"),
        "average_favourable_move_atr": best["mfe_median_atr"] if best else ins["baseline_any_time"]["mfe_to_close_median_atr"],
        "average_adverse_move_atr": best["mae_median_atr"] if best else ins["baseline_any_time"]["mae_to_close_median_atr"],
        "favourable_adverse_basis": "best pattern" if best else "any-time entry baseline (no pattern edge)",
        "historical_win_rate": pend,
        "expected_trade_quality": pend,
        "driver": drv["class"],
    }
    return {
        "symbol": sym, "ok": True, "name": meta["name"], "industry": meta["industry"], "sector_index": sector_sym,
        "generated": store.ist_now().isoformat(timespec="seconds"),
        "period": {"from": sessions_sorted[0].isoformat(), "to": sessions_sorted[-1].isoformat(),
                   "holdout_from": config.HOLDOUT_START.isoformat(), "sessions": len(sessions_sorted)},
        "price_at_period_end": round(price, 2), "cost_pct_round_trip": round(cost_pct, 3), "cost_atr": rnd(cost_atr, 4),
        "summary": summary, "behaviour": beh, "dependency": dep, "indicators": ins, "patterns": pat,
        "catalysts": cat, "driver": drv,
    }


def load_refs() -> dict:
    daily = {}
    nifty_sess = sessions_of("NIFTY50")
    daily["NIFTY50"] = daily_rows(nifty_sess)
    for k in set(universe.SECTOR_INDEX.values()) | {"NIFTY100"}:
        s = sessions_of(k)
        if s:
            daily[k] = daily_rows(s)
    vix_rows = daily_rows(sessions_of("INDIAVIX"))
    vix = {r["date"]: r["prev"]["c"] for r in vix_rows if r["prev"]}
    return {"daily": daily, "nifty_sess": nifty_sess, "vix": vix, "us": us_closes()}


_REFS = None


def _one(sym: str) -> tuple[str, dict]:
    global _REFS
    if _REFS is None:
        _REFS = load_refs()
    try:
        return sym, build(sym, _REFS)
    except Exception as e:  # noqa: BLE001
        return sym, {"symbol": sym, "ok": False, "reason": "%s: %s" % (type(e).__name__, e)}


def save(p: dict) -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    f = OUT / ("%s.json" % p["symbol"])
    f.write_text(json.dumps(p, indent=1, default=str), encoding="utf-8")
    return f


def summary_table(profiles: list[dict]) -> dict:
    rows = []
    for p in profiles:
        if not p.get("ok"):
            rows.append({"symbol": p["symbol"], "ok": False, "reason": p.get("reason")})
            continue
        rows.append({"symbol": p["symbol"], "ok": True, "industry": p["industry"], "driver": p["driver"]["class"],
                     "drivers": p["driver"]["drivers"], "range_pct": p["behaviour"]["range_pct"]["median"],
                     "character": p["behaviour"]["character"], "r2_nifty": p["dependency"].get("r2_nifty"),
                     "sector_beyond": p["dependency"].get("sector_beyond_nifty_corr"),
                     "results_move_ratio": p["catalysts"].get("results_move_ratio"),
                     "useful_indicators": p["indicators"]["useful"],
                     "significant_indicators": p["indicators"]["significant"], "cost_atr": p["cost_atr"],
                     "pattern_edges": p["patterns"]["edges"],
                     "best_setup": p["summary"]["best_performing_setup"]})
    return {"generated": store.ist_now().isoformat(timespec="seconds"), "holdout_from": config.HOLDOUT_START.isoformat(),
            "count": len(rows), "rows": rows}


def publish(push: bool = False) -> str:
    """Commit the profiles to the data-only `research-data` branch (a separate worktree); push only when asked."""
    import shutil
    import subprocess

    repo = Path(subprocess.check_output(["git", "rev-parse", "--show-toplevel"], cwd=store.HERE, text=True).strip())
    wt = store.HERE.parent / "workspace" / "research-data-wt"

    def git(*a, cwd=None, check=True):
        return subprocess.run(["git", *a], cwd=cwd or repo, text=True, capture_output=True, check=check).stdout.strip()
    if not (wt / ".git").exists():
        heads = git("ls-remote", "--heads", "origin", "research-data", check=False)
        if heads:
            git("fetch", "origin", "research-data:research-data")
            git("worktree", "add", str(wt), "research-data")
        else:
            git("worktree", "add", "--detach", str(wt))
            git("checkout", "--orphan", "research-data", cwd=wt)
            git("rm", "-rf", "--quiet", ".", cwd=wt)
    builder = OUT.parent.parent / "builder"
    for src, sub in ((OUT, "profiles"), (OUT.parent / "wf", "strategies"), (OUT.parent / "learning", "learning"),
                     (builder / "regime", "builder/regime"), (builder / "scan", "builder/scan"),
                     (builder / "backtest", "builder/backtest"), (builder / "walkforward", "builder/walkforward"),
                     (builder / "signals", "builder/signals"), (builder / "paper", "builder/paper"),
                     (builder / "review", "builder/review"),
                     (builder / "intraday_retest", "builder/intraday_retest"),
                     (builder / "report", "builder/report")):
        dest = wt / sub
        dest.mkdir(parents=True, exist_ok=True)
        for f in src.glob("*.json"):          # per-stock and summary files; the large *.configs.json.gz stay local
            shutil.copyfile(f, dest / f.name)
    (wt / "README.md").write_text("Research outputs for the equity intraday tab (data only): `profiles/` from "
                                  "`py -m intraday.profile`, `strategies/` (walk-forward validation) from "
                                  "`py -m intraday.discovery`, `learning/` (strategy versions) from "
                                  "`py -m intraday.learning sync`, `builder/regime/` (market regime) from "
                                  "`py -m builder.regime build`, `builder/scan/` (swing scanner, one file per "
                                  "session) from `py -m builder.swing_scan`, `builder/backtest/` (swing backtest "
                                  "summaries; trade lists stay local) from `py -m builder.swing_backtest run` and "
                                  "`py -m builder.scan_eval`, `builder/walkforward/` (out-of-sample validation and "
                                  "stock profiles) from `py -m builder.swing_walkforward`, `builder/signals/` (swing "
                                  "levels and signal cards, one file per session) from `py -m builder.signals`, "
                                  "`builder/paper/` (swing paper journal) from `py -m builder.paper`, "
                                  "`builder/review/` (failure review of backtest trades) from `py -m builder.review`, "
                                  "`builder/intraday_retest/` (pre-registered intraday re-test) from "
                                  "`py -m builder.intraday_retest`, `builder/report/` (daily learning report, "
                                  "compact intraday scan and recent daily candles) from `py -m builder.report`. "
                                  "Not investment advice.\n",
                                  encoding="utf-8")
    git("add", "-A", cwd=wt)
    if git("status", "--porcelain", cwd=wt):
        git("commit", "-q", "-m", "Research data " + store.ist_now().isoformat(timespec="minutes"), cwd=wt)
    if push:
        git("push", "-u", "origin", "research-data", cwd=wt)
    return git("log", "-1", "--format=%h %s", cwd=wt)


def main(argv: list[str]) -> int:
    if argv[:1] == ["publish"]:
        print(publish(push="--push" in argv))
        return 0
    syms = argv or [s["symbol"] for s in universe.stocks()]
    results = []
    with ProcessPoolExecutor(6) as ex:
        for k, (sym, p) in enumerate(ex.map(_one, syms), 1):
            save(p)
            results.append(p)
            print("%3d/%d %-12s %s" % (k, len(syms), sym, p["driver"]["class"] if p.get("ok") else "SKIP " + p.get("reason", "")),
                  flush=True)
    if not argv:
        (OUT / "_summary.json").write_text(json.dumps(summary_table(results), indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
