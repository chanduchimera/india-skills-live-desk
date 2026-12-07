"""Postmortem for logged index-option calls — why HIT_SL / HIT_TGT / still open.

Uses 5m bar path after signal time (first touch of stop vs target) and builds
actionable lessons so you can tighten the scanner rules.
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
    from options_engine import UNDERLYINGS
except ImportError:
    from phone_desk.charts import fetch_index_ohlc
    from phone_desk.options_engine import UNDERLYINGS

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
SIGNAL_LOG = TRADER / "index_options_signal_log.json"

# Mid-session ORB false-break window (IST hours)
NOISE_HOURS = (11, 14)  # 11:00–14:00 choppy for late ORB


def _parse_ist(ts: str | None) -> datetime | None:
    if not ts:
        return None
    s = str(ts).replace(" IST", "").strip()
    for fmt in (
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%Y-%m-%dT%H:%M:%S%z",
        "%Y-%m-%dT%H:%M:%S.%f%z",
    ):
        try:
            dt = datetime.strptime(s.replace("+00:00", "+0000"), fmt) if "%z" in fmt else datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                return dt.replace(tzinfo=IST)
            return dt.astimezone(IST)
        except ValueError:
            continue
    try:
        dt = datetime.fromisoformat(str(ts).replace(" IST", "").replace("Z", "+00:00"))
        if dt.tzinfo is None:
            return dt.replace(tzinfo=IST)
        return dt.astimezone(IST)
    except Exception:
        return None


def load_signals(day: str | None = None) -> list[dict[str, Any]]:
    if not SIGNAL_LOG.exists():
        return []
    try:
        data = json.loads(SIGNAL_LOG.read_text(encoding="utf-8"))
    except Exception:
        return []
    rows = list(data.get("signals") or [])
    if day:
        rows = [r for r in rows if r.get("day") == day]
    return rows


def _save_signals(rows: list[dict[str, Any]]) -> None:
    TRADER.mkdir(parents=True, exist_ok=True)
    payload = {
        "signals": rows[-2000:],
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "count": len(rows[-2000:]),
    }
    SIGNAL_LOG.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _sl_tgt_width(sig: dict[str, Any]) -> tuple[float | None, float | None]:
    entry = sig.get("entry_index") if sig.get("entry_index") is not None else sig.get("spot")
    stop = sig.get("stop_index")
    tgt = sig.get("target_index")
    if entry is None or stop is None:
        return None, None
    sl_w = abs(float(stop) - float(entry))
    tgt_w = abs(float(tgt) - float(entry)) if tgt is not None else None
    return sl_w, tgt_w


def resolve_outcome_from_bars(sig: dict[str, Any], df: pd.DataFrame | None = None) -> dict[str, Any]:
    """Walk 5m bars after signal; first touch of SL or TGT wins."""
    u = sig.get("underlying")
    meta = UNDERLYINGS.get(u or "")
    if not meta:
        return {"outcome": sig.get("outcome") or "OPEN", "method": "unknown_underlying"}

    if df is None:
        df = fetch_index_ohlc(meta["yahoo"], interval="5m", period="5d", last_session_only=False)
    if df is None or df.empty:
        return {"outcome": sig.get("outcome") or "OPEN", "method": "no_bars"}

    t0 = _parse_ist(sig.get("bar_time_ist") or sig.get("timestamp_ist"))
    entry = float(sig.get("entry_index") if sig.get("entry_index") is not None else sig.get("spot") or 0)
    stop = float(sig["stop_index"]) if sig.get("stop_index") is not None else None
    tgt = float(sig["target_index"]) if sig.get("target_index") is not None else None
    side = sig.get("side")
    action = sig.get("action") or "BUY"

    # charts.fetch_index_ohlc returns Date column (IST), not a DatetimeIndex
    work = df.copy()
    if "Date" in work.columns:
        work["_ts"] = pd.to_datetime(work["Date"], utc=False)
        try:
            if getattr(work["_ts"].dt, "tz", None) is None:
                work["_ts"] = work["_ts"].dt.tz_localize(IST)
            else:
                work["_ts"] = work["_ts"].dt.tz_convert(IST)
        except Exception:
            work["_ts"] = pd.to_datetime(work["Date"]).dt.tz_localize(IST, ambiguous="infer")
    else:
        work["_ts"] = pd.to_datetime(work.index)
        try:
            if getattr(work["_ts"].dt, "tz", None) is None:
                work["_ts"] = work["_ts"].dt.tz_localize(IST)
            else:
                work["_ts"] = work["_ts"].dt.tz_convert(IST)
        except Exception:
            pass

    after = work
    if t0 is not None:
        after = work[work["_ts"] >= t0]
    if after.empty:
        after = work.tail(12)

    outcome = "OPEN"
    hit_ts = None
    hit_spot = None
    path_high = float(after["High"].max()) if not after.empty else entry
    path_low = float(after["Low"].min()) if not after.empty else entry
    bars_to_outcome = None

    for i, (_, row) in enumerate(after.iterrows()):
        hi = float(row["High"])
        lo = float(row["Low"])
        cl = float(row["Close"])
        ts = row["_ts"]
        if action == "BUY" and side == "PE":
            # Adverse first if both in same bar
            if stop is not None and hi >= stop:
                outcome, hit_ts, hit_spot, bars_to_outcome = "HIT_SL", ts, hi, i + 1
                break
            if tgt is not None and lo <= tgt:
                outcome, hit_ts, hit_spot, bars_to_outcome = "HIT_TGT", ts, lo, i + 1
                break
        elif action == "BUY" and side == "CE":
            if stop is not None and lo <= stop:
                outcome, hit_ts, hit_spot, bars_to_outcome = "HIT_SL", ts, lo, i + 1
                break
            if tgt is not None and hi >= tgt:
                outcome, hit_ts, hit_spot, bars_to_outcome = "HIT_TGT", ts, hi, i + 1
                break
        elif action == "SELL":
            buf = float(meta.get("orb_buffer_pts") or 20) * 3
            if abs(cl - entry) >= buf:
                outcome = "HIT_SL"
                hit_ts, hit_spot, bars_to_outcome = ts, cl, i + 1
                break
        else:
            break

    # PnL in index points (directional for BUY)
    last_close = float(after.iloc[-1]["Close"]) if not after.empty else entry
    if action == "BUY" and side == "CE":
        pnl = (hit_spot if hit_spot is not None else last_close) - entry
    elif action == "BUY" and side == "PE":
        pnl = entry - (hit_spot if hit_spot is not None else last_close)
    else:
        pnl = -(abs((hit_spot if hit_spot is not None else last_close) - entry))

    hit_ts_s = None
    if hit_ts is not None:
        try:
            hit_ts_s = pd.Timestamp(hit_ts).tz_convert(IST).strftime("%Y-%m-%d %H:%M:%S IST")
        except Exception:
            hit_ts_s = str(hit_ts)

    return {
        "outcome": outcome,
        "outcome_spot": round(float(hit_spot if hit_spot is not None else after.iloc[-1]["Close"]), 2)
        if not after.empty
        else None,
        "outcome_ts_ist": hit_ts_s
        or datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
        "pnl_pts_est": round(float(pnl), 2),
        "bars_to_outcome": bars_to_outcome,
        "path_high": round(path_high, 2),
        "path_low": round(path_low, 2),
        "method": "5m_path",
    }


def refresh_log_outcomes(day: str | None = None, force: bool = False) -> int:
    """Re-resolve outcomes from bars and write back into signal log."""
    if not SIGNAL_LOG.exists():
        return 0
    data = json.loads(SIGNAL_LOG.read_text(encoding="utf-8"))
    rows = data.get("signals") or []
    cache: dict[str, pd.DataFrame] = {}
    updated = 0
    for s in rows:
        if day and s.get("day") != day:
            # Still ensure analysis exists for filtered-out rows when writing full file
            if not s.get("analysis"):
                s["analysis"] = explain_call(s)
            continue
        u = s.get("underlying")
        meta = UNDERLYINGS.get(u or "")
        closed = s.get("outcome") in ("HIT_SL", "HIT_TGT")
        if closed and not force and s.get("analysis") and s.get("path_high") is not None:
            continue
        if meta:
            if u not in cache:
                cache[u] = fetch_index_ohlc(
                    meta["yahoo"], interval="5m", period="5d", last_session_only=False
                )
            res = resolve_outcome_from_bars(s, cache[u])
            # Prefer path resolution; keep prior closed outcome if path still OPEN
            if res.get("outcome") and res["outcome"] != "OPEN":
                s["outcome"] = res["outcome"]
                s["outcome_spot"] = res.get("outcome_spot")
                s["outcome_ts_ist"] = res.get("outcome_ts_ist")
                s["pnl_pts_est"] = res.get("pnl_pts_est")
                s["bars_to_outcome"] = res.get("bars_to_outcome")
            elif not closed:
                s["pnl_pts_est"] = res.get("pnl_pts_est")
                if s.get("outcome") == "OPEN":
                    s["outcome"] = None
            s["path_high"] = res.get("path_high")
            s["path_low"] = res.get("path_low")
            updated += 1
        s["analysis"] = explain_call(s)
    data["signals"] = rows
    data["updated_at"] = datetime.now(timezone.utc).isoformat()
    SIGNAL_LOG.write_text(json.dumps(data, indent=2), encoding="utf-8")
    return updated


def explain_call(sig: dict[str, Any]) -> dict[str, Any]:
    """Structured why failed / why succeeded + lessons."""
    u = sig.get("underlying") or "?"
    side = sig.get("side") or "?"
    action = sig.get("action") or "BUY"
    pattern = sig.get("pattern") or "—"
    outcome = sig.get("outcome") or "OPEN"
    entry = float(sig.get("entry_index") if sig.get("entry_index") is not None else sig.get("spot") or 0)
    stop = float(sig["stop_index"]) if sig.get("stop_index") is not None else None
    tgt = float(sig["target_index"]) if sig.get("target_index") is not None else None
    sl_w, tgt_w = _sl_tgt_width(sig)
    meta = UNDERLYINGS.get(u) or {}
    buf = float(meta.get("orb_buffer_pts") or 15)
    rsi = sig.get("rsi")
    try:
        rsi_f = float(rsi) if rsi is not None else None
    except (TypeError, ValueError):
        rsi_f = None
    vix_regime = sig.get("vix_regime") or (sig.get("vix") or {}).get("regime")
    global_tone = sig.get("global") or ""
    t0 = _parse_ist(sig.get("timestamp_ist") or sig.get("bar_time_ist"))
    hour = t0.hour if t0 else None

    fail_reasons: list[str] = []
    win_reasons: list[str] = []
    lessons: list[str] = []
    risk_flags: list[str] = []

    # SL tightness
    if sl_w is not None:
        if sl_w <= buf * 2.5:
            risk_flags.append(
                f"Tight index SL ({sl_w:.0f} pts ≈ {buf}*2). Normal Nifty noise can stop you out."
            )
            if outcome == "HIT_SL":
                fail_reasons.append(
                    f"Stop only {sl_w:.0f} pts from entry — price tagged SL before thesis played out."
                )
                lessons.append(
                    f"Widen {u} index SL to ≥ {buf * 4:.0f} pts (or use OR mid reclaim), "
                    "or size smaller and keep premium % SL only."
                )

    # Time of day
    if hour is not None and NOISE_HOURS[0] <= hour < NOISE_HOURS[1]:
        risk_flags.append(f"Signal at {hour:02d}h IST — mid-session chop / late ORB noise window.")
        if outcome == "HIT_SL" and "ORB" in str(pattern).upper():
            fail_reasons.append(
                "ORB-style entry after 11:00 often is a false break / mean-reversion, not a fresh opening drive."
            )
            lessons.append("Restrict ORB_BREAKOUT_* entries to 09:35–10:45 IST; after that require ChartInk BB confirm.")

    # RSI extremes
    if action == "BUY" and side == "PE" and rsi_f is not None and rsi_f <= 35:
        risk_flags.append(f"RSI {rsi_f:.1f} oversold on PE buy — bounce / short-cover risk.")
        if outcome == "HIT_SL":
            fail_reasons.append(
                f"Bought PE into oversold RSI {rsi_f:.1f}; index bounced and hit SL above entry."
            )
            lessons.append("For PE buys require RSI 35–48 (momentum down, not washed-out). Skip PE if RSI < 32.")
    if action == "BUY" and side == "CE" and rsi_f is not None and rsi_f >= 70:
        risk_flags.append(f"RSI {rsi_f:.1f} overbought on CE buy — pullback risk.")
        if outcome == "HIT_SL":
            fail_reasons.append(f"Bought CE into overbought RSI {rsi_f:.1f}; pullback tagged SL.")
            lessons.append("For CE buys prefer RSI 52–68. Skip fresh CE if RSI > 72 without pause.")

    # Global conflict
    gt = str(global_tone).upper()
    if action == "BUY" and side == "PE" and "RISK-ON" in gt:
        risk_flags.append("Global RISK-ON while buying PE.")
        if outcome == "HIT_SL":
            fail_reasons.append("Global tape was RISK-ON — PE was fighting the broad bias.")
            lessons.append("Block PE when global tone is RISK-ON (already partly coded at ±3 votes — tighten).")
    if action == "BUY" and side == "CE" and "RISK-OFF" in gt:
        risk_flags.append("Global RISK-OFF while buying CE.")
        if outcome == "HIT_SL":
            fail_reasons.append("Global RISK-OFF fought the CE long.")
            lessons.append("Block CE on GLOBAL RISK-OFF.")
    if "MIXED" in gt and outcome == "HIT_SL":
        fail_reasons.append("Global MIXED — no external confirmation; pure local PA was enough to stop out.")
        lessons.append("When global is MIXED, demand both ORB + ChartInk agreement (combined mode only).")

    # VIX
    if vix_regime == "LOW_VOL" and action == "BUY" and outcome == "HIT_SL":
        fail_reasons.append("LOW_VOL regime — premium decay + small moves; long options struggle.")
        lessons.append("In LOW_VOL prefer premium-sell defined-risk or skip BUY unless strong ORB + BB.")
    if vix_regime in ("MID_VOL", "HIGH_VOL") and outcome == "HIT_TGT":
        win_reasons.append(f"VIX {vix_regime} supported option premium expansion / follow-through.")

    # Pattern quality
    if outcome == "HIT_TGT":
        win_reasons.append(f"Pattern {pattern} held: price reached target before stop.")
        if sl_w and tgt_w and tgt_w >= sl_w * 1.5:
            win_reasons.append(f"R:R ok ({tgt_w:.0f} tgt vs {sl_w:.0f} SL).")
        if hour is not None and 9 <= hour <= 10:
            win_reasons.append("Early-session timing (stronger ORB follow-through window).")
        if action == "BUY" and side == "CE" and rsi_f and 50 <= rsi_f <= 68:
            win_reasons.append(f"RSI {rsi_f:.1f} in healthy CE momentum band.")
        if action == "BUY" and side == "PE" and rsi_f and 32 < rsi_f <= 50:
            win_reasons.append(f"RSI {rsi_f:.1f} in healthy PE momentum band.")

    if outcome == "HIT_SL" and not fail_reasons:
        fail_reasons.append(
            f"Index moved against {action} {side} and tagged stop "
            f"({stop}) before target ({tgt})."
        )
        lessons.append("Review whether entry was late vs OR level and whether premium SL alone is enough.")

    if outcome == "OPEN":
        risk_flags.append("Still open / no SL or TGT touch on available 5m path yet.")

    # Specific narrative for the user's 25900 PE style
    if u == "NIFTY" and side == "PE" and action == "BUY" and outcome == "HIT_SL":
        if entry and stop and stop - entry <= 40:
            fail_reasons.insert(
                0,
                f"Nifty PE {sig.get('strike')}: entry {entry:.0f} → SL {stop:.0f} "
                f"(+{stop - entry:.0f}). Small reclaim of OR wiped the short-side thesis.",
            )

    summary = ""
    if outcome == "HIT_SL":
        summary = "FAILED — " + (fail_reasons[0] if fail_reasons else "stop hit.")
    elif outcome == "HIT_TGT":
        summary = "SUCCEEDED — " + (win_reasons[0] if win_reasons else "target hit.")
    else:
        summary = "OPEN — waiting for stop or target on path."

    return {
        "summary": summary,
        "outcome": outcome,
        "fail_reasons": fail_reasons,
        "win_reasons": win_reasons,
        "risk_flags": risk_flags,
        "lessons": lessons,
        "metrics": {
            "entry": entry,
            "stop": stop,
            "target": tgt,
            "sl_width": round(sl_w, 1) if sl_w is not None else None,
            "tgt_width": round(tgt_w, 1) if tgt_w is not None else None,
            "rr": round(tgt_w / sl_w, 2) if sl_w and tgt_w and sl_w > 0 else None,
            "rsi": rsi_f,
            "vix_regime": vix_regime,
            "global": global_tone,
            "hour_ist": hour,
            "pattern": pattern,
            "bars_to_outcome": sig.get("bars_to_outcome"),
            "pnl_pts_est": sig.get("pnl_pts_est"),
        },
    }


def strategy_tips(analyses: list[dict[str, Any]]) -> list[str]:
    """Aggregate unique lessons ranked by how often they appear."""
    counts: dict[str, int] = {}
    for a in analyses:
        for lesson in a.get("lessons") or []:
            counts[lesson] = counts.get(lesson, 0) + 1
    ranked = sorted(counts.items(), key=lambda x: (-x[1], x[0]))
    tips = [f"({n}×) {t}" if n > 1 else t for t, n in ranked]
    # Always add baseline desk rules if empty
    if not tips:
        tips = [
            "Log more CE/PE signals — tips appear after HIT_SL / HIT_TGT outcomes.",
            "Prefer combined mode (ORB + ChartInk) over ORB-only after 11:00.",
            "Nifty index SL of ~30 pts (buf*2) is tight — consider buf*4 or OR-mid reclaim.",
        ]
    return tips[:12]


def build_analysis_report(day: str | None = None, refresh: bool = True) -> dict[str, Any]:
    """Full report for the Call analysis tab."""
    if refresh:
        try:
            refresh_log_outcomes(day=day, force=False)
        except Exception:
            pass
    rows = load_signals(day=day)
    # Prefer BUY CE/PE; keep SELL but tag
    cards = []
    for s in reversed(rows):  # newest first
        analysis = s.get("analysis") or explain_call(s)
        cards.append(
            {
                "signal_id": s.get("signal_id"),
                "timestamp_ist": s.get("timestamp_ist"),
                "underlying": s.get("underlying"),
                "action": s.get("action"),
                "side": s.get("side"),
                "strike": s.get("strike"),
                "pattern": s.get("pattern"),
                "spot": s.get("spot"),
                "outcome": s.get("outcome") or analysis.get("outcome") or "OPEN",
                "pnl_pts_est": s.get("pnl_pts_est"),
                "analysis": analysis,
            }
        )

    wins = [c for c in cards if c["outcome"] == "HIT_TGT"]
    losses = [c for c in cards if c["outcome"] == "HIT_SL"]
    open_n = [c for c in cards if c["outcome"] not in ("HIT_TGT", "HIT_SL")]
    closed = len(wins) + len(losses)
    win_rate = round(100.0 * len(wins) / closed, 1) if closed else None
    avg_win = round(sum(float(c.get("pnl_pts_est") or 0) for c in wins) / len(wins), 1) if wins else None
    avg_loss = round(sum(float(c.get("pnl_pts_est") or 0) for c in losses) / len(losses), 1) if losses else None

    tips = strategy_tips([c["analysis"] for c in cards if c["outcome"] in ("HIT_SL", "HIT_TGT")])

    return {
        "day": day,
        "asof_ist": datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S IST"),
        "stats": {
            "total": len(cards),
            "wins": len(wins),
            "losses": len(losses),
            "open": len(open_n),
            "win_rate_pct": win_rate,
            "avg_win_pts": avg_win,
            "avg_loss_pts": avg_loss,
        },
        "tips": tips,
        "cards": cards,
    }
