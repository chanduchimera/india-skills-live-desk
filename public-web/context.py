"""Market context for index calls: higher-timeframe trend, global markets, India VIX, option-chain OI.

Every piece answers one question for a call: is the bigger picture with this trade or against it?
"""

from __future__ import annotations

import json
import time as _time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta
from typing import Any

from index_signals import IST, INDICES, Bar, ema, fetch_bars, r2

GLOBAL = [
    ("ES=F", "S&P 500 futures", "us"),
    ("NQ=F", "Nasdaq futures", "us"),
    ("^N225", "Nikkei 225", "asia"),
    ("^HSI", "Hang Seng", "asia"),
    ("CL=F", "Crude oil", "crude"),
    ("USDINR=X", "USD / INR", "fx"),
    ("DX-Y.NYB", "Dollar index", "fx"),
]
_DAILY: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def _chart(symbol: str, rng: str, interval: str) -> dict[str, Any]:
    sym = urllib.parse.quote(symbol)
    last: Exception | None = None
    for host in ("query1", "query2"):
        url = f"https://{host}.finance.yahoo.com/v8/finance/chart/{sym}?range={rng}&interval={interval}"
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=20) as r:
                res = (json.load(r).get("chart") or {}).get("result") or []
            if res:
                return res[0]
        except Exception as e:  # noqa: BLE001
            last = e
    raise RuntimeError(f"Yahoo {symbol}: {last}")


def daily_bars(symbol: str) -> list[dict[str, Any]]:
    hit = _DAILY.get(symbol)
    if hit and _time.time() - hit[0] < 3600:
        return hit[1]
    res = _chart(symbol, "1y", "1d")
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    out = []
    for i, ts in enumerate(res.get("timestamp") or []):
        c = q.get("close", [None])[i]
        if c is None:
            continue
        out.append({"d": datetime.fromtimestamp(ts, IST).date(), "h": q["high"][i], "l": q["low"][i], "c": c})
    _DAILY[symbol] = (_time.time(), out)
    return out


# ---------------------------------------------------------------- trends

def daily_trend(name: str, day: date) -> dict[str, Any]:
    """Long-term trend from daily closes before `day` (no peeking at the session being traded)."""
    rows = [r for r in daily_bars(INDICES[name]["yahoo"]) if r["d"] < day]
    if len(rows) < 55:
        return {"trend": "unknown", "detail": "not enough daily history"}
    closes = [r["c"] for r in rows]
    e20, e50 = ema(closes, 20)[-1], ema(closes, 50)[-1]
    c = closes[-1]
    ret5 = (c / closes[-6] - 1) * 100
    hi20, lo20 = max(r["h"] for r in rows[-20:]), min(r["l"] for r in rows[-20:])
    score = (1 if c > e20 else -1) + (1 if e20 > e50 else -1) + (1 if ret5 > 0 else -1)
    trend = "up" if score >= 2 else ("down" if score <= -2 else "range")
    return {"trend": trend, "score": score, "close": r2(c), "ema20": r2(e20), "ema50": r2(e50),
            "ret5_pct": r2(ret5), "high20": r2(hi20), "low20": r2(lo20),
            "detail": f"close {c:.0f} vs EMA20 {e20:.0f} / EMA50 {e50:.0f}, 5-day {ret5:+.2f}%"}


def tf15_trend(bars: list[Bar], now: datetime) -> dict[str, Any]:
    """15-minute trend from 5-minute bars (last two sessions)."""
    done = [b for b in bars if b.end <= now]
    groups: dict[tuple[date, int], list[Bar]] = {}
    for b in done:
        k = (b.t.date(), (b.t.hour * 60 + b.t.minute - 555) // 15)
        groups.setdefault(k, []).append(b)
    closes = [g[-1].c for _, g in sorted(groups.items())][-40:]
    if len(closes) < 22:
        return {"trend": "unknown", "detail": "not enough 15-min bars"}
    e9, e21 = ema(closes, 9)[-1], ema(closes, 21)[-1]
    c = closes[-1]
    trend = "up" if c > e9 > e21 else ("down" if c < e9 < e21 else "mixed")
    return {"trend": trend, "ema9": r2(e9), "ema21": r2(e21), "close": r2(c),
            "detail": f"15-min close {c:.0f}, EMA9 {e9:.0f}, EMA21 {e21:.0f}"}


# ---------------------------------------------------------------- global + VIX

def global_snapshot() -> dict[str, Any]:
    rows = []
    for sym, label, kind in GLOBAL:
        try:
            res = _chart(sym, "5d", "1d")
            meta = res.get("meta") or {}
            closes = [c for c in (((res.get("indicators") or {}).get("quote") or [{}])[0].get("close") or [])
                      if c is not None]
            px = meta.get("regularMarketPrice") or (closes[-1] if closes else None)
            if px is None or len(closes) < 2:
                continue
            # the last daily close is today's running bar; the one before is the previous session
            prev = closes[-2]
            rows.append({"symbol": sym, "name": label, "kind": kind, "price": r2(px),
                         "change_pct": r2((px / prev - 1) * 100)})
        except Exception:  # noqa: BLE001
            continue
    by = {r["symbol"]: r for r in rows}
    score = 0.0
    for sym, w in (("ES=F", 1.0), ("NQ=F", 0.5), ("^N225", 0.5), ("^HSI", 0.5)):
        if sym in by:
            score += w * max(-1.0, min(1.0, by[sym]["change_pct"] / 0.6))
    for sym, w in (("CL=F", 0.5), ("USDINR=X", 0.5)):  # rising crude / weaker rupee hurt Indian equities
        if sym in by:
            score -= w * max(-1.0, min(1.0, by[sym]["change_pct"] / 1.0))
    bias = "positive" if score >= 0.75 else ("negative" if score <= -0.75 else "neutral")
    return {"rows": rows, "score": round(score, 2), "bias": bias}


def es_change_at(now: datetime) -> float | None:
    """S&P futures move since the previous Indian close (backtest-safe global signal)."""
    try:
        bars = fetch_bars_any("ES=F")
    except Exception:  # noqa: BLE001
        return None
    prev_close_time = (now - timedelta(days=1)).replace(hour=15, minute=30)
    while prev_close_time.weekday() >= 5:
        prev_close_time -= timedelta(days=1)
    before = [b for b in bars if b[0] <= prev_close_time]
    upto = [b for b in bars if b[0] <= now]
    if not before or not upto:
        return None
    return (upto[-1][1] / before[-1][1] - 1) * 100


_ANY: dict[str, tuple[float, list[tuple[datetime, float]]]] = {}


def fetch_bars_any(symbol: str) -> list[tuple[datetime, float]]:
    """24-hour 5-minute closes (no session filter) for global symbols."""
    hit = _ANY.get(symbol)
    if hit and _time.time() - hit[0] < 600:
        return hit[1]
    res = _chart(symbol, "60d", "5m")
    q = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    out = [(datetime.fromtimestamp(ts, IST), c) for ts, c in zip(res.get("timestamp") or [], q.get("close") or [])
           if c is not None]
    _ANY[symbol] = (_time.time(), out)
    return out


def vix_state(now: datetime) -> dict[str, Any]:
    try:
        bars = [b for b in fetch_bars("^INDIAVIX", "60d" if (datetime.now(IST) - now).days > 3 else "5d")
                if b.end <= now]
    except Exception:  # noqa: BLE001
        return {"level": None}
    if not bars:
        return {"level": None}
    today = [b for b in bars if b.t.date() == bars[-1].t.date()]
    prev = [b for b in bars if b.t.date() < today[0].t.date()]
    lvl = bars[-1].c
    chg = (lvl / prev[-1].c - 1) * 100 if prev else 0.0
    regime = "calm" if lvl < 12 else ("normal" if lvl < 16 else ("high" if lvl < 22 else "extreme"))
    return {"level": r2(lvl), "change_pct": r2(chg), "regime": regime}


# ---------------------------------------------------------------- option chain OI (live only)

_OI: dict[str, tuple[float, dict[str, Any]]] = {}
NSE_CHAIN = "https://www.nseindia.com/api/option-chain-indices?symbol={sym}"


def _nse_chain(name: str) -> dict[str, Any] | None:
    import http.cookiejar

    jar = http.cookiejar.CookieJar()
    op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    hdr = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
           "Accept-Language": "en-US,en;q=0.9", "Accept": "application/json,text/html"}
    try:
        op.open(urllib.request.Request("https://www.nseindia.com/option-chain", headers=hdr), timeout=15).read()
        with op.open(urllib.request.Request(NSE_CHAIN.format(sym=name), headers=hdr), timeout=20) as r:
            data = json.load(r)
    except Exception:  # noqa: BLE001
        return None
    rec = data.get("records") or {}
    expiry = (rec.get("expiryDates") or [None])[0]
    rows = []
    for d in rec.get("data") or []:
        if d.get("expiryDate") != expiry:
            continue
        ce, pe = d.get("CE") or {}, d.get("PE") or {}
        rows.append({"strike": d["strikePrice"], "ce_oi": ce.get("openInterest", 0), "pe_oi": pe.get("openInterest", 0),
                     "ce_chg": ce.get("changeinOpenInterest", 0), "pe_chg": pe.get("changeinOpenInterest", 0)})
    return {"expiry": expiry, "spot": rec.get("underlyingValue"), "rows": rows, "source": "NSE"}


def _upstox_chain(name: str, token: str) -> dict[str, Any] | None:
    import options

    key = {"NIFTY": "NSE_INDEX|Nifty 50", "BANKNIFTY": "NSE_INDEX|Nifty Bank", "SENSEX": "BSE_INDEX|SENSEX"}[name]
    try:
        exps = sorted({c["expiry"] for c in options._contracts(INDICES[name]["exchange"])
                       if c["index"] == name and options._close(c["expiry"]) > datetime.now(IST)})
        exp = exps[0].strftime("%Y-%m-%d")
        url = ("https://api.upstox.com/v2/option/chain?instrument_key=" + urllib.parse.quote(key)
               + "&expiry_date=" + exp)
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as r:
            data = json.load(r).get("data") or []
    except Exception:  # noqa: BLE001
        return None
    rows = []
    spot = None
    for d in data:
        ce = ((d.get("call_options") or {}).get("market_data") or {})
        pe = ((d.get("put_options") or {}).get("market_data") or {})
        spot = d.get("underlying_spot_price") or spot
        rows.append({"strike": d["strike_price"], "ce_oi": ce.get("oi", 0) or 0, "pe_oi": pe.get("oi", 0) or 0,
                     "ce_chg": (ce.get("oi", 0) or 0) - (ce.get("prev_oi", 0) or 0),
                     "pe_chg": (pe.get("oi", 0) or 0) - (pe.get("prev_oi", 0) or 0)})
    return {"expiry": exp, "spot": spot, "rows": rows, "source": "Upstox"}


def _groww_chain(name: str) -> dict[str, Any] | None:
    import groww

    ch = groww.chain(name)
    if not ch or not ch["rows"]:
        return None
    rows = []
    for r in ch["rows"]:
        ce, pe = r["ce"] or {}, r["pe"] or {}
        rows.append({"strike": r["strike"], "ce_oi": ce.get("oi", 0), "pe_oi": pe.get("oi", 0),
                     "ce_chg": ce.get("oi", 0) - ce.get("prev_oi", 0), "pe_chg": pe.get("oi", 0) - pe.get("prev_oi", 0)})
    return {"expiry": ch["expiry"], "spot": ch["spot"], "rows": rows, "source": "Groww"}


def option_oi(name: str, upstox_token: str | None = None) -> dict[str, Any]:
    hit = _OI.get(name)
    if hit and _time.time() - hit[0] < 120:
        return hit[1]
    chain = (_upstox_chain(name, upstox_token) if upstox_token else None) or _groww_chain(name) or _nse_chain(name)
    if not chain or not chain["rows"]:
        out = {"ok": False, "error": "Option chain unavailable right now (Groww and NSE both failed)"}
        _OI[name] = (_time.time(), out)
        return out
    rows = sorted(chain["rows"], key=lambda r: r["strike"])
    spot = float(chain["spot"] or 0)
    tot_ce = sum(r["ce_oi"] for r in rows)
    tot_pe = sum(r["pe_oi"] for r in rows)
    pcr = tot_pe / tot_ce if tot_ce else None
    ce_wall = max((r for r in rows if r["strike"] >= spot), key=lambda r: r["ce_oi"], default=None)
    pe_wall = max((r for r in rows if r["strike"] <= spot), key=lambda r: r["pe_oi"], default=None)

    def pain(k: float) -> float:
        return sum(max(0, k - r["strike"]) * r["ce_oi"] + max(0, r["strike"] - k) * r["pe_oi"] for r in rows)

    max_pain = min(rows, key=lambda r: pain(r["strike"]))["strike"]
    near = [r for r in rows if abs(r["strike"] - spot) <= 6 * INDICES[name]["step"]]
    ce_add = sum(r["ce_chg"] for r in near)
    pe_add = sum(r["pe_chg"] for r in near)
    if pe_add > 0 and pe_add > 1.3 * max(ce_add, 0):
        buildup = "put writing (bullish)"
    elif ce_add > 0 and ce_add > 1.3 * max(pe_add, 0):
        buildup = "call writing (bearish)"
    else:
        buildup = "balanced"
    bias = "bullish" if (pcr or 1) > 1.2 or buildup.startswith("put") else (
        "bearish" if (pcr or 1) < 0.8 or buildup.startswith("call") else "neutral")
    out = {"ok": True, "source": chain["source"], "expiry": chain["expiry"], "spot": r2(spot),
           "pcr": r2(pcr), "max_pain": max_pain,
           "call_wall": ce_wall["strike"] if ce_wall else None, "put_wall": pe_wall["strike"] if pe_wall else None,
           "ce_oi_added": ce_add, "pe_oi_added": pe_add, "buildup": buildup, "bias": bias}
    _OI[name] = (_time.time(), out)
    return out
