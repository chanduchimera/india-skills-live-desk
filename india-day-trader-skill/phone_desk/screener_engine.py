"""Desk screener — local mirrors of best screener.in day-trade screens.

Source recipes reviewed on screener.in:
  - INTRADAY SCREENER  https://www.screener.in/screens/3467621/intraday-screener/
  - Intraday Momentum  https://www.screener.in/screens/2618923/intraday-momentum-picks/
  - Near 52w / Breakout / Darvas family (popular screens)
  - Price Volume Action (weekly vol surge + up day)

Yahoo bars approximate Screener.in ratios (NSE data there is delayed too).
Not advice — watchlist filter only.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
UNIVERSE = TRADER / "universe.txt"
OUT = TRADER / "screener_hits.json"
SCANNER_WL = TRADER / "scanner_watchlist.json"

# Curated screens we concluded fit this day-trade desk
SCREEN_CATALOG: dict[str, dict[str, Any]] = {
    "intraday_ready": {
        "label": "Intraday ready (Screener clone)",
        "source": "https://www.screener.in/screens/3467621/intraday-screener/",
        "why": (
            "Best desk fit: liquid mid/large, abnormal volume, already moving, "
            "structurally strong (above 50DMA / near 52w high). Watchlist only — not a buy call."
        ),
        "rules_human": [
            "Price > ₹100",
            "Avg daily volume (20d) ≥ 5L",
            "Today vol ≥ 2× avg (when available)",
            "|1W return| ≥ 2%",
            "|1D return| ≥ 0.5%",
            "Price > SMA50 OR within 10% of 52w high OR in top 20% of 52w range",
        ],
    },
    "momentum_up": {
        "label": "Intraday momentum up",
        "source": "https://www.screener.in/screens/2618923/intraday-momentum-picks/",
        "why": "Liquid names already green ≥1% and above SMA50 — momentum continuation watch.",
        "rules_human": [
            "Price > ₹100",
            "Above SMA50",
            "Day gain ≥ 1%",
            "Avg volume ≥ 3L",
            "Within 25% of 52w high (not washed out)",
        ],
    },
    "near_52w_high": {
        "label": "Near 52w high / breakout family",
        "source": "https://www.screener.in/screens/",
        "why": "Darvas / breakout / new-high screens — leaders near highs with volume.",
        "rules_human": [
            "Within 10% of 52w high",
            "Above SMA50",
            "Avg volume ≥ 1L",
            "Price > ₹10",
        ],
    },
    "price_volume_surge": {
        "label": "Price + volume surge",
        "source": "https://www.screener.in/screens/",
        "why": "Price Volume Action style: participation expanding with positive price.",
        "rules_human": [
            "Recent 5d avg vol ≥ 2× prior 20d avg",
            "Day return > 0",
            "Price > ₹50",
        ],
    },
}


def load_universe(limit: int = 80) -> list[str]:
    syms: list[str] = []
    if UNIVERSE.exists():
        for line in UNIVERSE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            sym = line.split("|")[0].strip().upper()
            if sym:
                syms.append(sym)
    # fallback Nifty-ish liquid set
    if not syms:
        syms = [
            "RELIANCE",
            "TCS",
            "INFY",
            "HDFCBANK",
            "ICICIBANK",
            "SBIN",
            "AXISBANK",
            "BHARTIARTL",
            "ITC",
            "LT",
            "M&M",
            "MARUTI",
            "BEL",
            "NTPC",
            "ONGC",
        ]
    return syms[:limit]


def _hist_map(symbols: list[str], period: str = "6mo") -> dict[str, pd.DataFrame]:
    import yfinance as yf

    tickers = " ".join(f"{s}.NS" for s in symbols)
    raw = yf.download(
        tickers,
        period=period,
        interval="1d",
        group_by="ticker",
        auto_adjust=False,
        threads=True,
        progress=False,
    )
    out: dict[str, pd.DataFrame] = {}
    if raw is None or raw.empty:
        return out
    # multi-ticker vs single
    if len(symbols) == 1:
        s = symbols[0]
        df = raw.copy()
        if isinstance(df.columns, pd.MultiIndex):
            df.columns = [c[0] for c in df.columns]
        out[s] = df.dropna(how="all")
        return out
    for s in symbols:
        try:
            if s + ".NS" in raw.columns.get_level_values(0):
                df = raw[s + ".NS"].copy()
            elif s in raw.columns.get_level_values(0):
                df = raw[s].copy()
            else:
                continue
            df = df.dropna(how="all")
            if not df.empty:
                out[s] = df
        except Exception:
            continue
    return out


def _metrics(df: pd.DataFrame) -> dict[str, float] | None:
    if df is None or len(df) < 55:
        return None
    close = df["Close"].astype(float)
    vol = df["Volume"].astype(float) if "Volume" in df.columns else pd.Series(dtype=float)
    last = float(close.iloc[-1])
    prev = float(close.iloc[-2]) if len(close) > 1 else last
    week_ago = float(close.iloc[-6]) if len(close) > 6 else prev
    high_52 = float(close.tail(252).max())
    low_52 = float(close.tail(252).min())
    sma50 = float(close.tail(50).mean())
    avg_vol_20 = float(vol.tail(20).mean()) if len(vol) >= 20 else 0.0
    avg_vol_5 = float(vol.tail(5).mean()) if len(vol) >= 5 else 0.0
    avg_vol_prior = float(vol.iloc[-25:-5].mean()) if len(vol) >= 25 else avg_vol_20
    today_vol = float(vol.iloc[-1]) if len(vol) else 0.0
    day_ret = (last / prev - 1.0) * 100 if prev else 0.0
    week_ret = (last / week_ago - 1.0) * 100 if week_ago else 0.0
    from_high = (high_52 - last) / high_52 if high_52 else 1.0
    range_pos = (last - low_52) / (high_52 - low_52) if high_52 > low_52 else 0.0
    return {
        "price": last,
        "day_ret": day_ret,
        "week_ret": week_ret,
        "sma50": sma50,
        "avg_vol_20": avg_vol_20,
        "avg_vol_5": avg_vol_5,
        "avg_vol_prior": avg_vol_prior,
        "today_vol": today_vol,
        "from_52w_high": from_high,
        "range_pos_52w": range_pos,
        "above_sma50": 1.0 if last > sma50 else 0.0,
    }


def _pass_intraday_ready(m: dict[str, float]) -> tuple[bool, list[str]]:
    reasons = []
    if m["price"] <= 100:
        return False, reasons
    if m["avg_vol_20"] < 500_000:
        return False, reasons
    # volume spike optional if today vol missing/0 (Yahoo lag)
    vol_ok = m["today_vol"] <= 0 or m["today_vol"] >= 2 * m["avg_vol_20"]
    week_vol_ok = m["avg_vol_5"] >= 1.2 * m["avg_vol_20"] or m["today_vol"] <= 0
    if not vol_ok:
        return False, reasons
    if not week_vol_ok and m["today_vol"] > 0:
        return False, reasons
    if abs(m["week_ret"]) < 2:
        return False, reasons
    if abs(m["day_ret"]) < 0.5:
        return False, reasons
    struct = (
        m["above_sma50"] > 0
        or m["range_pos_52w"] >= 0.80
        or m["from_52w_high"] <= 0.10
    )
    if not struct:
        return False, reasons
    reasons.append("liquid+moving+structure")
    if m["today_vol"] >= 2 * m["avg_vol_20"] > 0:
        reasons.append("vol≥2×avg")
    if m["above_sma50"]:
        reasons.append(">SMA50")
    if m["from_52w_high"] <= 0.10:
        reasons.append("near 52w high")
    return True, reasons


def _pass_momentum_up(m: dict[str, float]) -> tuple[bool, list[str]]:
    if m["price"] <= 100 or m["above_sma50"] <= 0:
        return False, []
    if m["day_ret"] < 1.0:
        return False, []
    if m["avg_vol_20"] < 300_000:
        return False, []
    if m["from_52w_high"] > 0.25:
        return False, []
    return True, [f"+{m['day_ret']:.1f}% day", ">SMA50"]


def _pass_near_high(m: dict[str, float]) -> tuple[bool, list[str]]:
    if m["price"] <= 10 or m["avg_vol_20"] < 100_000:
        return False, []
    if m["from_52w_high"] > 0.10:
        return False, []
    if m["above_sma50"] <= 0:
        return False, []
    return True, [f"{m['from_52w_high']*100:.1f}% off high"]


def _pass_pv_surge(m: dict[str, float]) -> tuple[bool, list[str]]:
    if m["price"] <= 50 or m["day_ret"] <= 0:
        return False, []
    if m["avg_vol_prior"] <= 0 or m["avg_vol_5"] < 2 * m["avg_vol_prior"]:
        return False, []
    return True, ["5d vol ≥ 2× prior", f"+{m['day_ret']:.1f}%"]


_PASSERS = {
    "intraday_ready": _pass_intraday_ready,
    "momentum_up": _pass_momentum_up,
    "near_52w_high": _pass_near_high,
    "price_volume_surge": _pass_pv_surge,
}


def run_screener(
    screen_id: str = "intraday_ready",
    symbols: list[str] | None = None,
    limit_universe: int = 80,
) -> dict[str, Any]:
    if screen_id not in SCREEN_CATALOG:
        raise ValueError(f"Unknown screen {screen_id}")
    meta = SCREEN_CATALOG[screen_id]
    syms = symbols or load_universe(limit_universe)
    hist = _hist_map(syms)
    hits: list[dict[str, Any]] = []
    for s, df in hist.items():
        m = _metrics(df)
        if not m:
            continue
        ok, reasons = _PASSERS[screen_id](m)
        if not ok:
            continue
        score = abs(m["day_ret"]) + abs(m["week_ret"]) * 0.3
        if m["today_vol"] > 0 and m["avg_vol_20"] > 0:
            score += min(5.0, m["today_vol"] / m["avg_vol_20"])
        hits.append(
            {
                "symbol": s,
                "price": round(m["price"], 2),
                "day_ret_pct": round(m["day_ret"], 2),
                "week_ret_pct": round(m["week_ret"], 2),
                "avg_vol_20": int(m["avg_vol_20"]),
                "today_vol": int(m["today_vol"]),
                "sma50": round(m["sma50"], 2),
                "from_52w_high_pct": round(m["from_52w_high"] * 100, 2),
                "range_pos_52w": round(m["range_pos_52w"] * 100, 1),
                "reasons": reasons,
                "score": round(score, 2),
                "screener_url": f"https://www.screener.in/company/{s}/",
            }
        )
    hits.sort(key=lambda x: x["score"], reverse=True)
    payload = {
        "screen_id": screen_id,
        "label": meta["label"],
        "source": meta["source"],
        "why": meta["why"],
        "rules": meta["rules_human"],
        "asof": datetime.now(timezone.utc).isoformat(),
        "universe_size": len(syms),
        "scanned": len(hist),
        "hits": hits,
        "disclaimer": (
            "Local clone of screener.in recipe using Yahoo daily bars (can lag). "
            "Filter for watchlist / FORMING only — not buy/sell advice."
        ),
    }
    TRADER.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    # Always refresh the separate scanner watchlist (not equity FORMING)
    save_scanner_watchlist(payload)
    return payload


def load_last_screener() -> dict[str, Any] | None:
    if not OUT.exists():
        return None
    try:
        return json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        return None


def load_scanner_watchlist() -> dict[str, Any]:
    """Dedicated scanner watchlist — separate from equity FORMING watchlist.json."""
    if not SCANNER_WL.exists():
        return {
            "created_by": "phone_desk_screener",
            "items": [],
            "screen_id": None,
            "label": None,
            "updated_at": None,
        }
    try:
        return json.loads(SCANNER_WL.read_text(encoding="utf-8"))
    except Exception:
        return {"items": [], "created_by": "phone_desk_screener"}


def save_scanner_watchlist(scan_payload: dict[str, Any]) -> dict[str, Any]:
    """Replace scanner watchlist with latest screen hits (keeps history of last screen)."""
    items = []
    for h in scan_payload.get("hits") or []:
        items.append(
            {
                "symbol": h["symbol"],
                "price": h.get("price"),
                "day_ret_pct": h.get("day_ret_pct"),
                "week_ret_pct": h.get("week_ret_pct"),
                "avg_vol_20": h.get("avg_vol_20"),
                "today_vol": h.get("today_vol"),
                "sma50": h.get("sma50"),
                "from_52w_high_pct": h.get("from_52w_high_pct"),
                "range_pos_52w": h.get("range_pos_52w"),
                "reasons": h.get("reasons") or [],
                "score": h.get("score"),
                "screen_id": scan_payload.get("screen_id"),
                "screen_label": scan_payload.get("label"),
                "screener_url": h.get("screener_url"),
                "stage": "SCANNER_WATCH",
                "note": "Scanner watchlist only — not equity FORMING until you copy",
            }
        )
    data = {
        "created_by": "phone_desk_screener",
        "screen_id": scan_payload.get("screen_id"),
        "label": scan_payload.get("label"),
        "source": scan_payload.get("source"),
        "rules": scan_payload.get("rules"),
        "asof": scan_payload.get("asof"),
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(items),
        "items": items,
    }
    TRADER.mkdir(parents=True, exist_ok=True)
    SCANNER_WL.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return data


def clear_scanner_watchlist() -> None:
    if SCANNER_WL.exists():
        SCANNER_WL.unlink()


def remove_from_scanner_watchlist(symbol: str) -> int:
    data = load_scanner_watchlist()
    before = len(data.get("items") or [])
    data["items"] = [x for x in (data.get("items") or []) if x.get("symbol") != symbol]
    data["count"] = len(data["items"])
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    SCANNER_WL.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return before - len(data["items"])


def push_hits_to_watchlist(hits: list[dict[str, Any]], max_n: int = 15) -> int:
    """Merge screener hits into trader-in/watchlist.json as forming setups."""
    path = TRADER / "watchlist.json"
    existing: dict[str, Any] = {"hits": []}
    if path.exists():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    by = {h["symbol"]: h for h in (existing.get("hits") or []) if h.get("symbol")}
    added = 0
    for h in hits[:max_n]:
        sym = h["symbol"]
        if sym in by:
            setups = list(dict.fromkeys((by[sym].get("setups") or []) + ["screener_intraday"]))
            by[sym]["setups"] = setups
            by[sym]["price"] = h.get("price") or by[sym].get("price")
            continue
        by[sym] = {
            "symbol": sym,
            "setups": ["screener_intraday"],
            "price": h.get("price"),
            "rsi": None,
            "volume": h.get("today_vol") or h.get("avg_vol_20"),
            "flat_by_default": "15:00",
            "cas": True,
            "note": "From desk screener.in clone — FORMING watch",
        }
        added += 1
    existing["hits"] = list(by.values())
    existing["created_by"] = existing.get("created_by") or "phone_desk_screener"
    existing["updated_at"] = datetime.now(timezone.utc).isoformat()
    path.write_text(json.dumps(existing, indent=2), encoding="utf-8")
    return added
