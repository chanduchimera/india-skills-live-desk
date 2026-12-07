"""Index options strategy engine — Regime + CPR + VWAP + OR + OI workflow.

Research-first stack (not every indicator at once):
  1) Pre-market intelligence
  2) Market regime (bullish / bearish / sideways)
  3) Intraday S/R (CPR, PDH/PDL, OR, VWAP, pivots, OI levels)
  4) Day strategy (trend breakout-retest · range rejection · unclear → no trade)
  5) Options strike confirmation (ATM/nearby, liquidity proxies)
  6) Trade call ticket (entry / SL / T1-T2-T3 · ≥1:3 R:R · evidence)

OI confirmation uses Kite option-chain cache when present; otherwise marked PENDING.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

try:
    from charts import fetch_index_ohlc
    from kite_feed import INDEX_FEED, spot_from_kite
    from options_engine import (
        UNDERLYINGS,
        estimate_atm_premium,
        fetch_global_context,
        fetch_macro_news,
        next_weekly_expiry,
        news_bias,
        round_strike,
    )
except ImportError:
    from phone_desk.charts import fetch_index_ohlc
    from phone_desk.kite_feed import INDEX_FEED, spot_from_kite
    from phone_desk.options_engine import (
        UNDERLYINGS,
        estimate_atm_premium,
        fetch_global_context,
        fetch_macro_news,
        next_weekly_expiry,
        news_bias,
        round_strike,
    )

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
OUT = TRADER / "index_strategy.json"
OI_CACHE = TRADER / "kite_cache" / "option_chain.json"
MIN_RR = 3.0
# ATM-ish option delta for mapping index pts → premium ₹
ATM_DELTA = 0.45


def _now_ist() -> datetime:
    return datetime.now(IST)


def _f(x: Any) -> float | None:
    try:
        if x is None:
            return None
        return float(x)
    except (TypeError, ValueError):
        return None


def collect_structure_levels(
    *,
    cpr: dict[str, Any],
    orb: dict[str, Any],
    vwap: dict[str, Any],
    prev: dict[str, Any] | None = None,
) -> dict[str, list[tuple[str, float]]]:
    """Nearby support (demand) / supply (resistance) from CPR · OR · VWAP · PDH/PDL · pivots."""
    supports: list[tuple[str, float]] = []
    supplies: list[tuple[str, float]] = []

    def add(bucket: list[tuple[str, float]], name: str, val: Any) -> None:
        v = _f(val)
        if v is None:
            return
        bucket.append((name, v))

    add(supports, "CPR_BC", cpr.get("bc"))
    add(supports, "CPR_PIVOT", cpr.get("pivot"))
    add(supports, "S1", cpr.get("s1"))
    add(supports, "S2", cpr.get("s2"))
    add(supports, "OR_LOW", orb.get("low"))
    add(supports, "OR_MID", orb.get("mid"))
    add(supports, "PDL", (prev or {}).get("low") or cpr.get("pdl"))

    add(supplies, "CPR_TC", cpr.get("tc"))
    add(supplies, "CPR_PIVOT", cpr.get("pivot"))
    add(supplies, "R1", cpr.get("r1"))
    add(supplies, "R2", cpr.get("r2"))
    add(supplies, "OR_HIGH", orb.get("high"))
    add(supplies, "OR_MID", orb.get("mid"))
    add(supplies, "PDH", (prev or {}).get("high") or cpr.get("pdh"))

    vw = _f(vwap.get("vwap"))
    if vw is not None:
        supports.append(("VWAP", vw))
        supplies.append(("VWAP", vw))

    return {"supports": supports, "supplies": supplies}


def pick_structure_stop(
    *,
    side: str,
    entry: float,
    pattern: str,
    cpr: dict[str, Any],
    orb: dict[str, Any],
    vwap: dict[str, Any],
    prev: dict[str, Any] | None,
    buf: float,
) -> tuple[float, str, list[str]]:
    """Nearest pattern-aware support (CE) / supply (PE); SL just beyond that level."""
    levels = collect_structure_levels(cpr=cpr, orb=orb, vwap=vwap, prev=prev)
    play = (pattern or "").upper()
    pad = max(buf * 0.35, 2.0)  # small air beyond structure
    notes: list[str] = []

    if side == "CE":
        # Prefer demand under entry — pattern bias
        preferred = []
        if "BREAKOUT" in play or "RETEST" in play:
            preferred = ["OR_MID", "OR_LOW", "CPR_PIVOT", "CPR_BC", "VWAP"]
        elif "RANGE" in play or "REJECTION" in play:
            preferred = ["CPR_BC", "S1", "OR_LOW", "PDL", "VWAP"]
        else:
            preferred = ["VWAP", "OR_MID", "CPR_PIVOT", "CPR_BC", "S1"]

        below = [(n, v) for n, v in levels["supports"] if v < entry - pad * 0.25]
        # Rank: preferred names first, then nearest to entry
        def rank_sup(item: tuple[str, float]) -> tuple[int, float]:
            n, v = item
            pref_i = preferred.index(n) if n in preferred else 99
            return (pref_i, entry - v)

        below.sort(key=rank_sup)
        if below:
            name, lvl = below[0]
            stop = lvl - pad
            notes.append(f"CE SL beyond demand {name}={lvl:.0f} (−{pad:.0f} pad)")
        else:
            stop = entry - max(buf * 1.5, pad * 3)
            notes.append("CE SL fallback — no clear demand below; used OR buffer")
        # Cap / floor width
        if entry - stop < buf:
            stop = entry - buf
            notes.append(f"widened to min {buf:.0f} pts")
        if entry - stop > buf * 3.0:
            stop = entry - buf * 3.0
            notes.append(f"capped SL width at {buf * 3:.0f} pts")
        label = notes[0] if notes else "CE structure SL"
        if len(notes) > 1:
            label = f"{notes[0]} · {notes[-1]}"
        return stop, label, notes

    # PE — stop above nearest supply
    preferred = []
    if "BREAKOUT" in play or "RETEST" in play:
        preferred = ["OR_MID", "OR_HIGH", "CPR_PIVOT", "CPR_TC", "VWAP"]
    elif "RANGE" in play or "REJECTION" in play:
        preferred = ["CPR_TC", "R1", "OR_HIGH", "PDH", "VWAP"]
    else:
        preferred = ["VWAP", "OR_MID", "CPR_PIVOT", "CPR_TC", "R1"]

    above = [(n, v) for n, v in levels["supplies"] if v > entry + pad * 0.25]

    def rank_res(item: tuple[str, float]) -> tuple[int, float]:
        n, v = item
        pref_i = preferred.index(n) if n in preferred else 99
        return (pref_i, v - entry)

    above.sort(key=rank_res)
    if above:
        name, lvl = above[0]
        stop = lvl + pad
        notes.append(f"PE SL beyond supply {name}={lvl:.0f} (+{pad:.0f} pad)")
    else:
        stop = entry + max(buf * 1.5, pad * 3)
        notes.append("PE SL fallback — no clear supply above; used OR buffer")
    if stop - entry < buf:
        stop = entry + buf
        notes.append(f"widened to min {buf:.0f} pts")
    if stop - entry > buf * 3.0:
        stop = entry + buf * 3.0
        notes.append(f"capped SL width at {buf * 3:.0f} pts")
    label = notes[0] if notes else "PE structure SL"
    if len(notes) > 1:
        label = f"{notes[0]} · {notes[-1]}"
    return stop, label, notes


def pick_structure_targets(
    *,
    side: str,
    entry: float,
    stop: float,
    cpr: dict[str, Any],
    orb: dict[str, Any],
    vwap: dict[str, Any],
    prev: dict[str, Any] | None,
    min_rr: float = MIN_RR,
) -> tuple[float, float, float]:
    """T1/T2/T3 toward next supply (CE) or demand (PE); T3 ≥ min_rr × risk."""
    levels = collect_structure_levels(cpr=cpr, orb=orb, vwap=vwap, prev=prev)
    risk = abs(entry - stop)
    min_t3_dist = risk * min_rr

    if side == "CE":
        above = sorted(
            [(n, v) for n, v in levels["supplies"] if v > entry + 1],
            key=lambda x: x[1],
        )
        t1 = above[0][1] if above else entry + risk
        t2 = above[1][1] if len(above) > 1 else entry + risk * 2
        t3 = above[2][1] if len(above) > 2 else entry + min_t3_dist
        t3 = max(t3, entry + min_t3_dist)
        if t2 <= t1:
            t2 = max(t1 + risk * 0.5, entry + risk * 2)
        return t1, t2, t3

    below = sorted(
        [(n, v) for n, v in levels["supports"] if v < entry - 1],
        key=lambda x: -x[1],
    )
    t1 = below[0][1] if below else entry - risk
    t2 = below[1][1] if len(below) > 1 else entry - risk * 2
    t3 = below[2][1] if len(below) > 2 else entry - min_t3_dist
    t3 = min(t3, entry - min_t3_dist)
    if t2 >= t1:
        t2 = min(t1 - risk * 0.5, entry - risk * 2)
    return t1, t2, t3


def premium_from_structure(
    prem_entry: float,
    *,
    entry_index: float,
    stop_index: float,
    target_index: float | None = None,
    min_rr: float = MIN_RR,
    delta: float = ATM_DELTA,
) -> tuple[float, float, dict[str, Any]]:
    """Map index structure risk → option premium SL/TGT (not a flat %)."""
    prem = float(prem_entry)
    idx_risk = abs(float(entry_index) - float(stop_index))
    # Structure-implied premium risk via delta; soft floor/ceiling so noise / gaps don't break it
    struct_risk = idx_risk * float(delta)
    prem_risk = max(prem * 0.06, struct_risk)  # at least ~6% of premium
    prem_risk = min(prem_risk, prem * 0.28)  # never >28% of premium
    prem_stop = round(max(0.05, prem - prem_risk), 2)
    # Target: prefer structure reward mapped by delta, but enforce ≥ min_rr
    if target_index is not None:
        idx_reward = abs(float(target_index) - float(entry_index))
        prem_tgt_struct = prem + idx_reward * float(delta)
    else:
        prem_tgt_struct = prem + min_rr * prem_risk
    prem_tgt_rr = prem + min_rr * prem_risk
    prem_tgt = round(max(prem_tgt_struct, prem_tgt_rr), 2)
    meta = {
        "index_risk_pts": round(idx_risk, 1),
        "delta_used": delta,
        "premium_risk": round(prem_risk, 2),
        "method": "structure_sr",
    }
    return prem_stop, prem_tgt, meta


def _session_slice(df: pd.DataFrame) -> pd.DataFrame:
    if df is None or df.empty:
        return pd.DataFrame()
    work = df.copy()
    if "Date" not in work.columns:
        return pd.DataFrame()
    work["Date"] = pd.to_datetime(work["Date"])
    if getattr(work["Date"].dt, "tz", None) is None:
        work["Date"] = work["Date"].dt.tz_localize(IST)
    else:
        work["Date"] = work["Date"].dt.tz_convert(IST)
    last_day = work["Date"].dt.date.max()
    return work[work["Date"].dt.date == last_day].copy().reset_index(drop=True)


def _prev_day_ohlc(df: pd.DataFrame) -> dict[str, float] | None:
    """Previous completed session OHLC from multi-day 5m (or daily) bars."""
    if df is None or df.empty or "Date" not in df.columns:
        return None
    work = df.copy()
    work["Date"] = pd.to_datetime(work["Date"])
    if getattr(work["Date"].dt, "tz", None) is None:
        work["Date"] = work["Date"].dt.tz_localize(IST)
    else:
        work["Date"] = work["Date"].dt.tz_convert(IST)
    work["day"] = work["Date"].dt.date
    days = sorted(work["day"].unique())
    if len(days) < 2:
        # only one session in frame — use that as "prev" proxy carefully
        d0 = days[-1]
        g = work[work["day"] == d0]
        return {
            "date": str(d0),
            "open": float(g.iloc[0]["Open"]),
            "high": float(g["High"].max()),
            "low": float(g["Low"].min()),
            "close": float(g.iloc[-1]["Close"]),
            "proxy": True,
        }
    d_prev = days[-2]
    g = work[work["day"] == d_prev]
    return {
        "date": str(d_prev),
        "open": float(g.iloc[0]["Open"]),
        "high": float(g["High"].max()),
        "low": float(g["Low"].min()),
        "close": float(g.iloc[-1]["Close"]),
        "proxy": False,
    }


def calc_cpr(high: float, low: float, close: float) -> dict[str, float]:
    """Central Pivot Range: Pivot, TC, BC + classic R1/S1."""
    pivot = (high + low + close) / 3.0
    bc = (high + low) / 2.0
    tc = (pivot - bc) + pivot
    # ensure TC >= BC
    top, bot = max(tc, bc), min(tc, bc)
    width = top - bot
    mid = (high + low) / 2.0
    # narrow CPR heuristic: width < 0.2% of close → trending day bias
    width_pct = (width / close * 100) if close else 0
    r1 = 2 * pivot - low
    s1 = 2 * pivot - high
    r2 = pivot + (high - low)
    s2 = pivot - (high - low)
    return {
        "pivot": round(pivot, 2),
        "tc": round(top, 2),
        "bc": round(bot, 2),
        "width": round(width, 2),
        "width_pct": round(width_pct, 3),
        "narrow": width_pct < 0.20,
        "wide": width_pct > 0.45,
        "r1": round(r1, 2),
        "s1": round(s1, 2),
        "r2": round(r2, 2),
        "s2": round(s2, 2),
        "pdh": round(high, 2),
        "pdl": round(low, 2),
        "pdc": round(close, 2),
        "mid": round(mid, 2),
    }


def calc_opening_range(session: pd.DataFrame, minutes: int = 15) -> dict[str, Any]:
    """09:15–09:30 OR (default 15m)."""
    if session is None or session.empty:
        return {"ready": False, "high": None, "low": None, "mid": None}
    t0 = session["Date"].iloc[0]
    # OR window from first bar
    end = t0 + timedelta(minutes=minutes)
    orb = session[session["Date"] <= end]
    if orb.empty:
        orb = session.head(3)
    hi = float(orb["High"].max())
    lo = float(orb["Low"].min())
    return {
        "ready": True,
        "high": round(hi, 2),
        "low": round(lo, 2),
        "mid": round((hi + lo) / 2, 2),
        "bars": len(orb),
        "from_ist": t0.strftime("%H:%M"),
        "to_ist": end.strftime("%H:%M"),
    }


def calc_vwap(session: pd.DataFrame) -> dict[str, Any]:
    """Intraday VWAP. Index volume often 0 on Kite — use equal-weight typical price cummean."""
    if session is None or session.empty:
        return {"vwap": None, "method": None}
    tp = (session["High"] + session["Low"] + session["Close"]) / 3.0
    vol = session["Volume"] if "Volume" in session.columns else pd.Series(0, index=session.index)
    if float(vol.fillna(0).sum()) > 0:
        vwap = float((tp * vol).cumsum().iloc[-1] / vol.cumsum().iloc[-1])
        method = "volume_weighted"
    else:
        vwap = float(tp.expanding().mean().iloc[-1])
        method = "typical_cummean"  # no volume on index
    return {"vwap": round(vwap, 2), "method": method}


def _india_vix() -> dict[str, Any]:
    import yfinance as yf

    try:
        h = yf.Ticker("^INDIAVIX").history(period="5d", interval="1d")
        if h is None or h.empty:
            return {"last": None, "chg_pct": None, "regime": "UNKNOWN"}
        last = float(h["Close"].iloc[-1])
        prev = float(h["Close"].iloc[-2]) if len(h) > 1 else last
        chg = (last - prev) / prev * 100 if prev else 0
        if last >= 18 or chg >= 8:
            regime = "HIGH_VOL"
        elif last <= 12:
            regime = "LOW_VOL"
        else:
            regime = "MID_VOL"
        return {"last": round(last, 2), "chg_pct": round(chg, 2), "regime": regime}
    except Exception:
        return {"last": None, "chg_pct": None, "regime": "UNKNOWN"}


def _gift_nifty() -> dict[str, Any]:
    """Best-effort overnight Nifty proxy (GIFT/Yahoo). Soft-fail — never block strategy."""
    import logging

    import yfinance as yf

    logging.getLogger("yfinance").setLevel(logging.CRITICAL)
    for sym in ("^NSEI",):  # spot proxy until GIFT symbol is wired via Kite/broker
        try:
            h = yf.Ticker(sym).history(period="5d", interval="1d")
            if h is None or len(h) < 2:
                continue
            last = float(h["Close"].iloc[-1])
            prev = float(h["Close"].iloc[-2])
            chg = (last - prev) / prev * 100 if prev else 0
            return {
                "symbol": sym,
                "last": round(last, 2),
                "chg_pct": round(chg, 2),
                "note": "Using Nifty close proxy until GIFT Nifty Kite symbol is mapped",
            }
        except Exception:
            continue
    return {"symbol": None, "last": None, "chg_pct": None, "note": "GIFT Nifty feed unavailable"}


def load_oi_cache(underlying: str) -> dict[str, Any]:
    if not OI_CACHE.exists():
        return {"status": "PENDING", "note": "No Kite option-chain cache — sync OI later"}
    try:
        raw = json.loads(OI_CACHE.read_text(encoding="utf-8"))
    except Exception:
        return {"status": "PENDING", "note": "OI cache unreadable"}
    # expect {underlying: {strikes: [...], spot, expiry, updated_at}}
    block = (raw.get("data") or raw).get(underlying.upper()) if isinstance(raw, dict) else None
    if not block:
        return {"status": "PENDING", "note": f"No OI block for {underlying}", "raw_keys": list((raw or {}).keys())[:8]}
    return {"status": "OK", **block}


def classify_regime(
    *,
    spot: float,
    prev: dict[str, float],
    cpr: dict[str, Any],
    orb: dict[str, Any],
    vwap: dict[str, Any],
    global_tone: str,
    vix: dict[str, Any],
    session: pd.DataFrame,
) -> dict[str, Any]:
    """Bullish / bearish / sideways from overnight + open + structure."""
    votes = 0
    evidence: list[str] = []
    pdc = float(prev["close"])
    gap_pct = (spot - pdc) / pdc * 100 if pdc else 0
    if gap_pct > 0.25:
        votes += 1
        evidence.append(f"Gap up {gap_pct:.2f}% vs PDC {pdc:.0f}")
    elif gap_pct < -0.25:
        votes -= 1
        evidence.append(f"Gap down {gap_pct:.2f}% vs PDC {pdc:.0f}")

    # CPR location
    if spot > cpr["tc"]:
        votes += 1
        evidence.append(f"Price above CPR TC {cpr['tc']}")
    elif spot < cpr["bc"]:
        votes -= 1
        evidence.append(f"Price below CPR BC {cpr['bc']}")
    else:
        evidence.append(f"Price inside CPR ({cpr['bc']}–{cpr['tc']})")

    # OR break
    if orb.get("ready"):
        if spot > float(orb["high"]):
            votes += 1
            evidence.append(f"Above OR high {orb['high']}")
        elif spot < float(orb["low"]):
            votes -= 1
            evidence.append(f"Below OR low {orb['low']}")
        else:
            evidence.append("Inside opening range")

    # VWAP
    if vwap.get("vwap"):
        if spot > float(vwap["vwap"]):
            votes += 1
            evidence.append(f"Above VWAP {vwap['vwap']}")
        else:
            votes -= 1
            evidence.append(f"Below VWAP {vwap['vwap']}")

    # PD structure
    if spot > float(prev["high"]):
        votes += 1
        evidence.append(f"Above PDH {prev['high']:.0f}")
    elif spot < float(prev["low"]):
        votes -= 1
        evidence.append(f"Below PDL {prev['low']:.0f}")

    # HTF proxy: last 2 session closes direction
    if not session.empty and len(session) >= 6:
        early = float(session.iloc[min(5, len(session) - 1)]["Close"])
        late = float(session.iloc[-1]["Close"])
        if late > early * 1.001:
            votes += 1
            evidence.append("Intraday higher from early session")
        elif late < early * 0.999:
            votes -= 1
            evidence.append("Intraday lower from early session")

    tone = (global_tone or "").upper()
    if "RISK-ON" in tone:
        votes += 1
        evidence.append("Global RISK-ON")
    elif "RISK-OFF" in tone:
        votes -= 1
        evidence.append("Global RISK-OFF")

    if vix.get("regime") == "HIGH_VOL":
        evidence.append(f"India VIX {vix.get('last')} HIGH_VOL — size down / wider levels")

    if votes >= 2:
        regime = "BULLISH"
        bias = "CE"
    elif votes <= -2:
        regime = "BEARISH"
        bias = "PE"
    else:
        regime = "SIDEWAYS"
        bias = "WAIT"

    # Narrow CPR + directional votes → trend day; wide CPR → range
    if cpr.get("narrow") and regime != "SIDEWAYS":
        day_type = "TREND"
    elif cpr.get("wide") or regime == "SIDEWAYS":
        day_type = "RANGE" if regime == "SIDEWAYS" else "TREND"
    else:
        day_type = "UNCLEAR" if abs(votes) < 2 else "TREND"

    if day_type == "UNCLEAR" or (regime == "SIDEWAYS" and not orb.get("ready")):
        playbook = "NO_TRADE"
    elif day_type == "TREND" and bias == "CE":
        playbook = "BREAKOUT_RETEST_CE"
    elif day_type == "TREND" and bias == "PE":
        playbook = "BREAKOUT_RETEST_PE"
    elif day_type == "RANGE":
        playbook = "REJECTION_REVERSAL"
    else:
        playbook = "NO_TRADE"

    return {
        "regime": regime,
        "bias": bias,
        "day_type": day_type,
        "playbook": playbook,
        "votes": votes,
        "gap_pct": round(gap_pct, 3),
        "evidence": evidence,
    }


def select_day_strategy(regime_info: dict[str, Any], cpr: dict[str, Any], orb: dict[str, Any]) -> dict[str, Any]:
    pb = regime_info["playbook"]
    if pb == "NO_TRADE":
        return {
            "name": "NO TRADE",
            "why": "Unclear regime / mixed votes — protect capital; wait for clean OR break + CPR side.",
            "rules": [
                "Do not force CE/PE",
                "Reassess after OR completes and price accepts above TC or below BC",
            ],
        }
    if pb.endswith("CE"):
        return {
            "name": "Trend day — CE breakout & retest",
            "why": "Bullish regime + structure supports upside follow-through.",
            "rules": [
                f"Prefer break & hold above OR high {orb.get('high')} / CPR TC {cpr.get('tc')}",
                "Enter on retest hold (not first spike)",
                "Invalidation: reclaim fail back inside OR / below VWAP",
                f"Targets: R1 {cpr.get('r1')} → PDH/R2 {cpr.get('r2')}",
            ],
        }
    if pb.endswith("PE"):
        return {
            "name": "Trend day — PE breakout & retest",
            "why": "Bearish regime + structure supports downside follow-through.",
            "rules": [
                f"Prefer break & hold below OR low {orb.get('low')} / CPR BC {cpr.get('bc')}",
                "Enter on retest reject",
                "Invalidation: reclaim back above OR / VWAP",
                f"Targets: S1 {cpr.get('s1')} → PDL/S2 {cpr.get('s2')}",
            ],
        }
    return {
        "name": "Sideways — rejection / reversal at confirmed levels",
        "why": "Range regime — fade extremes only at CPR / OR / PDH-PDL with confirmation.",
        "rules": [
            f"Sell CE strength into CPR TC/R1 only with rejection wick (or buy PE)",
            f"Sell PE weakness into CPR BC/S1 only with rejection (or buy CE)",
            "Skip mid-CPR chop",
            "Require candle rejection + VWAP disagreement before entry",
        ],
    }


def confirm_strike(
    underlying: str,
    bias: str,
    spot: float,
    oi: dict[str, Any],
) -> dict[str, Any]:
    meta = UNDERLYINGS[underlying]
    side = "CE" if bias == "CE" else ("PE" if bias == "PE" else None)
    if not side:
        return {"status": "WAIT", "reason": "No directional bias for strike pick"}
    expiry = next_weekly_expiry(underlying)
    atm = round_strike(spot, int(meta["strike_step"]), side, prefer="atm")
    step = int(meta["strike_step"])
    nearby = [atm - step, atm, atm + step] if side == "CE" else [atm + step, atm, atm - step]
    nearby = sorted(set(int(x) for x in nearby))

    oi_note = oi.get("note") or oi.get("status")
    liq_ok = oi.get("status") == "OK"
    # Soft liquidity score from cache if strikes present
    evidence = [f"ATM {atm}{side} · expiry {expiry}", f"Nearby strikes {nearby}"]
    if liq_ok:
        evidence.append("OI cache present — prefer strike with rising OI + tight spread")
    else:
        evidence.append(f"OI {oi_note} — confirm on Kite/Sensibull before size-up")

    return {
        "status": "CANDIDATE" if bias in ("CE", "PE") else "WAIT",
        "side": side,
        "atm": atm,
        "nearby": nearby,
        "expiry": expiry.isoformat() if hasattr(expiry, "isoformat") else str(expiry),
        "lot_size": meta["lot_size"],
        "lots": 1,
        "qty": meta["lot_size"],
        "oi_status": oi.get("status"),
        "evidence": evidence,
        "checks": {
            "price_action": "Confirm option candle follows index direction",
            "volume": "Prefer rising option volume on break",
            "oi_change": "PENDING" if not liq_ok else "Use cached OI change",
            "liquidity": "Check bid-ask spread < ~1% premium",
            "premium": "Avoid chasing extended premium; enter on retest",
        },
    }


def build_trade_call(
    underlying: str,
    *,
    spot: float,
    regime_info: dict[str, Any],
    cpr: dict[str, Any],
    orb: dict[str, Any],
    vwap: dict[str, Any],
    strike: dict[str, Any],
    day_strategy: dict[str, Any],
    prev: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    if regime_info.get("playbook") == "NO_TRADE" or strike.get("status") == "WAIT":
        return None
    side = strike["side"]
    meta = UNDERLYINGS[underlying]
    buf = float(meta["orb_buffer_pts"])
    play = str(regime_info.get("playbook") or "")

    # Pattern entry: breakout-retest at OR/CPR edge; else spot
    if side == "CE":
        entry = float(orb.get("high") or cpr.get("tc") or spot)
        if spot > entry:
            entry = spot
    else:
        entry = float(orb.get("low") or cpr.get("bc") or spot)
        if spot < entry:
            entry = spot

    stop, stop_label, stop_notes = pick_structure_stop(
        side=side,
        entry=entry,
        pattern=play,
        cpr=cpr,
        orb=orb,
        vwap=vwap,
        prev=prev,
        buf=buf,
    )
    t1, t2, t3 = pick_structure_targets(
        side=side,
        entry=entry,
        stop=stop,
        cpr=cpr,
        orb=orb,
        vwap=vwap,
        prev=prev,
        min_rr=MIN_RR,
    )

    risk_pts = abs(entry - stop)
    reward_pts = abs(t3 - entry)
    rr = reward_pts / risk_pts if risk_pts else 0
    if rr < MIN_RR - 0.05:
        if side == "CE":
            t3 = entry + risk_pts * MIN_RR
        else:
            t3 = entry - risk_pts * MIN_RR
        reward_pts = abs(t3 - entry)
        rr = MIN_RR

    now = _now_ist()
    try:
        exp_d = datetime.strptime(str(strike["expiry"])[:10], "%Y-%m-%d").date()
        dte = max(0, (exp_d - now.date()).days)
    except Exception:
        dte = 1
    day_range = max(risk_pts * 2.0, float(meta.get("orb_buffer_pts") or 20) * 3)
    prem = float(estimate_atm_premium(spot, day_range, dte))
    prem_stop, prem_tgt, prem_meta = premium_from_structure(
        prem,
        entry_index=entry,
        stop_index=stop,
        target_index=t3,
        min_rr=MIN_RR,
    )
    sr = collect_structure_levels(cpr=cpr, orb=orb, vwap=vwap, prev=prev)
    reasoning = [
        f"Regime {regime_info['regime']} · playbook {play}",
        f"Strategy: {day_strategy.get('name')}",
        f"OPTION {side} {strike['atm']} · exp {strike['expiry']}",
        f"Structure SL: {stop_label}",
        *stop_notes[:2],
        f"Demand near: {', '.join(f'{n}={v:.0f}' for n,v in sorted(sr['supports'], key=lambda x: -x[1])[:4])}",
        f"Supply near: {', '.join(f'{n}={v:.0f}' for n,v in sorted(sr['supplies'], key=lambda x: x[1])[:4])}",
        f"Premium from structure (Δ≈{prem_meta['delta_used']}): risk ₹{prem_meta['premium_risk']} on {prem_meta['index_risk_pts']} idx pts",
        *regime_info.get("evidence", [])[:3],
        f"R:R 1:{rr:.1f} (index risk {risk_pts:.0f} → T3 {reward_pts:.0f} pts)",
    ]
    return {
        "signal_id": f"{now.strftime('%Y%m%d_%H%M')}_{underlying}_BUY_{side}_{strike['atm']}_STRAT",
        "timestamp_ist": now.strftime("%Y-%m-%d %H:%M:%S IST"),
        "underlying": underlying,
        "action": "BUY",
        "side": side,
        "instrument_type": "OPTION",
        "strike": strike["atm"],
        "expiry": strike["expiry"],
        "lots": 1,
        "lot_size": strike["lot_size"],
        "qty": strike["qty"],
        "spot": round(spot, 2),
        "premium_entry": prem,
        "premium_stop": prem_stop,
        "premium_target": prem_tgt,
        "premium_source": "structure_sr",
        "stop_structure": stop_label,
        "entry_index": round(entry, 2),
        "stop_index": round(stop, 2),
        "target_1": round(t1, 2),
        "target_2": round(t2, 2),
        "target_3": round(t3, 2),
        "target_index": round(t3, 2),
        "risk_pts": round(risk_pts, 1),
        "reward_pts": round(reward_pts, 1),
        "rr": round(rr, 2),
        "min_rr": MIN_RR,
        "pattern": play,
        "strategy": day_strategy.get("name"),
        "structure": {
            "supports": [{"name": n, "level": v} for n, v in sr["supports"]],
            "supplies": [{"name": n, "level": v} for n, v in sr["supplies"]],
            "stop_notes": stop_notes,
            "premium_meta": prem_meta,
        },
        "reasoning": reasoning,
        "invalidation": stop_label,
    }


def analyze_underlying(underlying: str, global_ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    meta = UNDERLYINGS[underlying]
    # Multi-day 5m for prev day + session
    df = fetch_index_ohlc(meta["yahoo"], interval="5m", period="5d", last_session_only=False)
    session = _session_slice(df) if df is not None else pd.DataFrame()
    prev = _prev_day_ohlc(df) if df is not None else None
    if not prev:
        return {
            "underlying": underlying,
            "status": "NO_DATA",
            "reason": "Need prior session bars for CPR / regime",
        }

    spot = spot_from_kite(underlying)
    if spot is None:
        if session is not None and not session.empty:
            spot = float(session.iloc[-1]["Close"])
        else:
            spot = float(prev["close"])

    cpr = calc_cpr(float(prev["high"]), float(prev["low"]), float(prev["close"]))
    orb = calc_opening_range(session)
    vwap = calc_vwap(session)
    gctx = global_ctx or fetch_global_context()
    vix = _india_vix()
    regime_info = classify_regime(
        spot=float(spot),
        prev=prev,
        cpr=cpr,
        orb=orb,
        vwap=vwap,
        global_tone=gctx.get("tone", ""),
        vix=vix,
        session=session,
    )
    day_strategy = select_day_strategy(regime_info, cpr, orb)
    oi = load_oi_cache(underlying)
    strike = confirm_strike(underlying, regime_info["bias"], float(spot), oi)
    call = build_trade_call(
        underlying,
        spot=float(spot),
        regime_info=regime_info,
        cpr=cpr,
        orb=orb,
        vwap=vwap,
        strike=strike,
        day_strategy=day_strategy,
        prev=prev,
    )

    levels = {
        "PDH": cpr["pdh"],
        "PDL": cpr["pdl"],
        "PDC": cpr["pdc"],
        "CPR_TC": cpr["tc"],
        "CPR_PIVOT": cpr["pivot"],
        "CPR_BC": cpr["bc"],
        "OR_HIGH": orb.get("high"),
        "OR_LOW": orb.get("low"),
        "VWAP": vwap.get("vwap"),
        "R1": cpr["r1"],
        "S1": cpr["s1"],
        "R2": cpr["r2"],
        "S2": cpr["s2"],
    }

    return {
        "underlying": underlying,
        "status": "OK",
        "spot": round(float(spot), 2),
        "prev_day": prev,
        "cpr": cpr,
        "opening_range": orb,
        "vwap": vwap,
        "levels": levels,
        "regime": regime_info,
        "day_strategy": day_strategy,
        "strike": strike,
        "trade_call": call,
        "oi": {"status": oi.get("status"), "note": oi.get("note")},
        "vix": vix,
    }


def build_premarket_intelligence() -> dict[str, Any]:
    gctx = fetch_global_context()
    news = fetch_macro_news()
    nb = news_bias(news)
    vix = _india_vix()
    gift = _gift_nifty()
    # pull key rows
    wanted = ("USD/INR", "Brent", "crude", "Nikkei", "Hang Seng", "ES", "Nasdaq", "Gold")
    markets = []
    for row in gctx.get("markets") or []:
        name = row.get("name") or ""
        if any(w.lower() in name.lower() for w in ("USD", "VIX", "Nikkei", "Hang", "ES", "Nasdaq", "Dow", "crude", "Brent", "Gold")):
            markets.append(row)
    return {
        "asof_ist": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
        "global_tone": gctx.get("tone"),
        "risk_votes": gctx.get("risk_votes"),
        "markets": markets or gctx.get("markets") or [],
        "gift_nifty": gift,
        "india_vix": vix,
        "news_bias": nb,
        "headlines": news[:8],
        "checklist": [
            "Previous-day OHLC → CPR",
            "GIFT Nifty / overnight futures vs PDC",
            "US + Asia risk tone",
            "USD/INR + crude impulse",
            "India VIX regime",
            "Macro / sector event risk",
        ],
    }


def run_index_strategy(underlyings: list[str] | None = None) -> dict[str, Any]:
    underlyings = underlyings or ["NIFTY", "BANKNIFTY", "SENSEX"]
    pre = build_premarket_intelligence()
    gctx = fetch_global_context()
    ideas = []
    boards = []
    for u in underlyings:
        try:
            board = analyze_underlying(u, global_ctx=gctx)
        except Exception as e:
            board = {"underlying": u, "status": "ERROR", "reason": str(e)}
        boards.append(board)
        call = board.get("trade_call")
        if call and call.get("side") in ("CE", "PE") and str(call.get("action") or "").upper() == "BUY":
            ideas.append(call)

    # Enrich CE/PE with MegaBull live LTP so UI entry/SL/TGT match the broker
    try:
        try:
            from megabull_client import enrich_idea_live
            from paper_trading import execute_ideas as paper_execute_ideas
            from paper_trading import load_config as paper_load_config
            from paper_trading import mark_positions as paper_mark_positions
        except ImportError:
            from phone_desk.megabull_client import enrich_idea_live
            from phone_desk.paper_trading import execute_ideas as paper_execute_ideas
            from phone_desk.paper_trading import load_config as paper_load_config
            from phone_desk.paper_trading import mark_positions as paper_mark_positions

        _pcfg = paper_load_config()
        _key = (_pcfg.get("api_key") or "").strip()
        _base = (_pcfg.get("base_url") or "https://api.megabull.in").rstrip("/")
        if _key and ideas:
            ideas = [enrich_idea_live(_key, i, base_url=_base, min_rr=MIN_RR) for i in ideas]
            # Keep board trade_call pointers in sync
            by_u = {i.get("underlying"): i for i in ideas}
            for b in boards:
                u = b.get("underlying")
                if u in by_u and b.get("trade_call"):
                    b["trade_call"] = by_u[u]
    except Exception:
        pass

    # Auto 1-lot CE/PE on MegaBull (trade.megabull.in/positions) when enabled
    paper_execs: list[dict[str, Any]] = []
    spots_now = {
        b["underlying"]: float(b["spot"])
        for b in boards
        if b.get("underlying") and b.get("spot") is not None
    }
    try:
        try:
            from paper_trading import execute_ideas as paper_execute_ideas
            from paper_trading import mark_positions as paper_mark_positions
        except ImportError:
            from phone_desk.paper_trading import execute_ideas as paper_execute_ideas
            from phone_desk.paper_trading import mark_positions as paper_mark_positions

        paper_execs = paper_execute_ideas(ideas, only_new=True)
        # After fills, overwrite ideas with broker fill entry/SL/TGT for UI
        for e in paper_execs or []:
            if not e.get("ok"):
                continue
            order = e.get("order") or {}
            sid = order.get("signal_id")
            for i in ideas:
                if i.get("signal_id") != sid:
                    continue
                if order.get("fill_premium") is not None:
                    i["premium_entry"] = order.get("fill_premium")
                if order.get("premium_stop") is not None:
                    i["premium_stop"] = order.get("premium_stop")
                if order.get("premium_target") is not None:
                    i["premium_target"] = order.get("premium_target")
                if order.get("symbol"):
                    i["trading_symbol"] = order.get("symbol")
                if order.get("expiry"):
                    i["expiry"] = order.get("expiry")
                i["premium_source"] = "megabull_fill"
                i["filled"] = True
        for b in boards:
            tc = b.get("trade_call")
            if not tc:
                continue
            for i in ideas:
                if i.get("signal_id") == tc.get("signal_id"):
                    b["trade_call"] = i
                    break
        paper_mark_positions(spots_now)
    except Exception as exc:
        paper_execs = [{"ok": False, "error": f"MegaBull auto-exec failed: {exc}"}]

    payload = {
        "asof": datetime.now(timezone.utc).isoformat(),
        "asof_ist": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
        "stack": "Regime + CPR + VWAP + Opening Range + OI confirmation",
        "min_rr": MIN_RR,
        "premarket": pre,
        "boards": boards,
        "ideas": ideas,
        "paper_executions": [
            {
                "ok": e.get("ok"),
                "signal_id": (e.get("order") or {}).get("signal_id") or e.get("signal_id"),
                "order_id": (e.get("order") or {}).get("order_id"),
                "broker_order_id": (e.get("order") or {}).get("broker_order_id"),
                "symbol": (e.get("order") or {}).get("symbol"),
                "side": (e.get("order") or {}).get("side"),
                "strike": (e.get("order") or {}).get("strike"),
                "fill_premium": (e.get("order") or {}).get("fill_premium"),
                "premium_stop": (e.get("order") or {}).get("premium_stop"),
                "premium_target": (e.get("order") or {}).get("premium_target"),
                "expiry": (e.get("order") or {}).get("expiry"),
                "platform": (e.get("order") or {}).get("platform"),
                "error": e.get("error") or ((e.get("push") or {}).get("error")),
            }
            for e in (paper_execs or [])
        ],
        "workflow": [
            "1 Pre-market intelligence",
            "2 Market regime classification",
            "3 Intraday S/R (CPR, PDH/PDL, OR, VWAP, pivots, OI)",
            "4 Select day strategy",
            "5 Options strike confirmation",
            "6 Generate CE/PE trade call (≥1:3) → MegaBull 1-lot auto",
        ],
        "disclaimer": (
            "CE/PE option calls only (not spot/futures). Auto-sent to MegaBull paper when enabled. "
            "OI confirmation requires Kite chain sync. Always verify live premium/spread."
        ),
    }
    TRADER.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return payload


def load_index_strategy() -> dict[str, Any]:
    if not OUT.exists():
        return {}
    try:
        return json.loads(OUT.read_text(encoding="utf-8"))
    except Exception:
        return {}
