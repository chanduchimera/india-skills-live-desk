"""Nifty / Bank Nifty / Sensex options desk — trend-first signals + fallback hedge."""

from __future__ import annotations

import json
import re
import urllib.request
from dataclasses import asdict, dataclass, field
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from xml.etree import ElementTree as ET
from zoneinfo import ZoneInfo

import pandas as pd

try:
    from charts import fetch_index_ohlc
except ImportError:  # package-style import
    from phone_desk.charts import fetch_index_ohlc

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
STATE_PATH = TRADER / "options_state.json"
HOLIDAYS_PATH = TRADER / "holidays.json"

# Spot feeds + strike step + lot size (update lots when NSE changes)
UNDERLYINGS: dict[str, dict[str, Any]] = {
    "NIFTY": {
        "label": "Nifty 50",
        "yahoo": "^NSEI",
        "quote_keys": ["NSE:NIFTY 50", "NSE:NIFTY"],
        "strike_step": 50,
        "lot_size": 65,
        "exchange": "NFO",
        "expiry_weekday": 1,  # Tuesday
        "expiry_mode": "weekly",
        "fallback_pts": 80,
        "orb_buffer_pts": 15,
    },
    "BANKNIFTY": {
        "label": "Bank Nifty",
        "yahoo": "^NSEBANK",
        "quote_keys": ["NSE:NIFTY BANK", "NSE:BANKNIFTY"],
        "strike_step": 100,
        "lot_size": 30,
        "exchange": "NFO",
        # Monthly expiry (last Tuesday of month) — no weekly BN currently
        "expiry_weekday": 1,
        "expiry_mode": "monthly",
        "fallback_pts": 180,
        "orb_buffer_pts": 40,
    },
    "SENSEX": {
        "label": "Sensex",
        "yahoo": "^BSESN",
        "quote_keys": ["BSE:SENSEX"],
        "strike_step": 100,
        "lot_size": 20,
        "exchange": "BFO",
        "expiry_weekday": 3,  # Thursday weekly
        "expiry_mode": "weekly",
        "fallback_pts": 250,
        "orb_buffer_pts": 50,
    },
}

GLOBAL_TICKERS = {
    "US futures (ES)": "ES=F",
    "Nasdaq futures (NQ)": "NQ=F",
    "Dow futures (YM)": "YM=F",
    "Nikkei": "^N225",
    "Hang Seng": "^HSI",
    "India VIX": "^INDIAVIX",
}


@dataclass
class OptionSignal:
    underlying: str
    side: str  # CE | PE
    action: str  # BUY
    strike: int
    expiry: str
    pattern: str
    trend: str
    spot: float
    entry_index: float
    stop_index: float
    target_index: float
    premium_entry: float | None
    premium_stop: float | None
    premium_target: float | None
    lots: int
    capital_used: float | None
    reason: str
    news_note: str
    global_note: str
    flat_by: str
    status: str
    fallback: dict[str, Any] = field(default_factory=dict)
    notify: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _now_ist() -> datetime:
    return datetime.now(IST)


def _load_holidays() -> set[str]:
    if not HOLIDAYS_PATH.exists():
        return set()
    try:
        data = json.loads(HOLIDAYS_PATH.read_text(encoding="utf-8"))
        return set((data.get("holidays") or {}).keys())
    except Exception:
        return set()


def _last_weekday_of_month(year: int, month: int, weekday: int) -> date:
    """Last given weekday (0=Mon … 6=Sun) in month."""
    if month == 12:
        nxt = date(year + 1, 1, 1)
    else:
        nxt = date(year, month + 1, 1)
    d = nxt - timedelta(days=1)
    while d.weekday() != weekday:
        d -= timedelta(days=1)
    return d


def next_weekly_expiry(underlying: str, asof: date | None = None) -> date:
    """Next option expiry for underlying (weekly or monthly) skipping holidays."""
    meta = UNDERLYINGS[underlying]
    wd = int(meta["expiry_weekday"])
    holidays = _load_holidays()
    d0 = asof or _now_ist().date()
    mode = str(meta.get("expiry_mode") or "weekly")

    if mode == "monthly":
        # BankNifty: last Tuesday of current month, else next month
        cand = _last_weekday_of_month(d0.year, d0.month, wd)
        if cand < d0 or cand.isoformat() in holidays:
            y, m = (d0.year + 1, 1) if d0.month == 12 else (d0.year, d0.month + 1)
            cand = _last_weekday_of_month(y, m, wd)
        # If holiday, walk back within month
        while cand.isoformat() in holidays:
            cand -= timedelta(days=1)
        return cand

    d = d0
    for _ in range(21):
        if d.weekday() == wd and d.isoformat() not in holidays:
            return d
        d += timedelta(days=1)
    return d


def round_strike(spot: float, step: int, side: str, prefer: str = "atm") -> int:
    """Auto strike: ATM, or slight ITM for buying."""
    atm = int(round(spot / step) * step)
    if prefer == "atm":
        return atm
    if side == "CE":
        # slight ITM call = lower strike
        return atm - step if prefer == "itm" else atm
    # PE slight ITM = higher strike
    return atm + step if prefer == "itm" else atm


def _session_orb(df: pd.DataFrame) -> tuple[float | None, float | None, float | None]:
    if df is None or df.empty or "Date" not in df.columns:
        return None, None, None
    day = df.copy()
    day["hm"] = day["Date"].dt.strftime("%H:%M")
    orb = day[day["hm"].between("09:15", "09:30")]
    if orb.empty:
        return None, None, None
    hi = float(orb["High"].max())
    lo = float(orb["Low"].min())
    return hi, lo, (hi + lo) / 2.0


def identify_day_trend(df: pd.DataFrame, spot: float, buffer_pts: float) -> dict[str, Any]:
    """Golden rule #1: trend of the day from ORB + structure."""
    if df is None or df.empty:
        return {
            "trend": "UNKNOWN",
            "bias": "WAIT",
            "pattern": "no_bars",
            "reason": "No index bars yet — wait for open structure",
            "or_high": None,
            "or_low": None,
            "or_mid": None,
        }
    or_high, or_low, or_mid = _session_orb(df)
    day_open = float(df.iloc[0]["Open"])
    day_high = float(df["High"].max())
    day_low = float(df["Low"].min())
    last_close = float(df.iloc[-1]["Close"])
    spot = float(spot or last_close)

    # Simple structure: HH/HL vs LH/LL using two halves
    mid_i = max(1, len(df) // 2)
    first, second = df.iloc[:mid_i], df.iloc[mid_i:]
    hh = float(second["High"].max()) >= float(first["High"].max())
    hl = float(second["Low"].min()) >= float(first["Low"].min())
    lh = float(second["High"].max()) < float(first["High"].max())
    ll = float(second["Low"].min()) < float(first["Low"].min())

    pattern = "range"
    trend = "SIDEWAYS"
    bias = "WAIT"
    reason = "Inside range — no clean pattern yet"

    if or_high is not None and spot >= or_high + buffer_pts and hh and hl:
        pattern = "ORB_BREAKOUT_UP"
        trend = "BULLISH"
        bias = "CE"
        reason = f"Price above OR high {or_high:.0f} + HH/HL structure"
    elif or_low is not None and spot <= or_low - buffer_pts and lh and ll:
        pattern = "ORB_BREAKOUT_DOWN"
        trend = "BEARISH"
        bias = "PE"
        reason = f"Price below OR low {or_low:.0f} + LH/LL structure"
    elif spot > day_open * 1.002 and hh and hl:
        pattern = "TREND_UP_PA"
        trend = "BULLISH"
        bias = "CE"
        reason = "Above day open with higher-high / higher-low price action"
    elif spot < day_open * 0.998 and lh and ll:
        pattern = "TREND_DOWN_PA"
        trend = "BEARISH"
        bias = "PE"
        reason = "Below day open with lower-high / lower-low price action"
    elif or_high and or_low and or_low < spot < or_high:
        pattern = "INSIDE_OPENING_RANGE"
        trend = "SIDEWAYS"
        bias = "WAIT"
        reason = f"Still inside OR ({or_low:.0f}–{or_high:.0f}) — no signal"

    return {
        "trend": trend,
        "bias": bias,
        "pattern": pattern,
        "reason": reason,
        "or_high": or_high,
        "or_low": or_low,
        "or_mid": or_mid,
        "day_open": day_open,
        "day_high": day_high,
        "day_low": day_low,
        "spot": spot,
    }


def fetch_global_context() -> dict[str, Any]:
    """Parallel global tape — overnight risk-on/off."""
    import yfinance as yf

    rows = []
    risk_votes = 0
    for label, ticker in GLOBAL_TICKERS.items():
        try:
            hist = yf.Ticker(ticker).history(period="5d", interval="1d")
            if hist is None or len(hist) < 2:
                continue
            prev, last = float(hist["Close"].iloc[-2]), float(hist["Close"].iloc[-1])
            chg = (last - prev) / prev * 100 if prev else 0.0
            rows.append({"name": label, "ticker": ticker, "last": last, "chg_pct": round(chg, 2)})
            if "VIX" in label.upper():
                risk_votes += -1 if chg > 5 else (1 if chg < -3 else 0)
            else:
                risk_votes += 1 if chg > 0.15 else (-1 if chg < -0.15 else 0)
        except Exception:
            continue
    if risk_votes >= 2:
        tone = "GLOBAL RISK-ON"
    elif risk_votes <= -2:
        tone = "GLOBAL RISK-OFF"
    else:
        tone = "GLOBAL MIXED"
    return {"tone": tone, "risk_votes": risk_votes, "markets": rows}


def fetch_macro_news(hours: int = 18) -> list[dict[str, str]]:
    """Lightweight India + global macro headlines (RSS)."""
    queries = [
        "Nifty OR BankNifty OR Sensex when:1d",
        "RBI OR Federal Reserve OR FOMC OR CPI India when:1d",
        "SEBI OR crude oil OR USDINR when:1d",
    ]
    items: list[dict[str, str]] = []
    for q in queries:
        url = (
            "https://news.google.com/rss/search?q="
            + urllib.request.quote(q)
            + "&hl=en-IN&gl=IN&ceid=IN:en"
        )
        try:
            with urllib.request.urlopen(url, timeout=8) as resp:
                xml = resp.read()
            root = ET.fromstring(xml)
            for item in root.findall("./channel/item")[:4]:
                title = (item.findtext("title") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if title:
                    items.append({"title": title, "pub": pub, "query": q.split(" when")[0]})
        except Exception:
            continue
    # de-dupe
    seen = set()
    out = []
    for it in items:
        key = re.sub(r"\W+", "", it["title"].lower())[:80]
        if key in seen:
            continue
        seen.add(key)
        out.append(it)
    return out[:12]


def news_bias(headlines: list[dict[str, str]]) -> dict[str, str]:
    text = " ".join(h["title"].lower() for h in headlines)
    bear = sum(
        1
        for w in (
            "crash",
            "war",
            "attack",
            "hike",
            "inflation surge",
            "sell-off",
            "selloff",
            "downgrade",
            "default",
            "geopolit",
        )
        if w in text
    )
    bull = sum(
        1
        for w in ("cut rate", "rate cut", "rally", "record high", "peace", "stimulus", "beat estimate")
        if w in text
    )
    if bear >= 2 and bear > bull:
        return {
            "bias": "CAUTION_BEARISH",
            "note": "Macro headlines lean risk-off — prefer PE or wait; tighten SL",
        }
    if bull >= 2 and bull > bear:
        return {
            "bias": "CAUTION_BULLISH",
            "note": "Macro headlines lean risk-on — CE ok only if day trend agrees",
        }
    return {"bias": "NEUTRAL", "note": "No extreme macro spike in recent headlines"}


def estimate_atm_premium(spot: float, day_range: float, days_to_expiry: int) -> float:
    """Rough ATM premium when option chain unavailable (tooling estimate only)."""
    # ~0.35–0.55% of spot scaled by remaining session range / DTE
    base = spot * 0.0045
    if day_range and spot:
        base = max(base, day_range * 0.35)
    if days_to_expiry <= 0:
        base *= 0.55  # expiry decay
    elif days_to_expiry == 1:
        base *= 0.75
    return round(max(5.0, base), 1)


def size_lots(
    capital: float | None,
    premium: float,
    lot_size: int,
    premium_stop: float,
    risk_pct: float = 1.0,
    max_lots: int = 10,
) -> tuple[int, float | None, str]:
    """Optional capital → lots. Default 1 lot if capital not set."""
    if not capital or capital <= 0 or premium <= 0:
        return 1, None, "Capital off — default 1 lot (enable capital for auto size)"
    risk_budget = capital * (risk_pct / 100.0)
    risk_per_lot = max(0.5, premium - premium_stop) * lot_size
    by_risk = int(risk_budget // risk_per_lot) if risk_per_lot > 0 else 0
    by_cash = int(capital // (premium * lot_size))
    lots = max(0, min(by_risk, by_cash, max_lots))
    note_extra = ""
    if lots < 1 and by_cash >= 1:
        # Still show a tradeable 1-lot idea; risk % is just too tight
        lots = 1
        note_extra = f" · risk {risk_pct}% too tight vs SL (needs ~₹{risk_per_lot:,.0f}/lot) — using 1 cash-fit lot"
    if lots < 1:
        return 0, 0.0, "Capital too small for 1 lot premium — add capital"
    used = lots * premium * lot_size
    return lots, used, f"Sized by ₹{capital:,.0f} · risk {risk_pct}% · {lots} lot(s){note_extra}"


def load_options_state() -> dict[str, Any]:
    if STATE_PATH.exists():
        try:
            return json.loads(STATE_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"active": {}, "alerts_fired": {}, "updated_at": None}


def save_options_state(state: dict[str, Any]) -> None:
    TRADER.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = _now_ist().isoformat()
    STATE_PATH.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _spot_from_quotes(underlying: str, quotes: dict[str, Any] | None) -> float | None:
    q = (quotes or {}).get("quotes") or {}
    for key in UNDERLYINGS[underlying]["quote_keys"]:
        row = q.get(key)
        if not row:
            continue
        px = row.get("last_price") or row.get("ltp") or row.get("price")
        try:
            return float(px)
        except (TypeError, ValueError):
            continue
    return None


def build_primary_signal(
    underlying: str,
    *,
    capital: float | None = None,
    risk_pct: float = 1.0,
    prefer_itm: bool = False,
    quotes: dict[str, Any] | None = None,
    global_ctx: dict[str, Any] | None = None,
    headlines: list[dict[str, str]] | None = None,
) -> OptionSignal | dict[str, Any]:
    meta = UNDERLYINGS[underlying]
    df = fetch_index_ohlc(meta["yahoo"], interval="5m", period="5d", last_session_only=True)
    spot_q = _spot_from_quotes(underlying, quotes)
    spot = spot_q or (float(df.iloc[-1]["Close"]) if df is not None and not df.empty else None)
    if spot is None:
        return {"underlying": underlying, "status": "NO_DATA", "reason": "No spot / bars"}

    trend_info = identify_day_trend(df, spot, float(meta["orb_buffer_pts"]))
    gctx = global_ctx or fetch_global_context()
    news = headlines if headlines is not None else fetch_macro_news()
    nb = news_bias(news)

    expiry = next_weekly_expiry(underlying)
    dte = (expiry - _now_ist().date()).days
    day_range = float(df["High"].max() - df["Low"].min()) if df is not None and not df.empty else spot * 0.01

    # Align option side with day trend; block when global/news disagree hard
    bias = trend_info["bias"]
    votes = int(gctx.get("risk_votes") or 0)
    if bias == "CE" and (
        (nb["bias"] == "CAUTION_BEARISH" and gctx.get("tone") == "GLOBAL RISK-OFF")
        or votes <= -3
    ):
        return {
            "underlying": underlying,
            "status": "WAIT",
            "trend": trend_info["trend"],
            "pattern": trend_info["pattern"],
            "reason": "Bullish PA blocked by global/news risk-off — no CE yet",
            "news_note": nb["note"],
            "global_note": gctx.get("tone"),
            "expiry": expiry.isoformat(),
            "spot": spot,
        }
    if bias == "PE" and (
        (nb["bias"] == "CAUTION_BULLISH" and gctx.get("tone") == "GLOBAL RISK-ON")
        or votes >= 3
    ):
        return {
            "underlying": underlying,
            "status": "WAIT",
            "trend": trend_info["trend"],
            "pattern": trend_info["pattern"],
            "reason": "Bearish PA blocked by global risk-on — no PE until tape cools or PA reconfirms",
            "news_note": nb["note"],
            "global_note": gctx.get("tone"),
            "expiry": expiry.isoformat(),
            "spot": spot,
        }
    if bias == "WAIT":
        return {
            "underlying": underlying,
            "status": "WAIT",
            "trend": trend_info["trend"],
            "pattern": trend_info["pattern"],
            "reason": trend_info["reason"],
            "news_note": nb["note"],
            "global_note": gctx.get("tone"),
            "expiry": expiry.isoformat(),
            "spot": spot,
            "or_high": trend_info.get("or_high"),
            "or_low": trend_info.get("or_low"),
        }

    side = bias  # CE or PE
    prefer = "itm" if prefer_itm else "atm"
    if dte == 0:
        prefer = "atm"  # expiry day: stick to ATM
    strike = round_strike(spot, int(meta["strike_step"]), side, prefer=prefer)

    # Index levels — always ≥ 1:3 R:R (desk rule)
    min_rr = 3.0
    buf = float(meta["orb_buffer_pts"])
    risk = max(buf * 3.0, day_range * 0.15, 1.0)
    reward = risk * min_rr
    if side == "CE":
        entry_index = float(spot)
        stop_index = entry_index - risk
        target_index = entry_index + reward
    else:
        entry_index = float(spot)
        stop_index = entry_index + risk
        target_index = entry_index - reward

    prem = estimate_atm_premium(spot, day_range, dte)
    prem_stop = round(prem * 0.82, 1)  # ~18% premium risk (day-trade)
    prem_risk = max(prem - prem_stop, prem * 0.01)
    prem_tgt = round(prem + min_rr * prem_risk, 1)  # ≥ 1:3 on premium
    lots, used, size_note = size_lots(capital, prem, int(meta["lot_size"]), prem_stop, risk_pct)

    fallback = {
        "enabled": True,
        "trigger": (
            f"If index moves ~{meta['fallback_pts']} pts against {side} "
            f"OR event/spike news, and premium still above SL {prem_stop} → BUY opposite"
        ),
        "opposite_side": "PE" if side == "CE" else "CE",
        "opposite_strike": round_strike(spot, int(meta["strike_step"]), "PE" if side == "CE" else "CE", "atm"),
        "index_pts": meta["fallback_pts"],
        "hedge_lots": max(1, lots),
    }

    notify = [
        f"{underlying} {side} {strike} ENTRY zone near index {entry_index:.0f}",
        f"SL {stop_index:.0f} / TGT {target_index:.0f} · R:R 1:{int(min_rr)} · prem SL~{prem_stop} TGT~{prem_tgt}",
    ]
    if lots == 0:
        notify.append("Size blocked — raise capital or risk %")

    status = "SIGNAL" if lots >= 1 else "SIZE_BLOCKED"
    return OptionSignal(
        underlying=underlying,
        side=side,
        action="BUY",
        strike=strike,
        expiry=expiry.isoformat(),
        pattern=trend_info["pattern"],
        trend=trend_info["trend"],
        spot=round(spot, 2),
        entry_index=round(entry_index, 2),
        stop_index=round(stop_index, 2),
        target_index=round(target_index, 2),
        premium_entry=prem,
        premium_stop=prem_stop,
        premium_target=prem_tgt,
        lots=lots,
        capital_used=used,
        reason=f"{trend_info['reason']} · R:R 1:{int(min_rr)} (risk {risk:.0f} pts) · {size_note}",
        news_note=nb["note"],
        global_note=f"{gctx.get('tone')} (votes {gctx.get('risk_votes')})",
        flat_by="14:45 IST" if dte == 0 else "15:10 IST",
        status=status,
        fallback=fallback,
        notify=notify,
    )


def evaluate_fallback(
    underlying: str,
    active: dict[str, Any],
    spot: float,
    headlines: list[dict[str, str]] | None = None,
) -> dict[str, Any] | None:
    """
    Fallback machine: primary still open (premium SL not hit), but sudden adverse
    index move / event → opposite BUY to restrict wipeout.
    """
    if not active or active.get("underlying") != underlying:
        return None
    if active.get("fallback_fired"):
        return None
    meta = UNDERLYINGS[underlying]
    side = active.get("side")
    entry_spot = float(active.get("entry_spot") or active.get("spot") or spot)
    pts = float(meta["fallback_pts"])
    adverse = False
    if side == "CE" and spot <= entry_spot - pts:
        adverse = True
        why = f"Index dropped {entry_spot - spot:.0f} pts vs CE thesis (threshold {pts})"
    elif side == "PE" and spot >= entry_spot + pts:
        adverse = True
        why = f"Index spiked {spot - entry_spot:.0f} pts vs PE thesis (threshold {pts})"
    else:
        why = ""

    nb = news_bias(headlines or [])
    event = nb["bias"] in ("CAUTION_BEARISH", "CAUTION_BULLISH") and (
        (side == "CE" and nb["bias"] == "CAUTION_BEARISH")
        or (side == "PE" and nb["bias"] == "CAUTION_BULLISH")
    )
    if not adverse and not event:
        return None

    # Premium SL not hit — we only have estimate; if user marked sl_hit, skip
    if active.get("premium_sl_hit"):
        return None

    opp = "PE" if side == "CE" else "CE"
    strike = round_strike(spot, int(meta["strike_step"]), opp, "atm")
    return {
        "status": "FALLBACK_HEDGE",
        "underlying": underlying,
        "action": "BUY",
        "side": opp,
        "strike": strike,
        "lots": int(active.get("lots") or 1),
        "reason": why or "Event/news flip against primary while SL not hit",
        "news_note": nb["note"],
        "primary": f"{side} {active.get('strike')}",
        "notify": [
            f"FALLBACK: BUY {underlying} {opp} {strike} — hedge primary {side} {active.get('strike')}"
        ],
    }


def scan_all_options(
    *,
    capital: float | None = None,
    risk_pct: float = 1.0,
    prefer_itm: bool = False,
    quotes: dict[str, Any] | None = None,
    activate: str | None = None,
) -> dict[str, Any]:
    """Scan NIFTY / BANKNIFTY / SENSEX once; share global+news across three."""
    global_ctx = fetch_global_context()
    headlines = fetch_macro_news()
    signals: list[dict[str, Any]] = []
    waits: list[dict[str, Any]] = []
    for u in ("NIFTY", "BANKNIFTY", "SENSEX"):
        sig = build_primary_signal(
            u,
            capital=capital,
            risk_pct=risk_pct,
            prefer_itm=prefer_itm,
            quotes=quotes,
            global_ctx=global_ctx,
            headlines=headlines,
        )
        if isinstance(sig, OptionSignal):
            signals.append(sig.to_dict())
        else:
            waits.append(sig)

    state = load_options_state()
    fallbacks: list[dict[str, Any]] = []
    # Evaluate fallbacks for any active trades
    for u, act in list((state.get("active") or {}).items()):
        spot = _spot_from_quotes(u, quotes)
        if spot is None:
            meta = UNDERLYINGS[u]
            df = fetch_index_ohlc(meta["yahoo"], interval="5m", period="5d", last_session_only=True)
            if df is not None and not df.empty:
                spot = float(df.iloc[-1]["Close"])
        if spot is None:
            continue
        fb = evaluate_fallback(u, act, spot, headlines)
        if fb:
            fallbacks.append(fb)
            state["active"][u]["fallback_fired"] = True
            state["active"][u]["fallback"] = fb

    if activate and activate in UNDERLYINGS:
        # Mark chosen signal as active for fallback tracking
        chosen = next((s for s in signals if s["underlying"] == activate), None)
        if chosen and chosen.get("status") == "SIGNAL":
            state.setdefault("active", {})[activate] = {
                "underlying": activate,
                "side": chosen["side"],
                "strike": chosen["strike"],
                "expiry": chosen["expiry"],
                "entry_spot": chosen["spot"],
                "spot": chosen["spot"],
                "lots": chosen["lots"],
                "premium_entry": chosen["premium_entry"],
                "premium_stop": chosen["premium_stop"],
                "premium_sl_hit": False,
                "fallback_fired": False,
                "activated_at": _now_ist().isoformat(),
            }

    alerts: list[str] = []
    for s in signals:
        alerts.extend(s.get("notify") or [])
    for fb in fallbacks:
        alerts.extend(fb.get("notify") or [])

    # de-dupe alert fires in state
    fired = state.setdefault("alerts_fired", {})
    new_alerts = []
    for a in alerts:
        key = a[:120]
        if key not in fired:
            fired[key] = _now_ist().isoformat()
            new_alerts.append(a)

    save_options_state(state)
    return {
        "asof": _now_ist().isoformat(),
        "global": global_ctx,
        "news": headlines,
        "signals": signals,
        "waits": waits,
        "fallbacks": fallbacks,
        "new_alerts": new_alerts,
        "active": state.get("active") or {},
        "disclaimer": (
            "Rule-based options tooling only — not advice. "
            "Premiums are estimates unless refreshed from Kite option chain. "
            "Confirm lot size, expiry & liquidity on your broker."
        ),
    }
