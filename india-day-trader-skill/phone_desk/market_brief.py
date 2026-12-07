"""Pre-market & post-market daily wrap — DAY TRADER తెలుగు style.

Reference channel: https://www.youtube.com/@daytradertelugu
Reference video:  https://youtu.be/QJb2ebeFXcc

Chapter pattern learned from that channel:
  1) Market Update (Nifty / Bank / mid-small / month)
  2) Why it moved (drivers — FII, rupee, crude, data, rebalance)
  3) Important data & upcoming events
  4) FII / flow pulse
  5) Gold & Silver (+ DXY / USDINR)
  6) India big news / policy
  7) Levels to watch next session
  8) Stock buzz (corporate movers from headlines)
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
OUT = TRADER / "market_brief.json"

INDEX_MAP = {
    "Nifty 50": "^NSEI",
    "Bank Nifty": "^NSEBANK",
    "Sensex": "^BSESN",
    "India VIX": "^INDIAVIX",
    "Nifty Midcap 100": "^NSEI",  # placeholder overwritten below if available
    "Nifty Smallcap 100": "^CNXSC",
}

# Prefer real midcap ticker where Yahoo exposes it
INDEX_MAP["Nifty Midcap 100"] = "^NSEMDCP50"

SECTOR_MAP = {
    "Nifty IT": "^CNXIT",
    "Nifty Bank": "^NSEBANK",
    "Nifty Pharma": "^CNXPHARMA",
    "Nifty Auto": "^CNXAUTO",
    "Nifty Metal": "^CNXMETAL",
    "Nifty Energy": "^CNXENERGY",
    "Nifty Realty": "^CNXREALTY",
    "Nifty FMCG": "^CNXFMCG",
}

GLOBAL_MAP = {
    "US ES futures": "ES=F",
    "Nasdaq futures": "NQ=F",
    "Dow futures": "YM=F",
    "Nikkei": "^N225",
    "Hang Seng": "^HSI",
    "USD/INR": "INR=X",
    "Dollar Index": "DX-Y.NYB",
    "US 10Y yield": "^TNX",
    "Brent crude": "BZ=F",
    "Gold": "GC=F",
    "Silver": "SI=F",
}

# Soft calendar (IST dates) — refreshed manually as year rolls; used as checklist
UPCOMING_EVENTS = [
    {"when": "Dec 4", "what": "RBI monetary policy"},
    {"when": "Dec 6", "what": "US markets 23-hr trading window (NYSE plan)"},
    {"when": "Dec 9", "what": "US Fed decision"},
    {"when": "Dec 12", "what": "US CPI inflation"},
]


def _now_ist() -> datetime:
    return datetime.now(IST)


def _chg_row(hist) -> dict[str, Any] | None:
    if hist is None or len(hist) < 2:
        return None
    prev = float(hist["Close"].iloc[-2])
    last = float(hist["Close"].iloc[-1])
    open_ = float(hist["Open"].iloc[-1]) if "Open" in hist.columns else last
    high = float(hist["High"].iloc[-1]) if "High" in hist.columns else last
    low = float(hist["Low"].iloc[-1]) if "Low" in hist.columns else last
    chg = (last - prev) / prev * 100 if prev else 0.0
    pts = last - prev
    return {
        "last": round(last, 2),
        "prev": round(prev, 2),
        "open": round(open_, 2),
        "high": round(high, 2),
        "low": round(low, 2),
        "chg_pct": round(chg, 2),
        "chg_pts": round(pts, 2),
    }


def _month_chg(hist) -> float | None:
    """Approx MTD % from first close of current month vs last close."""
    if hist is None or hist.empty:
        return None
    try:
        import pandas as pd

        h = hist.copy()
        if not isinstance(h.index, pd.DatetimeIndex):
            return None
        now = _now_ist()
        month = h[(h.index.month == now.month) & (h.index.year == now.year)]
        if len(month) < 1:
            return None
        first = float(month["Close"].iloc[0])
        last = float(h["Close"].iloc[-1])
        if not first:
            return None
        return round((last - first) / first * 100, 2)
    except Exception:
        return None


def _fetch_map(mapping: dict[str, str], with_mtd: bool = False) -> list[dict[str, Any]]:
    import yfinance as yf

    out = []
    for name, ticker in mapping.items():
        try:
            h = yf.Ticker(ticker).history(period="2mo" if with_mtd else "10d", interval="1d")
            row = _chg_row(h)
            if not row:
                continue
            item = {"name": name, "ticker": ticker, **row}
            if with_mtd:
                mtd = _month_chg(h)
                if mtd is not None:
                    item["mtd_pct"] = mtd
            out.append(item)
        except Exception:
            continue
    return out


def _session_phase(now: datetime | None = None) -> str:
    now = now or _now_ist()
    hm = now.hour * 100 + now.minute
    if hm < 915:
        return "pre"
    if hm < 1535:
        return "open"
    return "post"


def _row(rows: list[dict[str, Any]], name: str) -> dict[str, Any] | None:
    return next((x for x in rows if x.get("name") == name), None)


def _expand_news_queries() -> list[dict[str, str]]:
    """Broader RSS set to match DAY TRADER Telugu topic coverage."""
    try:
        from options_engine import fetch_macro_news
    except ImportError:
        from phone_desk.options_engine import fetch_macro_news

    base = fetch_macro_news(hours=24)
    # Extra topic queries
    import urllib.request
    import xml.etree.ElementTree as ET

    extra_q = [
        "FII OR FPI OR DII India equity when:1d",
        "gold OR silver MCX OR COMEX when:1d",
        "RBI OR GDP India OR rupee when:1d",
        "MSCI OR rebalancing India stocks when:7d",
    ]
    items = list(base)
    for q in extra_q:
        url = (
            "https://news.google.com/rss/search?q="
            + urllib.request.quote(q)
            + "&hl=en-IN&gl=IN&ceid=IN:en"
        )
        try:
            with urllib.request.urlopen(url, timeout=8) as resp:
                xml = resp.read()
            root = ET.fromstring(xml)
            for item in root.findall("./channel/item")[:3]:
                title = (item.findtext("title") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if title:
                    items.append({"title": title, "pub": pub, "query": q.split(" when")[0]})
        except Exception:
            continue
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for it in items:
        key = re.sub(r"\W+", "", (it.get("title") or "").lower())[:80]
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out[:18]


def _classify_news(news: list[dict[str, str]]) -> dict[str, list[str]]:
    buckets = {
        "fii": [],
        "gold": [],
        "policy": [],
        "macro": [],
        "stocks": [],
        "other": [],
    }
    for n in news:
        t = n.get("title") or ""
        tl = t.lower()
        if any(k in tl for k in ("fii", "fpi", "dii", "foreign investor", "portfolio investor")):
            buckets["fii"].append(t)
        elif any(k in tl for k in ("gold", "silver", "bullion", "mcx")):
            buckets["gold"].append(t)
        elif any(k in tl for k in ("rbi", "sebi", "policy", "rule", "gst", "budget", "mpc")):
            buckets["policy"].append(t)
        elif any(k in tl for k in ("gdp", "cpi", "inflation", "crude", "rupee", "fed", "fomc")):
            buckets["macro"].append(t)
        elif any(
            k in tl
            for k in (
                "stock",
                "shares",
                "order",
                "contract",
                "promoter",
                "result",
                "q2",
                "q3",
                "ipo",
            )
        ):
            buckets["stocks"].append(t)
        else:
            buckets["other"].append(t)
    return buckets


def _extract_fii_pulse(news: list[dict[str, str]]) -> list[str]:
    """Pull FII/DII crore mentions from headlines — DAY TRADER style flow block."""
    points: list[str] = []
    crore_re = re.compile(
        r"(FII|FPI|DII|foreign)[^.]{0,80}?([\d,]+\.?\d*)\s*(lakh\s*)?crore",
        re.I,
    )
    for n in news:
        t = n.get("title") or ""
        m = crore_re.search(t)
        if m:
            points.append(t[:140])
        elif re.search(r"\b(FII|FPI|DII)s?\b", t, re.I) and re.search(
            r"(buy|bought|sell|sold|inflow|outflow|invest)", t, re.I
        ):
            points.append(t[:140])
    if not points:
        points.append(
            "FII/DII exact print not in free RSS yet — refresh wrap after NSE/NSDL numbers, "
            "or cross-check Moneycontrol / NSDL."
        )
    return points[:5]


def build_levels(indices: list[dict[str, Any]]) -> list[str]:
    """Simple next-session levels from today's range — like channel 'watch these levels'."""
    nifty = _row(indices, "Nifty 50")
    bank = _row(indices, "Bank Nifty")
    out: list[str] = []
    if nifty:
        last, hi, lo = nifty["last"], nifty["high"], nifty["low"]
        # Psychological round + range pivots
        psych = round(last / 100) * 100
        support = round(lo - (hi - lo) * 0.15, 0)
        resist = round(hi + (hi - lo) * 0.15, 0)
        out.append(
            f"Nifty close {last:,.0f} (day {lo:,.0f}–{hi:,.0f}). "
            f"Watch sustain above {psych:,.0f}; support ~{support:,.0f}, resistance ~{resist:,.0f}."
        )
        out.append(
            "If cash late spike (rebalance / FII) — next day flat/neutral open can still be constructive; "
            "judge first hour vs yesterday high."
        )
    if bank:
        out.append(
            f"Bank Nifty {bank['last']:,.0f} ({bank['chg_pct']:+.2f}%) — "
            f"range {bank['low']:,.0f}–{bank['high']:,.0f}."
        )
    return out


def build_market_update(indices: list[dict[str, Any]], sectors: list[dict[str, Any]]) -> list[str]:
    """Section 1 — Market Update."""
    bullets: list[str] = []
    nifty = _row(indices, "Nifty 50")
    bank = _row(indices, "Bank Nifty")
    mid = _row(indices, "Nifty Midcap 100")
    small = _row(indices, "Nifty Smallcap 100")
    vix = _row(indices, "India VIX")

    if nifty:
        direction = "up" if nifty["chg_pct"] >= 0 else "down"
        line = (
            f"Nifty closed {direction} {abs(nifty['chg_pct']):.2f}% "
            f"({nifty['chg_pts']:+.0f} pts) at {nifty['last']:,.2f} "
            f"(range {nifty['low']:,.0f}–{nifty['high']:,.0f})."
        )
        if nifty.get("mtd_pct") is not None:
            line += f" Month-to-date ~{nifty['mtd_pct']:+.1f}%."
        bullets.append(line)
    if bank:
        line = f"Bank Nifty {bank['chg_pct']:+.2f}% at {bank['last']:,.2f}."
        if bank.get("mtd_pct") is not None:
            line += f" MTD ~{bank['mtd_pct']:+.1f}%."
        if nifty:
            line += " Banks " + (
                "led" if bank["chg_pct"] >= nifty["chg_pct"] else "lagged"
            ) + " the tape."
        bullets.append(line)
    if mid:
        bullets.append(f"Midcaps {mid['chg_pct']:+.2f}% — breadth check.")
    if small:
        bullets.append(f"Smallcaps {small['chg_pct']:+.2f}% — risk appetite gauge.")
    if vix:
        bullets.append(
            f"India VIX {vix['last']} ({vix['chg_pct']:+.2f}%) — "
            f"{'vol expanding' if vix['chg_pct'] > 2 else 'vol easing' if vix['chg_pct'] < -2 else 'vol steady'}."
        )
    if sectors:
        ranked = sorted(sectors, key=lambda x: x.get("chg_pct") or 0, reverse=True)
        best, worst = ranked[0], ranked[-1]
        bullets.append(
            f"Sector leadership: {best['name']} {best['chg_pct']:+.2f}% · "
            f"laggard {worst['name']} {worst['chg_pct']:+.2f}%."
        )
    return bullets


def build_top3_reasons(
    indices: list[dict[str, Any]],
    sectors: list[dict[str, Any]],
    global_rows: list[dict[str, Any]],
    buckets: dict[str, list[str]],
    fii_pulse: list[str],
) -> list[str]:
    """Signature DAY TRADER pattern: rank 3 concrete reasons for the move."""
    nifty = _row(indices, "Nifty 50")
    fx = _row(global_rows, "USD/INR")
    crude = _row(global_rows, "Brent crude")
    dxy = _row(global_rows, "Dollar Index")
    gold = _row(global_rows, "Gold")
    candidates: list[tuple[float, str]] = []

    # Score drivers by how "explanatory" they look vs today's tape
    move = abs((nifty or {}).get("chg_pct") or 0)
    if fii_pulse and "not in free RSS" not in (fii_pulse[0] or ""):
        candidates.append((3.5 + min(move, 2), f"Reason 1 candidate · Flows: {fii_pulse[0][:110]}"))
    if fx and abs(fx.get("chg_pct") or 0) >= 0.15:
        side = "softer" if fx["chg_pct"] > 0 else "firmer"
        candidates.append(
            (
                3.0 + abs(fx["chg_pct"]),
                f"Rupee {side}: USD/INR {fx['last']:.2f} ({fx['chg_pct']:+.2f}%) — often tracks FII / risk tone.",
            )
        )
    if crude and abs(crude.get("chg_pct") or 0) >= 0.8:
        candidates.append(
            (
                2.4 + abs(crude["chg_pct"]) * 0.3,
                f"Crude swing: Brent {crude['last']:.1f} ({crude['chg_pct']:+.2f}%) — macro & OMC cue.",
            )
        )
    if sectors:
        ranked = sorted(sectors, key=lambda x: abs(x.get("chg_pct") or 0), reverse=True)
        lead = ranked[0]
        candidates.append(
            (
                2.2 + abs(lead.get("chg_pct") or 0) * 0.4,
                f"Sector engine: {lead['name']} {lead['chg_pct']:+.2f}% led/lagged breadth.",
            )
        )
    for t in (buckets.get("macro") or [])[:2]:
        candidates.append((2.8, f"Macro print: {t[:110]}"))
    for t in (buckets.get("fii") or [])[:1]:
        candidates.append((3.2, f"Flow headline: {t[:110]}"))
    for t in (buckets.get("policy") or [])[:1]:
        candidates.append((2.5, f"Policy/news: {t[:110]}"))
    if gold and dxy and abs(gold.get("chg_pct") or 0) >= 0.4:
        candidates.append(
            (
                2.0 + abs(gold["chg_pct"]) * 0.3,
                f"Bullion/DXY: Gold {gold['chg_pct']:+.2f}% with Dollar Index {dxy['last']} ({dxy['chg_pct']:+.2f}%).",
            )
        )
    if nifty and move >= 0.8:
        candidates.append(
            (
                2.1,
                f"Size of move: Nifty {nifty['chg_pct']:+.2f}% — check one-time flow (MSCI/rebalance) vs clean trend.",
            )
        )

    candidates.sort(key=lambda x: x[0], reverse=True)
    top = []
    seen: set[str] = set()
    for _, text in candidates:
        key = text[:48].lower()
        if key in seen:
            continue
        seen.add(key)
        top.append(text)
        if len(top) == 3:
            break
    while len(top) < 3:
        top.append("Additional driver thin in free feeds — refresh after evening FII print.")
    # Label clearly as Top 3
    return [f"#{i+1} {t}" for i, t in enumerate(top)]


def build_why_moved(
    indices: list[dict[str, Any]],
    sectors: list[dict[str, Any]],
    global_rows: list[dict[str, Any]],
    news: list[dict[str, str]],
    buckets: dict[str, list[str]],
    fii_pulse: list[str] | None = None,
) -> list[str]:
    """Section 2 — Why it moved (DAY TRADER 'Market Fall/Move Explained')."""
    fii_pulse = fii_pulse or []
    bullets = build_top3_reasons(indices, sectors, global_rows, buckets, fii_pulse)
    nifty = _row(indices, "Nifty 50")
    fx = _row(global_rows, "USD/INR")
    crude = _row(global_rows, "Brent crude")
    gold = _row(global_rows, "Gold")
    dxy = _row(global_rows, "Dollar Index")

    if nifty and abs(nifty["chg_pct"]) >= 0.8:
        bullets.append(
            f"Tape note: Nifty {nifty['chg_pct']:+.2f}% — separate one-time flows "
            f"(MSCI/index rebalance, FII cash) from clean trend days."
        )
    if fx:
        bullets.append(
            f"USD/INR {fx['last']:.2f} ({fx['chg_pct']:+.2f}%) — rupee "
            f"{'softer (imported inflation / FII outflow risk)' if fx['chg_pct'] > 0 else 'firmer (often with FII buy / risk-on)'}."
        )
    if crude:
        bullets.append(
            f"Brent {crude['last']:.1f} ({crude['chg_pct']:+.2f}%) — energy/input cue for macros & OMCs."
        )
    if gold:
        extra = ""
        if dxy:
            extra = f" · DXY {dxy['last']} ({dxy['chg_pct']:+.2f}%)"
        bullets.append(
            f"Gold {gold['last']:.1f} ({gold['chg_pct']:+.2f}%){extra} — channel rule: read bullion with DXY + rupee together."
        )

    for t in (buckets.get("macro") or [])[:2]:
        bullets.append(f"Macro driver: {t[:120]}")
    for t in (buckets.get("policy") or [])[:1]:
        bullets.append(f"Policy/news: {t[:120]}")

    if len(bullets) <= 3:
        bullets.append("Insufficient secondary detail — refresh after FII print & evening headlines.")
    return bullets


def build_gold_silver_block(global_rows: list[dict[str, Any]], buckets: dict[str, list[str]]) -> list[str]:
    points: list[str] = []
    for name in ("Gold", "Silver", "Dollar Index", "USD/INR"):
        r = _row(global_rows, name)
        if r:
            points.append(f"{name}: {r['last']} ({r['chg_pct']:+.2f}%)")
    for t in (buckets.get("gold") or [])[:3]:
        points.append(t[:130])
    if len(points) <= 1:
        points.append("Gold/silver detail thin in RSS — watch COMEX + MCX vs DXY/rupee together.")
    return points


def build_pre_market(
    global_rows: list[dict[str, Any]],
    news: list[dict[str, str]],
    indices: list[dict[str, Any]],
    levels: list[str],
) -> dict[str, Any]:
    overnight = [g for g in global_rows if g["name"] not in ("USD/INR",)]
    risk = sum(1 if g["chg_pct"] > 0.2 else -1 if g["chg_pct"] < -0.2 else 0 for g in overnight)
    tone = "RISK-ON open bias" if risk >= 2 else "RISK-OFF open bias" if risk <= -2 else "MIXED open bias"
    points = [f"Overnight tone: {tone} (score {risk})."]
    for g in overnight[:7]:
        points.append(f"{g['name']}: {g['last']} ({g['chg_pct']:+.2f}%)")
    nifty = _row(indices, "Nifty 50")
    if nifty:
        points.append(
            f"Prior Nifty close {nifty['last']:,.2f} ({nifty['chg_pct']:+.2f}%) — "
            "watch ORB 09:15–09:30 for day trend."
        )
    for n in news[:4]:
        points.append(f"News: {n['title'][:120]}")
    points.extend(levels[:2])
    return {"tone": tone, "points": points, "news": news[:6]}


def build_market_brief() -> dict[str, Any]:
    try:
        from options_engine import fetch_global_context
    except ImportError:
        from phone_desk.options_engine import fetch_global_context

    indices = _fetch_map(INDEX_MAP, with_mtd=True)
    sectors = _fetch_map(SECTOR_MAP)
    global_rows = _fetch_map(GLOBAL_MAP)
    gctx = fetch_global_context()
    for m in gctx.get("markets") or []:
        if not any(r["name"] == m["name"] for r in global_rows):
            global_rows.append(
                {
                    "name": m["name"],
                    "ticker": m.get("ticker"),
                    "last": m.get("last"),
                    "prev": None,
                    "open": None,
                    "high": None,
                    "low": None,
                    "chg_pct": m.get("chg_pct"),
                    "chg_pts": None,
                }
            )

    news = _expand_news_queries()
    buckets = _classify_news(news)
    phase = _session_phase()

    market_update = build_market_update(indices, sectors)
    fii_pulse = _extract_fii_pulse(news)
    why = build_why_moved(indices, sectors, global_rows, news, buckets, fii_pulse=fii_pulse)
    top3 = [b for b in why if b.startswith("#")][:3]
    gold_block = build_gold_silver_block(global_rows, buckets)
    levels = build_levels(indices)
    india_news = (buckets.get("policy") or []) + (buckets.get("macro") or []) + (buckets.get("other") or [])
    stock_buzz = buckets.get("stocks") or []
    pre = build_pre_market(global_rows, news, indices, levels)

    nifty = _row(indices, "Nifty 50")
    if nifty and nifty["chg_pct"] >= 1:
        verdict = "Strong risk-on session"
    elif nifty and nifty["chg_pct"] <= -1:
        verdict = "Risk-off / selling pressure"
    elif nifty and nifty["chg_pct"] >= 0.2:
        verdict = "Mildly positive close"
    elif nifty and nifty["chg_pct"] <= -0.2:
        verdict = "Mildly negative close"
    else:
        verdict = "Range / mixed session"

    # DAY TRADER-style chaptered post-market object
    post_market = {
        "headline": verdict,
        "top3_reasons": top3,
        "chapters": [
            {"title": "1 · Market Update", "bullets": market_update},
            {"title": "2 · Top 3 reasons why it moved", "bullets": top3 or why[:3]},
            {"title": "3 · Why it moved · detail", "bullets": why},
            {
                "title": "4 · Important data & events",
                "bullets": [
                    f"{e['when']}: {e['what']}" for e in UPCOMING_EVENTS
                ]
                + [t[:120] for t in (buckets.get("macro") or [])[:3]],
            },
            {"title": "5 · FII / flow pulse", "bullets": fii_pulse},
            {"title": "6 · Gold & Silver", "bullets": gold_block},
            {
                "title": "7 · India big news",
                "bullets": [t[:130] for t in india_news[:5]]
                or ["No major policy headline in free RSS — refresh later."],
            },
            {"title": "8 · Levels to watch", "bullets": levels},
            {
                "title": "9 · Stock buzz",
                "bullets": [t[:130] for t in stock_buzz[:6]]
                or ["No clear stock-specific headlines in RSS yet."],
            },
        ],
    }

    payload = {
        "asof": datetime.now(timezone.utc).isoformat(),
        "asof_ist": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
        "phase": phase,
        "verdict": verdict,
        "style": "day_trader_telugu",
        "reference": {
            "channel": "DAY TRADER తెలుగు",
            "channel_url": "https://www.youtube.com/@daytradertelugu",
            "sample_video": "https://youtu.be/QJb2ebeFXcc",
            "process_video": "https://www.youtube.com/watch?v=cZYoRZhYRj0",
            "process_title": "My Daily Stock Market Analysis Process",
        },
        "short_mode": True,
        "why_moved": why,
        "top3_reasons": top3,
        "market_update": market_update,
        "pre_market": pre,
        "post_market": post_market,
        "fii_pulse": fii_pulse,
        "gold_silver": gold_block,
        "levels": levels,
        "stock_buzz": stock_buzz[:8],
        "upcoming_events": UPCOMING_EVENTS,
        "indices": indices,
        "sectors": sectors,
        "global": global_rows,
        "global_tone": gctx.get("tone"),
        "news": news,
        "disclaimer": (
            "Research wrap inspired by DAY TRADER తెలుగు chapter style. "
            "Free Yahoo/RSS feeds can lag. Not advice — verify FII/DII on NSDL/NSE."
        ),
    }
    TRADER.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def load_market_brief() -> dict[str, Any] | None:
    if not OUT.exists():
        return None
    try:
        return json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        return None


def _chip_class(chg: Any) -> str:
    try:
        v = float(chg)
    except Exception:
        return "flat"
    if v > 0.05:
        return "up"
    if v < -0.05:
        return "dn"
    return "flat"


def _chips_html(
    rows: list[dict[str, Any]] | None, names: list[str] | None = None, show_last: bool = True
) -> str:
    chips: list[str] = []
    for r in rows or []:
        if names and r.get("name") not in names:
            continue
        chg = r.get("chg_pct")
        cls = _chip_class(chg)
        if show_last and r.get("last") is not None and isinstance(chg, (int, float)):
            label = f"{r['name']} {r['last']} ({chg:+.2f}%)"
        elif isinstance(chg, (int, float)):
            label = f"{r['name']} {chg:+.2f}%"
        else:
            label = str(r.get("name") or "—")
        chips.append(f'<span class="chip {cls}">{label}</span>')
    if not chips:
        return ""
    return f'<div class="chip-row">{"".join(chips)}</div>'


def _chapter_html(title: str, bullets: list[str]) -> str:
    if not bullets:
        return ""
    lis = "".join(f"<li>{b}</li>" for b in bullets[:8])
    return (
        f"<div class='brief-chapter'><div class='brief-chapter-title'>{title}</div>"
        f"<ul class='brief-bullets'>{lis}</ul></div>"
    )


def _next_event_line(brief: dict[str, Any]) -> str:
    events = brief.get("upcoming_events") or UPCOMING_EVENTS
    if not events:
        return ""
    e = events[0]
    return f"Next: {e.get('when')} — {e.get('what')}"


def _clean_reason(text: str) -> str:
    t = text or ""
    for prefix in ("#1 ", "#2 ", "#3 ", "Reason 1 candidate · ", "Flow headline: ", "Macro print: "):
        if t.startswith(prefix):
            t = t[len(prefix) :]
    return t.strip()


def format_brief_html(brief: dict[str, Any] | None = None) -> str:
    """Short pre/post wrap — DAY TRADER process-video factor checklist only."""
    brief = brief or load_market_brief()
    if not brief:
        return ""

    phase = brief.get("phase") or "open"
    asof = brief.get("asof_ist") or ""
    indices = brief.get("indices") or []
    global_rows = brief.get("global") or []
    pre = brief.get("pre_market") or {}
    post = brief.get("post_market") or {}
    why = brief.get("why_moved") or []
    top3 = brief.get("top3_reasons") or post.get("top3_reasons") or [b for b in why if str(b).startswith("#")][:3]
    levels = brief.get("levels") or []
    fii_pulse = brief.get("fii_pulse") or []
    news = brief.get("news") or []
    verdict = brief.get("verdict") or post.get("headline") or "Daily market wrap"
    next_ev = _next_event_line(brief)

    index_chips = _chips_html(
        indices,
        names=["Nifty 50", "Bank Nifty", "India VIX"],
        show_last=True,
    )
    factor_chips = _chips_html(
        global_rows,
        names=[
            "US ES futures",
            "Nasdaq futures",
            "Nikkei",
            "USD/INR",
            "Dollar Index",
            "US 10Y yield",
            "Brent crude",
            "Gold",
        ],
        show_last=True,
    )

    show_pre = phase in ("pre", "open") or bool(pre.get("points"))
    show_post = phase in ("post", "open") or bool(top3 or why)
    blocks: list[str] = []

    if show_pre and pre:
        points = (pre.get("points") or [])[:3]
        # Prefer global/FX lines; skip long news dumps
        short_pts = []
        for p in points:
            if p.lower().startswith("news:"):
                continue
            short_pts.append(p)
            if len(short_pts) >= 3:
                break
        if len(short_pts) < 2:
            short_pts = points[:3]
        bullets = "".join(f"<li>{b}</li>" for b in short_pts)
        level_line = levels[0] if levels else ""
        tone = pre.get("tone") or "Overnight wrap"
        blocks.append(
            "<div class='brief-wrap'>"
            "<div class='brief-title'>Pre-market · Short</div>"
            f"<div class='brief-headline'>{tone}</div>"
            f"{factor_chips}"
            f"<ul class='brief-bullets'>{bullets}</ul>"
            + (f"<div class='brief-body'>{level_line}</div>" if level_line else "")
            + (f"<div class='brief-body'>{next_ev}</div>" if next_ev else "")
            + f"<div class='brief-meta'>Updated {asof} · factors: global · FII · DXY/10Y · crude/gold · India</div>"
            "</div>"
        )

    if show_post:
        reasons = [_clean_reason(t) for t in (top3 or why)[:3]]
        bullets = "".join(f"<li>{r}</li>" for r in reasons if r)
        fii_line = ""
        if fii_pulse and "not in free RSS" not in (fii_pulse[0] or ""):
            fii_line = f"<div class='brief-body'><b>FII:</b> {fii_pulse[0][:110]}</div>"
        headline = ""
        if news:
            headline = f"<div class='brief-body'><b>Headline:</b> {(news[0].get('title') or '')[:110]}</div>"
        level_line = levels[0] if levels else ""
        blocks.append(
            "<div class='brief-wrap'>"
            "<div class='brief-title'>Post-market · Short</div>"
            f"<div class='brief-headline'>{verdict}</div>"
            f"{index_chips}{factor_chips}"
            f"<div class='brief-chapter-title'>Top 3 reasons</div>"
            f"<ul class='brief-bullets'>{bullets}</ul>"
            f"{fii_line}{headline}"
            + (f"<div class='brief-body'><b>Levels:</b> {level_line}</div>" if level_line else "")
            + (f"<div class='brief-body'>{next_ev}</div>" if next_ev else "")
            + f"<div class='brief-meta'>Updated {asof} · process: "
            "global → FII → bonds/DXY → Fed/data → crude/gold → India</div>"
            "</div>"
        )

    if not blocks:
        blocks.append(
            "<div class='brief-wrap'>"
            "<div class='brief-title'>Market brief</div>"
            f"<div class='brief-headline'>{verdict}</div>"
            f"{index_chips}{factor_chips}"
            f"<div class='brief-meta'>Updated {asof}</div>"
            "</div>"
        )
    return "\n".join(blocks)
