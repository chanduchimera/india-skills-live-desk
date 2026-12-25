"""Swing scanner for the NIFTY 100 (long only, delivery): features, a suitability score and five watchlists,
from daily bars up to the close of the scan date. A shortlist to study, not a trade call; calls come only from
strategies that pass validation (later phases).

    py -m builder.swing_scan                 # latest stored session
    py -m builder.swing_scan 2026-01-20      # any past session (reproducible from stored data)

Cash-equity shorts cannot be carried overnight, so weak stocks go to an AVOID list, never to a short list."""

from __future__ import annotations

import datetime as _dt
import json
import statistics
import sys
from pathlib import Path

from intraday import catalysts, universe
from intraday import indicators as ind

from . import daily, regime

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "workspace" / "builder" / "scan"
VERSION = "swing-scan-v1 2026-12-25"

WEIGHTS = {"relative_strength": 0.25, "sector_momentum": 0.20, "trend_quality": 0.20, "price_structure": 0.15,
           "volume": 0.10, "reward_risk": 0.10}
MIN_SESSIONS = 250
MIN_PRICE = 50.0
MIN_VALUE = 2.5e8            # 20-day median traded value, rupees (Rs 25 crore)
EVENT_LOOKBACK = 5           # sessions: recent results / announcements
CA_LOOKBACK = 10             # sessions: recent corporate-action discontinuity -> avoid
PIVOT = 5                    # bars each side for a swing high / low (confirmed PIVOT bars later)
EVENT_TAGS = {"order", "deal", "regulatory", "capital", "risk", "buyback", "dividend/bonus/split"}  # credit-rating
# and director notices are mostly routine filings, so they do not make a stock event-driven

RULES = {
    "eligible": "250+ sessions, bar on the scan date, price >= Rs 50, 20-day median traded value >= Rs 25 crore, "
                "not inside a period marked unreliable in the data check",
    "score": "0-100: weighted percentile ranks among eligible stocks: relative strength 25 % (20/60/120-day return "
             "minus NIFTY), sector momentum 20 % (sector index 20/60-day return minus NIFTY), trend quality 20 % "
             "(close above EMA 50 and 200, EMA 20 above 50, EMA 50 rising, 60-day efficiency), price structure 15 % "
             "(tight 20-day range, close near the 50-day high), volume 10 % (up-day vs down-day volume, 20 vs "
             "60-day average), reward / risk 10 % (room to the nearest resistance vs distance to support)",
    "strong_bullish": "score >= 70, all 4 trend checks, 60- and 120-day relative strength positive",
    "breakout": "close above EMA 50, within 1 ATR below (or up to 0.5 ATR above) the prior 20- or 50-day high, "
                "Bollinger width in the lowest 30 % of the past year",
    "pullback": "close above EMA 200, EMA 20 above 50, fell at least 2 ATR from the 20-day high and closes within "
                "1 ATR of EMA 20 or EMA 50, RSI(14) 35-55",
    "event_driven": "in the last 5 sessions: results filed, a tagged NSE announcement (order, deal, regulatory, "
                    "capital, buyback, dividend / bonus / split, risk), or a 3 %+ gap or "
                    "2 ATR+ day on 2x the 50-day volume",
    "avoid": "close below EMA 200 with EMA 20 below 50 and 60-day relative strength in the bottom quarter, or a "
             "corporate-action price discontinuity in the last 10 sessions",
}


def _pct_ranks(vals: dict[str, float | None]) -> dict[str, float | None]:
    """Percentile rank 0-100 (ties share the average rank); None stays None."""
    have = sorted((v, k) for k, v in vals.items() if v is not None)
    out: dict[str, float | None] = {k: None for k in vals}
    n = len(have)
    i = 0
    while i < n:
        j = i
        while j + 1 < n and have[j + 1][0] == have[i][0]:
            j += 1
        r = 100.0 * ((i + j) / 2) / (n - 1) if n > 1 else 50.0
        for k in range(i, j + 1):
            out[have[k][1]] = r
        i = j + 1
    return out


def pivots(bars: list[daily.DayBar], i: int, k: int = PIVOT, lookback: int = 250) -> tuple[list, list]:
    """Swing highs / lows confirmed by day i (a pivot at j needs bars j+1..j+k, so j <= i - k)."""
    hi, lo = [], []
    for j in range(max(k, i - lookback), i - k + 1):
        win = bars[j - k: j + k + 1]
        if bars[j].h >= max(b.h for b in win):
            hi.append(bars[j].h)
        if bars[j].l <= min(b.l for b in win):
            lo.append(bars[j].l)
    return hi, lo


def ret(closes: list[float], i: int, n: int) -> float | None:
    return (closes[i] / closes[i - n] - 1) * 100 if i >= n and closes[i - n] else None


def features(bars: list[daily.DayBar], i: int, nifty: dict, sector: dict | None) -> dict:
    """Features at bar i from bars[:i+1] only. nifty / sector: date -> close."""
    closes = [b.c for b in bars[: i + 1]]
    c = closes[-1]
    d = bars[i].d
    e20, e50, e200 = (ind.ema(closes, n)[-1] for n in (20, 50, 200))
    e50_prev = ind.ema(closes[:-10], 50)[-1] if len(closes) > 60 else None
    atr = ind.atr(bars[: i + 1], 14)[-1]
    rsi = ind.rsi(closes, 14)[-1]
    _, _, _, bbw = ind.bollinger(closes, 20)
    bw = [x for x in bbw[-250:] if x is not None]
    bw_rank = regime.pct_rank(bw, bw[-1]) if len(bw) >= 120 else None
    er60 = regime.efficiency(closes[-61:], 60)[-1] if len(closes) > 60 else None

    def rel(series: dict | None, n: int):
        if not series or i < n:
            return None
        a, b = series.get(bars[i - n].d), series.get(d)
        s = ret(closes, i, n)
        return s - (b / a - 1) * 100 if a and b and s is not None else None

    def bench(series: dict | None, n: int):
        if not series or not nifty or i < n:
            return None
        a, b = series.get(bars[i - n].d), series.get(d)
        na, nb = nifty.get(bars[i - n].d), nifty.get(d)
        return ((b / a) - (nb / na)) * 100 if a and b and na and nb else None

    prior = bars[max(0, i - 50): i]
    hi20 = max(b.h for b in bars[max(0, i - 20): i]) if i >= 20 else None
    hi50 = max(b.h for b in prior) if i >= 50 else None
    hi250 = max(b.h for b in bars[max(0, i - 250): i + 1])
    rng20 = (max(b.h for b in bars[i - 19: i + 1]) - min(b.l for b in bars[i - 19: i + 1])) if i >= 19 else None
    up_v = sum(b.v for a, b in zip(bars[i - 20: i], bars[i - 19: i + 1]) if b.c > a.c)
    dn_v = sum(b.v for a, b in zip(bars[i - 20: i], bars[i - 19: i + 1]) if b.c < a.c)
    v20 = statistics.mean(b.v for b in bars[i - 19: i + 1])
    v60 = statistics.mean(b.v for b in bars[i - 59: i + 1]) if i >= 59 else None
    v50 = statistics.mean(b.v for b in bars[i - 50: i]) if i >= 50 else None
    value20 = statistics.median(b.c * b.v for b in bars[i - 19: i + 1])
    ph, pl = pivots(bars, i)
    res = min((h for h in ph if h > c), default=None)
    sup = max((l for l in pl[-30:] if l < c), default=min(b.l for b in bars[max(0, i - 120): i + 1]))
    room = (res - c) if res else (3 * atr if atr else None)          # at highs: no overhead pivot
    risk = max(c - sup, 0.5 * atr) if atr else None
    gap = (bars[i].o / bars[i - 1].c - 1) * 100 if i else None
    big = [j for j in range(max(1, i - 2), i + 1)
           if v50 and bars[j].v >= 2 * v50 and atr and
           (abs(bars[j].o / bars[j - 1].c - 1) >= 0.03 or abs(bars[j].c - bars[j - 1].c) >= 2 * atr)]
    trend_pts = (c > e50) + (c > e200) + (e20 > e50) + (bool(e50_prev) and e50 > e50_prev)
    return {
        "d": d.isoformat(), "close": c, "ema20": _r(e20), "ema50": _r(e50), "ema200": _r(e200),
        "atr_pct": _r(atr / c * 100 if atr else None), "rsi14": _r(rsi, 1),
        "rs20": _r(rel(nifty, 20)), "rs60": _r(rel(nifty, 60)), "rs120": _r(rel(nifty, 120)),
        "ret20": _r(ret(closes, i, 20)), "ret60": _r(ret(closes, i, 60)), "ret120": _r(ret(closes, i, 120)),
        "sector_rs20": _r(bench(sector, 20)), "sector_rs60": _r(bench(sector, 60)),
        "trend_points": int(trend_pts), "er60": _r(er60, 3), "bb_width_rank": _r(bw_rank, 1),
        "range20_atr": _r(rng20 / atr if rng20 and atr else None),
        "dist_hi20_atr": _r((c - hi20) / atr if hi20 and atr else None),
        "dist_hi50_atr": _r((c - hi50) / atr if hi50 and atr else None),
        "dist_hi250_pct": _r((c / hi250 - 1) * 100),
        "updown_volume": _r(up_v / dn_v if dn_v else None), "vol20_60": _r(v20 / v60 if v60 else None),
        "value20_cr": _r(value20 / 1e7, 1),
        "support": _r(sup), "resistance": _r(res), "reward_risk": _r(min(room / risk, 5.0) if room and risk else None),
        "dist_support_atr": _r((c - sup) / atr if atr else None),
        "dist_resistance_atr": _r((res - c) / atr if res and atr else None),
        "gap_pct": _r(gap), "price_volume_event": [bars[j].d.isoformat() for j in big],
        "_atr": atr, "_hi20": hi20, "_hi50": hi50,
    }


def _r(x, n: int = 2):
    return round(x, n) if x is not None else None


def catalyst_info(sym: str, sessions: list[_dt.date], i: int) -> dict:
    """Results / tagged announcements mapped to the last EVENT_LOOKBACK sessions up to i (NSE calendar from
    intraday.catalysts; a filing after 15:30 counts for the next session)."""
    doc = catalysts.load(sym)
    if not doc:
        return {"available": False}
    known = sessions[: i + 1]
    lo, hi = known[max(0, i - EVENT_LOOKBACK + 1)], known[i]

    def session_of(ts: str) -> _dt.date | None:      # None: moves a session after the scan date
        return catalysts.reaction_session(_dt.datetime.fromisoformat(ts), known)

    res = [x for x in (session_of(t) for t in doc.get("results", [])) if x]
    past = [x for x in res if x <= hi]
    recent_res = [x.isoformat() for x in past if x >= lo]
    ann = []
    for e in doc.get("events", []):
        s = session_of(e["t"])
        tags = [t for t in e.get("tags", []) if t in EVENT_TAGS]
        if s and lo <= s and tags:
            ann.append({"d": s.isoformat(), "tags": tags, "text": (e.get("text") or e.get("desc") or "")[:120]})
    return {"available": True, "fetched": doc.get("fetched"), "recent_results": recent_res,
            "days_since_results": (hi - max(past)).days if past else None, "announcements": ann[-5:]}


def scan(asof: _dt.date | None = None, root: Path = daily.ROOT, with_catalysts: bool = True) -> dict:
    nifty_bars = daily.load("NIFTY50", root)
    if not nifty_bars:
        raise RuntimeError("no daily data: run py -m builder.daily sync")
    asof = asof or nifty_bars[-1].d
    nifty = {b.d: b.c for b in nifty_bars}
    sectors: dict[str, dict] = {}
    ev, bad = daily.events(root), daily.unreliable(root)
    rows, excluded = [], []
    for s in universe.stocks():
        sym = s["symbol"]
        bars = daily.load(sym, root, end=asof)
        reason = None
        if len(bars) < MIN_SESSIONS:
            reason = "under %d sessions of history (%d)" % (MIN_SESSIONS, len(bars))
        elif bars[-1].d != asof:
            reason = "no bar on %s (last %s)" % (asof, bars[-1].d)
        elif any(a <= asof <= b for a, b in bad.get(sym, [])):
            reason = "inside a period marked unreliable in the data check"
        if reason:
            excluded.append({"symbol": sym, "reason": reason})
            continue
        sec = s["sector_index"]
        if sec not in sectors:
            sectors[sec] = {b.d: b.c for b in daily.load(sec, root, end=asof)}
        i = len(bars) - 1
        f = features(bars, i, nifty, sectors[sec] or None)
        if f["close"] < MIN_PRICE:
            excluded.append({"symbol": sym, "reason": "price under Rs %d" % MIN_PRICE})
            continue
        if f["value20_cr"] * 1e7 < MIN_VALUE:
            excluded.append({"symbol": sym, "reason": "20-day median traded value Rs %.0f crore (< 25)" % f["value20_cr"]})
            continue
        sess = [b.d for b in bars]
        ca = sorted(x.isoformat() for x in ev.get(sym, set()) if sess[max(0, i - CA_LOOKBACK + 1)] <= x <= asof)
        f.update(symbol=sym, name=s["name"], industry=s["industry"], sector_index=sec, corporate_action=ca,
                 catalysts=catalyst_info(sym, sess, i) if with_catalysts else {"available": False})
        rows.append(f)
    score(rows)
    for f in rows:
        f["lists"] = watchlists(f)
        for k in ("_atr", "_hi20", "_hi50"):
            f.pop(k, None)
    rows.sort(key=lambda r: -r["score"])
    lists = {k: [r["symbol"] for r in rows if k in r["lists"]] for k in
             ("strong_bullish", "breakout", "pullback", "event_driven", "avoid")}
    reg = None
    try:
        reg = regime.load().at(asof)
    except (OSError, ValueError):
        pass
    return {"version": VERSION, "asof": asof.isoformat(), "generated": _dt.datetime.now().isoformat(timespec="seconds"),
            "regime": {k: reg.get(k) for k in ("d", "trend", "volatility", "gap_driven", "choppy")} if reg else None,
            "weights": WEIGHTS, "rules": RULES, "eligible": len(rows), "excluded": excluded, "lists": lists,
            "rows": rows,
            "notes": ["Long only (delivery). Weak stocks are listed to avoid, not to short.",
                      "Today's NIFTY 100 members only (survivorship bias in any historical use).",
                      "Next results dates are not in the data; days since the last results are shown instead.",
                      "Phase 4 (py -m builder.scan_eval, 2011 to June 2020): neither the score nor the lists picked "
                      "stocks that beat the average over the next 20 sessions; a filter, not an edge."]}


def score(rows: list[dict]) -> None:
    """Adds 'parts' (0-100 each) and 'score' in place, from percentile ranks within rows."""
    pr = lambda key: _pct_ranks({r["symbol"]: r.get(key) for r in rows})
    mean = lambda xs: (sum(x for x in xs if x is not None) / len([x for x in xs if x is not None])
                       if any(x is not None for x in xs) else None)
    rs = {k: pr(k) for k in ("rs20", "rs60", "rs120")}
    sec = {k: pr(k) for k in ("sector_rs20", "sector_rs60")}
    er = pr("er60")
    tight = _pct_ranks({r["symbol"]: (-r["bb_width_rank"] if r.get("bb_width_rank") is not None else None)
                        for r in rows})
    near = pr("dist_hi50_atr")
    udv, v2060, rr = pr("updown_volume"), pr("vol20_60"), pr("reward_risk")
    for r in rows:
        s = r["symbol"]
        parts = {
            "relative_strength": mean([rs[k][s] for k in rs]),
            "sector_momentum": mean([sec[k][s] for k in sec]),
            "trend_quality": mean([r["trend_points"] * 25.0, er[s]]),
            "price_structure": mean([tight[s], near[s]]),
            "volume": mean([udv[s], v2060[s]]),
            "reward_risk": rr[s],
        }
        num = sum(WEIGHTS[k] * v for k, v in parts.items() if v is not None)
        den = sum(WEIGHTS[k] for k, v in parts.items() if v is not None)
        r["parts"] = {k: _r(v, 1) for k, v in parts.items()}
        r["score"] = round(num / den, 1) if den else 0.0
    q = sorted(r["rs60"] for r in rows if r.get("rs60") is not None)
    cut = q[len(q) // 4] if q else None
    for r in rows:
        r["_rs60_bottom"] = cut is not None and r.get("rs60") is not None and r["rs60"] <= cut


def watchlists(f: dict) -> list[str]:
    out = []
    c, atr = f["close"], f["_atr"]
    if f["score"] >= 70 and f["trend_points"] == 4 and (f["rs60"] or 0) > 0 and (f["rs120"] or 0) > 0:
        out.append("strong_bullish")
    if atr and c > f["ema50"] and f["bb_width_rank"] is not None and f["bb_width_rank"] <= 30:
        near = [h for h in (f["_hi20"], f["_hi50"]) if h and -1.0 <= (c - h) / atr <= 0.5]
        if near:
            out.append("breakout")
    if atr and f["_hi20"] and c > f["ema200"] and f["ema20"] > f["ema50"] and (f["_hi20"] - c) >= 2 * atr \
            and min(abs(c - f["ema20"]), abs(c - f["ema50"])) <= atr and f["rsi14"] is not None \
            and 35 <= f["rsi14"] <= 55:
        out.append("pullback")
    cat = f.get("catalysts") or {}
    if cat.get("recent_results") or cat.get("announcements") or f["price_volume_event"]:
        out.append("event_driven")
    if (c < f["ema200"] and f["ema20"] < f["ema50"] and f.pop("_rs60_bottom", False)) or f["corporate_action"]:
        out.append("avoid")
    f.pop("_rs60_bottom", None)
    return out


def save(res: dict, out: Path = OUT) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    (out / ("scan_%s.json" % res["asof"])).write_text(json.dumps(res), encoding="utf-8")
    p = out / "scan_latest.json"
    p.write_text(json.dumps(res), encoding="utf-8")
    return p


def main(argv: list[str]) -> int:
    asof = _dt.date.fromisoformat(argv[0]) if argv else None
    res = scan(asof)
    save(res)
    print("%s: %d eligible, %d excluded; regime %s" % (res["asof"], res["eligible"], len(res["excluded"]),
                                                    (res["regime"] or {}).get("trend")))
    for k, v in res["lists"].items():
        print("  %-15s %2d  %s" % (k, len(v), " ".join(v[:12])))
    print("  top scores:", ", ".join("%s %.0f" % (r["symbol"], r["score"]) for r in res["rows"][:10]))
    for e in res["excluded"]:
        print("  excluded %-12s %s" % (e["symbol"], e["reason"]))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
