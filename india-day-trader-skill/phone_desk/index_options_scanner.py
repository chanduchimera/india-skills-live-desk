"""Best-fit intraday scanner for Nifty / BankNifty / Sensex options.

Conclusion (what to use for index F&O — not screener.in equities):

1. ChartInk «BANKNIFTY AND NIFTY INTRADAY CALL OPTION SCREENER»
   https://chartink.com/screener/banknifty-and-nifty-intraday-call-option-screener
   Rules (3m): Close > Upper BB(20,2) AND Close > prior Close AND RSI(14) > 50
   → CE BUY bias on index (then pick ATM/ITM option).

2. Mirror for PE: Close < Lower BB(20,2) AND Close < prior AND RSI < 50
   → PE BUY bias.

3. ORB (09:15–09:30) break after 09:35 — desk golden rule for day trend.

4. India VIX regime:
   - VIX rising / high → prefer BUY options (long premium); avoid naked SELL.
   - VIX low + SIDEWAYS → only then consider premium SELL (defined risk).

5. Sensex weekly options: same PA rules on ^BSESN (ChartInk list is Nifty+BN;
   we add Sensex locally).

OI/PCR live needs Kite/Sensibull — optional later. This scanner is PA+VIX first.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

try:
    from charts import fetch_index_ohlc
    from options_engine import (
        UNDERLYINGS,
        estimate_atm_premium,
        fetch_global_context,
        identify_day_trend,
        next_weekly_expiry,
        round_strike,
        size_lots,
    )
except ImportError:
    from phone_desk.charts import fetch_index_ohlc
    from phone_desk.options_engine import (
        UNDERLYINGS,
        estimate_atm_premium,
        fetch_global_context,
        identify_day_trend,
        next_weekly_expiry,
        round_strike,
        size_lots,
    )

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
WL_PATH = TRADER / "index_options_scanner_wl.json"
SIGNAL_LOG = TRADER / "index_options_signal_log.json"  # append-only for backtest

CHARTINK_CE = "https://chartink.com/screener/banknifty-and-nifty-intraday-call-option-screener"

# Desk rule: never take a call unless planned reward ≥ 3× risk
MIN_RR = 3.0
# Early ORB window (IST) — after this, dual confirm required
ORB_WINDOW = (9, 35, 10, 45)  # start_h, start_m, end_h, end_m

SCAN_CATALOG = {
    "chartink_ce_pe": {
        "label": "ChartInk CE/PE momentum (best default)",
        "source": CHARTINK_CE,
        "why": (
            "ChartInk BB+RSI on 5m · only fires when R:R ≥ 1:3 and RSI band is clean."
        ),
    },
    "orb_trend": {
        "label": "ORB day-trend (desk golden rule)",
        "source": "local",
        "why": "ORB break + structure · R:R ≥ 1:3 · early window preferred; else wait.",
    },
    "combined": {
        "label": "Combined (ORB + ChartInk + VIX) — recommended",
        "source": CHARTINK_CE,
        "why": (
            "Wait for proper setup: dual confirm (ORB+ChartInk) after 10:45, "
            "RSI in band, global not fighting, levels locked at ≥ 1:3 R:R."
        ),
    },
}


def _rsi(series: pd.Series, period: int = 14) -> float | None:
    if series is None or len(series) < period + 2:
        return None
    delta = series.diff()
    gain = delta.clip(lower=0).rolling(period).mean()
    loss = (-delta.clip(upper=0)).rolling(period).mean()
    rs = gain / loss.replace(0, pd.NA)
    rsi = 100 - (100 / (1 + rs))
    val = rsi.iloc[-1]
    return float(val) if pd.notna(val) else None


def _bollinger(series: pd.Series, period: int = 20, num_std: float = 2.0) -> tuple[float | None, float | None, float | None]:
    if series is None or len(series) < period:
        return None, None, None
    mid = float(series.tail(period).mean())
    std = float(series.tail(period).std(ddof=0))
    return mid + num_std * std, mid, mid - num_std * std


def _india_vix() -> dict[str, Any]:
    import yfinance as yf

    try:
        h = yf.Ticker("^INDIAVIX").history(period="10d", interval="1d")
        if h is None or len(h) < 2:
            return {"last": None, "chg_pct": None, "regime": "UNKNOWN"}
        last = float(h["Close"].iloc[-1])
        prev = float(h["Close"].iloc[-2])
        chg = (last - prev) / prev * 100 if prev else 0.0
        if last >= 18 or chg >= 5:
            regime = "HIGH_VOL"  # prefer BUY premium
        elif last <= 12 and chg <= 0:
            regime = "LOW_VOL"  # range / sell premium possible
        else:
            regime = "MID_VOL"
        return {"last": round(last, 2), "chg_pct": round(chg, 2), "regime": regime}
    except Exception:
        return {"last": None, "chg_pct": None, "regime": "UNKNOWN"}


def chartink_momentum(df: pd.DataFrame) -> dict[str, Any]:
    """Port of ChartInk Nifty/BN CE screener (+ PE mirror) on 5m closes."""
    if df is None or len(df) < 25:
        return {"ce": False, "pe": False, "rsi": None, "detail": "need more bars"}
    close = df["Close"].astype(float)
    last = float(close.iloc[-1])
    prev = float(close.iloc[-2])
    upper, mid, lower = _bollinger(close)
    rsi = _rsi(close)
    ce = (
        upper is not None
        and rsi is not None
        and last > upper
        and last > prev
        and rsi > 50
    )
    pe = (
        lower is not None
        and rsi is not None
        and last < lower
        and last < prev
        and rsi < 50
    )
    return {
        "ce": ce,
        "pe": pe,
        "rsi": round(rsi, 1) if rsi is not None else None,
        "bb_upper": round(upper, 2) if upper else None,
        "bb_lower": round(lower, 2) if lower else None,
        "bb_mid": round(mid, 2) if mid else None,
        "detail": (
            f"RSI {rsi:.1f} · close {last:.0f} vs BB {lower:.0f}/{upper:.0f}"
            if rsi and upper and lower
            else "n/a"
        ),
    }


def _now_ist() -> datetime:
    return datetime.now(IST)


def _bar_time_ist(df: pd.DataFrame | None) -> str | None:
    """Timestamp of the last candle used for the signal (IST)."""
    if df is None or df.empty or "Date" not in df.columns:
        if df is not None and not df.empty and "Label" in df.columns:
            return f"{_now_ist().date().isoformat()} {df['Label'].iloc[-1]} IST"
        return None
    ts = df["Date"].iloc[-1]
    try:
        t = pd.Timestamp(ts)
        if t.tzinfo is None:
            t = t.tz_localize(IST)
        else:
            t = t.tz_convert(IST)
        return t.strftime("%Y-%m-%d %H:%M:%S IST")
    except Exception:
        return str(ts)


def _levels_1_to_3(spot: float, side: str, buf: float) -> tuple[float, float, float, float]:
    """Index entry/SL/TGT with reward ≥ MIN_RR × risk. Wider SL than old buf*2 noise stop."""
    risk = max(buf * 1.5, 1.0)  # tighter day-trade index stop
    reward = risk * MIN_RR
    if side == "CE":
        entry_i, stop_i, tgt_i = spot, spot - risk, spot + reward
    else:
        entry_i, stop_i, tgt_i = spot, spot + risk, spot - reward
    return entry_i, stop_i, tgt_i, risk


def _premium_1_to_3(
    prem: float,
    *,
    entry_index: float | None = None,
    stop_index: float | None = None,
    target_index: float | None = None,
) -> tuple[float, float]:
    """Premium SL/TGT from index structure when levels exist."""
    try:
        try:
            from index_strategy import premium_from_structure
        except ImportError:
            from phone_desk.index_strategy import premium_from_structure
        if entry_index is not None and stop_index is not None:
            prem_stop, prem_tgt, _ = premium_from_structure(
                prem,
                entry_index=float(entry_index),
                stop_index=float(stop_index),
                target_index=float(target_index) if target_index is not None else None,
                min_rr=MIN_RR,
            )
            return prem_stop, prem_tgt
    except Exception:
        pass
    # Soft fallback only
    prem_stop = round(prem * 0.88, 1)
    risk = max(prem - prem_stop, prem * 0.01)
    prem_tgt = round(prem + MIN_RR * risk, 1)
    return prem_stop, prem_tgt


def _in_orb_window(now: datetime | None = None) -> bool:
    now = now or _now_ist()
    start = now.replace(hour=ORB_WINDOW[0], minute=ORB_WINDOW[1], second=0, microsecond=0)
    end = now.replace(hour=ORB_WINDOW[2], minute=ORB_WINDOW[3], second=0, microsecond=0)
    return start <= now <= end


def proper_setup_gate(
    side: str,
    *,
    pattern: str,
    mom: dict[str, Any],
    trend: dict[str, Any],
    vix: dict[str, Any],
    gctx: dict[str, Any],
    mode: str,
    chartink_hit: bool,
    orb_hit: bool,
) -> tuple[bool, str]:
    """Return (ok, reason). If not ok → WAIT for proper setup."""
    rsi = mom.get("rsi")
    try:
        rsi_f = float(rsi) if rsi is not None else None
    except (TypeError, ValueError):
        rsi_f = None
    tone = str(gctx.get("tone") or "")
    votes = int(gctx.get("risk_votes") or 0)
    early = _in_orb_window()

    # RSI band — avoid chase / washout
    if side == "CE":
        if rsi_f is not None and not (50.0 <= rsi_f <= 68.0):
            return False, f"WAIT proper setup — CE needs RSI 50–68 (now {rsi_f:.1f})"
    elif side == "PE":
        if rsi_f is not None and not (32.0 < rsi_f <= 50.0):
            return False, f"WAIT proper setup — PE needs RSI 32–50 (now {rsi_f:.1f})"

    # Global fight
    if side == "CE" and (votes <= -3 or "RISK-OFF" in tone.upper()):
        return False, "WAIT — global RISK-OFF fighting CE"
    if side == "PE" and (votes >= 3 or "RISK-ON" in tone.upper()):
        return False, "WAIT — global RISK-ON fighting PE"

    # Dual confirm rules
    dual = bool(chartink_hit and orb_hit)
    mixed = "MIXED" in tone.upper()
    if mode == "combined":
        if mixed and not dual:
            return False, "WAIT proper setup — GLOBAL MIXED needs ORB + ChartInk together"
        if not early and not dual:
            return False, (
                "WAIT proper setup — after 10:45 IST need ORB + ChartInk dual confirm "
                f"(ORB={orb_hit}, ChartInk={chartink_hit})"
            )
        if early and not (orb_hit or chartink_hit):
            return False, "WAIT — no ORB or ChartInk trigger yet"
        if early and orb_hit and not chartink_hit and rsi_f is None:
            return False, "WAIT — early ORB needs RSI reading"
    elif mode == "orb_trend":
        if not early and not chartink_hit:
            # Pure ORB mode still blocks late weak ORB
            return False, "WAIT — late ORB-only skipped; prefer ChartInk confirm or early window"
        if not orb_hit:
            return False, "WAIT — no ORB/structure bias yet"
    elif mode == "chartink_ce_pe":
        if not chartink_hit:
            return False, "WAIT — ChartInk BB/RSI not triggered"

    # VIX: avoid long premium in dead tape unless dual
    if (vix or {}).get("regime") == "LOW_VOL" and not dual and side in ("CE", "PE"):
        return False, "WAIT — LOW_VOL; need dual confirm before BUY premium"

    return True, f"Proper setup · R:R≥1:{int(MIN_RR)} · {pattern}"


def build_option_idea(
    underlying: str,
    side: str,
    action: str,
    spot: float,
    pattern: str,
    reason: str,
    vix: dict[str, Any],
    global_tone: str,
    capital: float | None = None,
    bar_time_ist: str | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta = UNDERLYINGS[underlying]
    expiry = next_weekly_expiry(underlying)
    strike = round_strike(spot, int(meta["strike_step"]), side, prefer="atm")
    day_range = float(meta["orb_buffer_pts"]) * 3
    dte = (expiry - _now_ist().date()).days if hasattr(expiry, "isoformat") else 1
    buf = float(meta["orb_buffer_pts"])
    entry_i, stop_i, tgt_i, risk_pts = _levels_1_to_3(spot, side if side in ("CE", "PE") else "CE", buf)
    prem = estimate_atm_premium(spot, day_range, max(0, dte))
    prem_stop, prem_tgt = _premium_1_to_3(
        prem, entry_index=entry_i, stop_index=stop_i, target_index=tgt_i
    )
    lots, used, size_note = size_lots(capital, prem, int(meta["lot_size"]), prem_stop)
    rr = MIN_RR

    now = _now_ist()
    signal_ts_ist = now.strftime("%Y-%m-%d %H:%M:%S IST")
    signal_ts_utc = now.astimezone(timezone.utc).isoformat()
    # Unique id for backtest dedupe: day + underlying + side + action + minute bucket
    signal_id = (
        f"{now.strftime('%Y%m%d_%H%M')}_{underlying}_{action}_{side}_{strike}"
    )
    row = {
        "signal_id": signal_id,
        "timestamp_ist": signal_ts_ist,
        "timestamp_utc": signal_ts_utc,
        "bar_time_ist": bar_time_ist,  # candle that triggered the scan
        "day": now.strftime("%Y-%m-%d"),
        "underlying": underlying,
        "action": action,  # BUY or SELL
        "side": side,  # CE or PE
        "strike": strike,
        "expiry": expiry.isoformat() if hasattr(expiry, "isoformat") else str(expiry),
        "lot_size": meta["lot_size"],
        "lots": lots,
        "spot": round(spot, 2),
        "pattern": pattern,
        "reason": f"{reason} · R:R 1:{int(rr)} (risk {risk_pts:.0f} pts) · {size_note}",
        "premium_entry": prem,
        "premium_stop": prem_stop,
        "premium_target": prem_tgt,
        "entry_index": round(entry_i, 2),
        "stop_index": round(stop_i, 2),
        "target_index": round(tgt_i, 2),
        "risk_pts": round(risk_pts, 1),
        "reward_pts": round(risk_pts * rr, 1),
        "rr": rr,
        "min_rr": MIN_RR,
        "capital_used": used,
        "vix": vix,
        "vix_last": (vix or {}).get("last"),
        "vix_regime": (vix or {}).get("regime"),
        "global": global_tone,
        "fallback_side": "PE" if side == "CE" else "CE",
        "stage": "SIGNAL",
        "chartink": CHARTINK_CE,
        # Backtest outcome fields (filled later / manually / next scan)
        "outcome": None,
        "outcome_spot": None,
        "outcome_ts_ist": None,
        "pnl_pts_est": None,
    }
    if extra:
        row.update(extra)
    return row


def append_signal_log(ideas: list[dict[str, Any]]) -> int:
    """Append-only CE/PE signal log for backtesting (dedupe by signal_id)."""
    TRADER.mkdir(parents=True, exist_ok=True)
    data = {"signals": []}
    if SIGNAL_LOG.exists():
        try:
            data = json.loads(SIGNAL_LOG.read_text(encoding="utf-8"))
        except Exception:
            data = {"signals": []}
    existing = {s.get("signal_id") for s in (data.get("signals") or []) if s.get("signal_id")}
    added = 0
    for idea in ideas:
        sid = idea.get("signal_id")
        if not sid or sid in existing:
            continue
        # Flatten nested vix for CSV-friendly backtest rows
        flat = dict(idea)
        if isinstance(flat.get("vix"), dict):
            flat["vix_last"] = flat["vix"].get("last")
            flat["vix_regime"] = flat["vix"].get("regime")
            flat["vix_chg_pct"] = flat["vix"].get("chg_pct")
        data.setdefault("signals", []).append(flat)
        existing.add(sid)
        added += 1
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    data["count"] = len(data.get("signals") or [])
    # keep last 2000 signals
    data["signals"] = (data.get("signals") or [])[-2000:]
    SIGNAL_LOG.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return added


def load_signal_log(day: str | None = None) -> list[dict[str, Any]]:
    if not SIGNAL_LOG.exists():
        return []
    try:
        data = json.loads(SIGNAL_LOG.read_text(encoding="utf-8"))
    except Exception:
        return []
    rows = data.get("signals") or []
    if day:
        return [r for r in rows if r.get("day") == day]
    return rows


def mark_signal_outcomes(ideas_or_spots: dict[str, float] | None = None) -> int:
    """
    Light backtest helper: for open log rows today, compare current spot vs entry.
    ideas_or_spots: {underlying: spot} optional; else skip.
    """
    if not ideas_or_spots or not SIGNAL_LOG.exists():
        return 0
    data = json.loads(SIGNAL_LOG.read_text(encoding="utf-8"))
    now = _now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
    updated = 0
    for s in data.get("signals") or []:
        if s.get("outcome"):
            continue
        u = s.get("underlying")
        spot_now = ideas_or_spots.get(u) if ideas_or_spots else None
        if spot_now is None or s.get("spot") is None:
            continue
        entry = float(s["spot"])
        side = s.get("side")
        action = s.get("action")
        move = float(spot_now) - entry
        # For BUY CE: up is good; BUY PE: down is good; SELL flips
        if action == "BUY" and side == "CE":
            pnl = move
        elif action == "BUY" and side == "PE":
            pnl = -move
        elif action == "SELL":
            pnl = -abs(move)  # adverse either way rough
        else:
            pnl = move
        tgt = float(s["target_index"]) if s.get("target_index") is not None else None
        stop = float(s["stop_index"]) if s.get("stop_index") is not None else None
        outcome = None
        if side == "CE" and action == "BUY":
            if tgt is not None and float(spot_now) >= tgt:
                outcome = "HIT_TGT"
            elif stop is not None and float(spot_now) <= stop:
                outcome = "HIT_SL"
        elif side == "PE" and action == "BUY":
            if tgt is not None and float(spot_now) <= tgt:
                outcome = "HIT_TGT"
            elif stop is not None and float(spot_now) >= stop:
                outcome = "HIT_SL"
        # Do not freeze OPEN — leave outcome null so later scans can re-check
        if outcome is None:
            s["pnl_pts_est"] = round(pnl, 2)
            s["outcome_spot"] = round(float(spot_now), 2)
            continue
        s["outcome"] = outcome
        s["outcome_spot"] = round(float(spot_now), 2)
        s["outcome_ts_ist"] = now
        s["pnl_pts_est"] = round(pnl, 2)
        updated += 1
    SIGNAL_LOG.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return updated


def scan_index_options(
    mode: str = "combined",
    capital: float | None = None,
) -> dict[str, Any]:
    if mode not in SCAN_CATALOG:
        mode = "combined"
    vix = _india_vix()
    gctx = fetch_global_context()
    ideas: list[dict[str, Any]] = []
    waits: list[dict[str, Any]] = []

    for u, meta in UNDERLYINGS.items():
        df = fetch_index_ohlc(meta["yahoo"], interval="5m", period="5d", last_session_only=True)
        if df is None or df.empty:
            waits.append({"underlying": u, "status": "NO_DATA", "reason": "No bars"})
            continue
        spot = float(df.iloc[-1]["Close"])
        # Prefer live Kite LTP when available (undelayed vs Yahoo close)
        try:
            from kite_feed import spot_from_kite
        except ImportError:
            from phone_desk.kite_feed import spot_from_kite
        kite_px = spot_from_kite(u)
        if kite_px:
            spot = float(kite_px)
        bar_ts = _bar_time_ist(df)
        trend = identify_day_trend(df, spot, float(meta["orb_buffer_pts"]))
        mom = chartink_momentum(df)

        chartink_ce = False
        chartink_pe = False
        orb_ce = False
        orb_pe = False
        pattern = ""
        reason = ""

        if mode in ("chartink_ce_pe", "combined"):
            if mom["ce"]:
                chartink_ce = True
                pattern = "CHARTINK_BB_RSI_CE"
                reason = f"ChartInk CE rules: {mom['detail']}"
            if mom["pe"]:
                chartink_pe = True
                pattern = "CHARTINK_BB_RSI_PE" if not chartink_ce else pattern
                reason = (reason + " · " if reason else "") + f"ChartInk PE rules: {mom['detail']}"

        if mode in ("orb_trend", "combined"):
            if trend["bias"] == "CE":
                orb_ce = True
                pattern = pattern or trend["pattern"]
                reason = (reason + " · " if reason else "") + trend["reason"]
            elif trend["bias"] == "PE":
                orb_pe = True
                pattern = pattern or trend["pattern"]
                reason = (reason + " · " if reason else "") + trend["reason"]

        # Candidate side from raw flags (conflict → wait)
        ce_raw = chartink_ce or orb_ce
        pe_raw = chartink_pe or orb_pe
        if mode == "chartink_ce_pe":
            ce_raw, pe_raw = chartink_ce, chartink_pe
        elif mode == "orb_trend":
            ce_raw, pe_raw = orb_ce, orb_pe

        def _wait(msg: str) -> None:
            waits.append(
                {
                    "underlying": u,
                    "status": "WAIT",
                    "spot": round(spot, 2),
                    "timestamp_ist": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
                    "reason": msg,
                    "trend": trend.get("trend"),
                    "pattern": trend.get("pattern") or pattern,
                    "mom": mom,
                    "vix": vix,
                    "min_rr": MIN_RR,
                }
            )

        # BUY ideas only after proper-setup gate + locked 1:3 levels
        if ce_raw and not pe_raw:
            ok, gate_reason = proper_setup_gate(
                "CE",
                pattern=pattern or trend.get("pattern") or "CE",
                mom=mom,
                trend=trend,
                vix=vix,
                gctx=gctx,
                mode=mode,
                chartink_hit=chartink_ce,
                orb_hit=orb_ce,
            )
            if ok:
                ideas.append(
                    build_option_idea(
                        u,
                        "CE",
                        "BUY",
                        spot,
                        pattern or "CE_MOMENTUM",
                        f"{reason} · {gate_reason}",
                        vix,
                        gctx.get("tone", ""),
                        capital,
                        bar_time_ist=bar_ts,
                        extra={
                            "trend": trend.get("trend"),
                            "rsi": mom.get("rsi"),
                            "setup": "PROPER",
                            "dual_confirm": bool(chartink_ce and orb_ce),
                        },
                    )
                )
            else:
                _wait(gate_reason)
        elif pe_raw and not ce_raw:
            ok, gate_reason = proper_setup_gate(
                "PE",
                pattern=pattern or trend.get("pattern") or "PE",
                mom=mom,
                trend=trend,
                vix=vix,
                gctx=gctx,
                mode=mode,
                chartink_hit=chartink_pe,
                orb_hit=orb_pe,
            )
            if ok:
                ideas.append(
                    build_option_idea(
                        u,
                        "PE",
                        "BUY",
                        spot,
                        pattern or "PE_MOMENTUM",
                        f"{reason} · {gate_reason}",
                        vix,
                        gctx.get("tone", ""),
                        capital,
                        bar_time_ist=bar_ts,
                        extra={
                            "trend": trend.get("trend"),
                            "rsi": mom.get("rsi"),
                            "setup": "PROPER",
                            "dual_confirm": bool(chartink_pe and orb_pe),
                        },
                    )
                )
            else:
                _wait(gate_reason)
        elif ce_raw and pe_raw:
            _wait("Both CE and PE flags — conflict, skip (wait proper one-side setup)")
        else:
            # No directional BUY — do NOT auto-fire premium SELL (user wants 1:3 setups only)
            _wait(
                trend.get("reason")
                or "No CE/PE setup — waiting for proper ORB+ChartInk with R:R ≥ 1:3"
            )

    # Soft outcome mark on prior signals using latest spots
    spots_now = {i["underlying"]: float(i["spot"]) for i in ideas if i.get("spot") is not None}
    for w in waits:
        if w.get("underlying") and w.get("spot") is not None:
            spots_now.setdefault(w["underlying"], float(w["spot"]))
    try:
        mark_signal_outcomes(spots_now)
    except Exception:
        pass

    added = append_signal_log(ideas)
    paper_execs: list[dict[str, Any]] = []
    try:
        from paper_trading import execute_ideas as paper_execute_ideas
        from paper_trading import mark_positions as paper_mark_positions

        paper_execs = paper_execute_ideas(ideas, only_new=True)
        paper_mark_positions(spots_now)
    except ImportError:
        try:
            from phone_desk.paper_trading import execute_ideas as paper_execute_ideas
            from phone_desk.paper_trading import mark_positions as paper_mark_positions

            paper_execs = paper_execute_ideas(ideas, only_new=True)
            paper_mark_positions(spots_now)
        except Exception:
            paper_execs = []
    except Exception:
        paper_execs = []

    payload = {
        "mode": mode,
        "label": SCAN_CATALOG[mode]["label"],
        "source": SCAN_CATALOG[mode]["source"],
        "why": SCAN_CATALOG[mode]["why"],
        "asof": datetime.now(timezone.utc).isoformat(),
        "asof_ist": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
        "vix": vix,
        "global": gctx,
        "ideas": ideas,
        "waits": waits,
        "signals_logged": added,
        "paper_executions": [
            {
                "ok": e.get("ok"),
                "signal_id": (e.get("order") or {}).get("signal_id"),
                "order_id": (e.get("order") or {}).get("order_id"),
                "platform": (e.get("order") or {}).get("platform"),
                "error": e.get("error"),
            }
            for e in (paper_execs or [])
        ],
        "best_external": {
            "name": "ChartInk Nifty+BankNifty CE intraday",
            "url": CHARTINK_CE,
            "rules": "3m Close>Upper BB(20,2) + Close>prev + RSI>50 → CE buy bias",
            "pe_mirror": "Close<Lower BB + Close<prev + RSI<50 → PE buy bias",
        },
        "min_rr": MIN_RR,
        "setup_rule": (
            f"Trade only proper setups with R:R ≥ 1:{int(MIN_RR)}. "
            "After 10:45 IST require ORB+ChartInk dual confirm; RSI in band; no global fight."
        ),
        "disclaimer": (
            "Index options tooling only — not advice. Signals fire only on proper setup "
            f"with locked R:R ≥ 1:{int(MIN_RR)}. Logged to index_options_signal_log.json."
        ),
    }
    save_index_options_wl(payload)
    return payload


def save_index_options_wl(payload: dict[str, Any]) -> None:
    TRADER.mkdir(parents=True, exist_ok=True)
    items = []
    for idea in payload.get("ideas") or []:
        items.append({**idea, "saved_at": payload.get("asof"), "saved_at_ist": payload.get("asof_ist")})
    data = {
        "created_by": "index_options_scanner",
        "mode": payload.get("mode"),
        "label": payload.get("label"),
        "source": payload.get("source"),
        "vix": payload.get("vix"),
        "updated_at": payload.get("asof"),
        "updated_at_ist": payload.get("asof_ist"),
        "count": len(items),
        "items": items,
        "waits": payload.get("waits") or [],
        "best_external": payload.get("best_external"),
        "signals_logged": payload.get("signals_logged"),
    }
    WL_PATH.write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_index_options_wl() -> dict[str, Any]:
    if not WL_PATH.exists():
        return {"items": [], "count": 0}
    try:
        return json.loads(WL_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {"items": [], "count": 0}
