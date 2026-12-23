"""Phase 1 daily suitability scan: which NIFTY 100 stocks are worth intraday attention today.

Uses only completed sessions before `asof` (no look-ahead), so a scan for any past date can be reproduced
from the bar store. Each stock gets measured facts, exclusion reasons, a 0-100 score (percentile ranks
within the eligible stocks) and a direction bias. A high score means 'suitable to study for a trade
today', not a buy or sell call: calls come only from validated strategies (later phases).

    py -m intraday.suitability [YYYY-MM-DD]"""

from __future__ import annotations

import datetime as _dt
import json
import math
import statistics as st
import sys
from pathlib import Path

from . import costs, indicators as ind, store, universe
from .bars import Bar, by_day

LOOKBACK_DAYS = 160          # calendar days of bars loaded (about 105 sessions, enough for EMA50 + ADX)
WINDOW = 20                  # sessions behind most measures
MIN_SESSIONS = 60
OUT_DIR = store.HERE.parent / "workspace" / "intraday"

# exclusion thresholds
MIN_PRICE = 50.0
MIN_BAR_VALUE = 2.5e6        # median rupees traded per 5-minute bar
MIN_RANGE_COST = 8.0         # median day range must be at least 8x the round-trip cost
ATR_PCT_BAND = (0.8, 7.0)
SHOCK_MOVE_PCT = 10.0        # last session moved (close to close) or gapped this much: event-driven

WEIGHTS = {"range_cost": 25, "efficiency": 20, "liquidity": 15, "rel_strength": 15, "rel_volume": 10,
           "readiness": 10, "smoothness": 5}


def daily(sessions: dict[_dt.date, list[Bar]]) -> list[dict]:
    """Session bars -> one row per day: o, h, l, c, traded value, median 5-minute value, path length."""
    out = []
    for d in sorted(sessions):
        rows = sessions[d]
        vals = [(b.h + b.l + b.c) / 3 * b.v for b in rows]
        path = sum(abs(b.c - a.c) for a, b in zip(rows, rows[1:])) + abs(rows[0].c - rows[0].o)
        out.append({"date": d, "o": rows[0].o, "h": max(b.h for b in rows), "l": min(b.l for b in rows),
                    "c": rows[-1].c, "value": sum(vals), "bar_value": st.median(vals), "path": path})
    return out


def _sessions(sym: str, asof: _dt.date, special: set[_dt.date], root: Path) -> dict[_dt.date, list[Bar]]:
    bars = store.load(sym, asof - _dt.timedelta(days=LOOKBACK_DAYS), asof - _dt.timedelta(days=1), root)
    return {d: v for d, v in by_day(bars).items() if d not in special and len(v) >= 40}


def measure(days: list[dict], ref: dict[_dt.date, float]) -> dict:
    """Facts for one stock from its daily rows (oldest first) and the reference index closes by date."""
    w = days[-WINDOW:]
    last, prev = days[-1], days[-2]
    price = last["c"]
    dbars = [Bar(_dt.datetime.combine(x["date"], _dt.time(9, 15)), x["o"], x["h"], x["l"], x["c"]) for x in days]
    atr = ind.atr(dbars, 14)[-1]
    closes = [x["c"] for x in days]
    e20, e50 = ind.ema(closes, 20)[-1], ind.ema(closes, 50)[-1]
    adx = ind.adx(dbars, 14)[0][-1]
    bar_value = st.median(x["bar_value"] for x in w)
    range_pct = st.median((x["h"] - x["l"]) / x["o"] * 100 for x in w)
    cost = costs.cost_pct(price, bar_value)
    eff = st.median(abs(x["c"] - x["o"]) / (x["h"] - x["l"]) for x in w if x["h"] > x["l"])
    chop = st.median(x["path"] / (x["h"] - x["l"]) for x in w if x["h"] > x["l"])
    gaps = [abs(b["o"] / a["c"] - 1) * 100 for a, b in zip(w, w[1:])]
    rvol = last["value"] / st.median(x["value"] for x in days[-WINDOW - 1:-1])

    def rs(n):
        a, b = days[-n - 1], days[-1]
        if a["date"] not in ref or b["date"] not in ref:
            return None
        return ((b["c"] / a["c"]) - (ref[b["date"]] / ref[a["date"]])) * 100

    hi20, lo20 = max(x["h"] for x in w), min(x["l"] for x in w)
    ranges = [x["h"] - x["l"] for x in days[-7:]]
    ready = []
    if last["h"] <= prev["h"] and last["l"] >= prev["l"]:
        ready.append("inside day")
    if ranges[-1] == min(ranges):
        ready.append("NR7")
    if atr and hi20 - price <= 0.25 * atr:
        ready.append("near 20-day high")
    if atr and price - lo20 <= 0.25 * atr:
        ready.append("near 20-day low")
    trend = ("up" if e20 > e50 and price > e20 else "down" if e20 < e50 and price < e20 else "sideways")
    return {
        "price": round(price, 2), "sessions": len(days), "last_session": last["date"].isoformat(),
        "atr_pct": round(atr / price * 100, 2) if atr else None, "range_pct": round(range_pct, 2),
        "cost_pct": round(cost, 3), "range_cost": round(range_pct / cost, 1) if cost else None,
        "bar_value_lakh": round(bar_value / 1e5, 1), "adv_cr": round(st.median(x["value"] for x in w) / 1e7, 1),
        "slippage_bps": costs.slippage_bps(bar_value), "efficiency": round(eff, 3), "chop": round(chop, 2),
        "gap_pct": round(st.median(gaps), 2) if gaps else None, "rel_volume": round(rvol, 2),
        "rs5": None if rs(5) is None else round(rs(5), 2), "rs20": None if rs(20) is None else round(rs(20), 2),
        "trend": trend, "adx": round(adx, 1) if adx is not None else None, "readiness": ready,
        "last_move_pct": round((last["c"] / prev["c"] - 1) * 100, 2),
        "last_gap_pct": round((last["o"] / prev["c"] - 1) * 100, 2),
    }


def exclusions(m: dict, asof: _dt.date, expected_last: _dt.date | None) -> list[str]:
    why = []
    if m["sessions"] < MIN_SESSIONS:
        why.append("only %d sessions of history (need %d)" % (m["sessions"], MIN_SESSIONS))
    if expected_last and m["last_session"] != expected_last.isoformat():
        why.append("no bars for the last session %s (suspended or data gap)" % expected_last)
    if m["price"] < MIN_PRICE:
        why.append("price under Rs %d" % MIN_PRICE)
    if m["bar_value_lakh"] * 1e5 < MIN_BAR_VALUE:
        why.append("thin: median Rs %.1f lakh a 5-minute bar (need %.0f)" % (m["bar_value_lakh"], MIN_BAR_VALUE / 1e5))
    if m["range_cost"] is not None and m["range_cost"] < MIN_RANGE_COST:
        why.append("day range only %.1fx the trading cost (need %.0fx)" % (m["range_cost"], MIN_RANGE_COST))
    if m["atr_pct"] is not None and not ATR_PCT_BAND[0] <= m["atr_pct"] <= ATR_PCT_BAND[1]:
        why.append("daily ATR %.2f%% outside %.1f-%.1f%%" % (m["atr_pct"], *ATR_PCT_BAND))
    if abs(m["last_move_pct"]) >= SHOCK_MOVE_PCT or abs(m["last_gap_pct"]) >= SHOCK_MOVE_PCT:
        why.append("event shock last session (move %+.1f%%, gap %+.1f%%)" % (m["last_move_pct"], m["last_gap_pct"]))
    return why


def _pct_rank(values: list[float]) -> list[float]:
    """Percentile rank 0..1 of each value (ties share the average rank)."""
    order = sorted(range(len(values)), key=lambda i: values[i])
    ranks = [0.0] * len(values)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and values[order[j + 1]] == values[order[i]]:
            j += 1
        r = (i + j) / 2 / max(len(values) - 1, 1)
        for k in range(i, j + 1):
            ranks[order[k]] = r
        i = j + 1
    return ranks


def score(rows: list[dict]) -> None:
    """Adds 'score' (0-100) and 'components' to each eligible row, in place."""
    if not rows:
        return
    m = [r["m"] for r in rows]
    comp = {
        "range_cost": _pct_rank([x["range_cost"] or 0 for x in m]),
        "efficiency": _pct_rank([x["efficiency"] for x in m]),
        "liquidity": _pct_rank([math.log(max(x["bar_value_lakh"], 0.01)) for x in m]),
        "rel_strength": _pct_rank([abs(x["rs20"] or 0) + 0.5 * abs(x["rs5"] or 0) for x in m]),
        "rel_volume": _pct_rank([x["rel_volume"] for x in m]),
        "readiness": [min(len(x["readiness"]), 2) / 2 for x in m],
        "smoothness": _pct_rank([-x["chop"] for x in m]),
    }
    total = sum(WEIGHTS.values())
    for i, r in enumerate(rows):
        r["components"] = {k: round(comp[k][i] * 100) for k in WEIGHTS}
        r["score"] = round(sum(WEIGHTS[k] * comp[k][i] for k in WEIGHTS) / total * 100, 1)


def bias(m: dict) -> str:
    rs20 = m["rs20"] or 0
    if m["trend"] == "up" and rs20 > 0:
        return "LONG"
    if m["trend"] == "down" and rs20 < 0:
        return "SHORT"
    return "BOTH"


def scan(asof: _dt.date | None = None, root: Path = store.ROOT, top: int = 15) -> dict:
    """Rank the universe for the session on `asof` using bars from before it."""
    asof = asof or store.ist_today()
    special = store.special_sessions(root)
    ref_sessions = _sessions("NIFTY50", asof, special, root)
    if not ref_sessions:
        raise store.StoreError("no NIFTY50 bars before %s: run `py -m intraday.store sync` first" % asof)
    ref = {d: v[-1].c for d, v in ref_sessions.items()}
    expected_last = max(ref_sessions)
    eligible, excluded = [], []
    for s in universe.stocks():
        sess = _sessions(s["symbol"], asof, special, root)
        base = {"symbol": s["symbol"], "name": s["name"], "industry": s["industry"], "sector_index": s["sector_index"]}
        if len(sess) < WINDOW + 2:
            excluded.append(dict(base, reasons=["only %d sessions of history" % len(sess)]))
            continue
        m = measure(daily(sess), ref)
        why = exclusions(m, asof, expected_last)
        row = dict(base, m=m)
        if why:
            excluded.append(dict(row, reasons=why))
        else:
            eligible.append(row)
    score(eligible)
    eligible.sort(key=lambda r: -r["score"])
    for i, r in enumerate(eligible, 1):
        r["rank"] = i
        r["bias"] = bias(r["m"])
    return {
        "asof": asof.isoformat(), "data_through": expected_last.isoformat(),
        "generated": _dt.datetime.now().isoformat(timespec="seconds"),
        "universe": len(eligible) + len(excluded), "eligible": len(eligible), "excluded_count": len(excluded),
        "weights": WEIGHTS, "top": [r["symbol"] for r in eligible[:top]],
        "rows": eligible, "excluded": sorted(excluded, key=lambda r: r["symbol"]),
        "note": ("Suitability, not a trade call. Score = weighted percentile ranks among eligible NIFTY 100 "
                 "stocks; news and results dates are not checked yet (Phase 2)."),
    }


def save(result: dict, out_dir: Path = OUT_DIR) -> Path:
    out_dir.mkdir(parents=True, exist_ok=True)
    p = out_dir / ("scan_%s.json" % result["asof"])
    p.write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    (out_dir / "scan_latest.json").write_text(json.dumps(result, indent=1, default=str), encoding="utf-8")
    return p


def main(argv: list[str]) -> int:
    asof = _dt.date.fromisoformat(argv[0]) if argv else store.ist_today()
    r = scan(asof)
    p = save(r)
    print("Suitability scan for %s (bars through %s): %d eligible, %d excluded -> %s"
          % (r["asof"], r["data_through"], r["eligible"], r["excluded_count"], p))
    for x in r["rows"][:20]:
        m = x["m"]
        print("%2d %-12s %5.1f %-5s ATR %4.2f%% range/cost %5.1f eff %.2f RS20 %+6.2f rvol %4.2f %s"
              % (x["rank"], x["symbol"], x["score"], x["bias"], m["atr_pct"], m["range_cost"], m["efficiency"],
                 m["rs20"] or 0, m["rel_volume"], ", ".join(m["readiness"])))
    for x in r["excluded"]:
        print("   excluded %-12s %s" % (x["symbol"], "; ".join(x["reasons"])))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
