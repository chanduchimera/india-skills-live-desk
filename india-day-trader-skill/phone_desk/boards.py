"""BUY / SELL boards - forming → entry → active → exit (no gap false exits)."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from orchestrator import _build_cards, _load_plans, _load_watch

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
QUOTES = TRADER / "live_quotes.json"
ALERTS = TRADER / "alert_state.json"
SELL_MANUAL = TRADER / "sell_watchlist.json"
ARMED = TRADER / "armed_positions.json"
CALL_HISTORY = TRADER / "call_history.json"
ORB_CACHE = TRADER / "orb_levels_today.json"

NEAR_PCT = 0.005  # 0.5% under entry = NEAR
GAP_PAST_TGT_PCT = 0.002  # already past target by 0.2% without entry → GAP SKIP


def load_quotes() -> dict[str, Any]:
    if not QUOTES.exists():
        return {"source": "none", "quotes": {}, "updated_at": None}
    return json.loads(QUOTES.read_text(encoding="utf-8"))


def save_quotes(payload: dict[str, Any]) -> None:
    TRADER.mkdir(parents=True, exist_ok=True)
    QUOTES.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _alert_state() -> dict:
    if ALERTS.exists():
        return json.loads(ALERTS.read_text(encoding="utf-8"))
    return {"fired": {}}


def _save_alert_state(state: dict) -> None:
    ALERTS.write_text(json.dumps(state, indent=2), encoding="utf-8")


def try_toast(title: str, body: str) -> None:
    try:
        from winotify import Notification

        Notification(app_id="India Trade Desk", title=title, msg=body, duration="long").show()
    except Exception:
        pass


def ltp_for(symbol: str, quotes: dict[str, Any] | None = None) -> float | None:
    q = (quotes or load_quotes()).get("quotes") or {}
    row = q.get(symbol) or q.get(f"NSE:{symbol}")
    if not row:
        return None
    px = row.get("last_price") or row.get("ltp") or row.get("price")
    try:
        return float(px)
    except (TypeError, ValueError):
        return None


def _now_ist() -> datetime:
    return datetime.now(IST)


def _today() -> str:
    return _now_ist().strftime("%Y-%m-%d")


def _load_json(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default


def _save_json(path: Path, data: Any) -> None:
    TRADER.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")


def load_armed() -> dict[str, Any]:
    data = _load_json(ARMED, {"positions": {}, "day": None})
    if data.get("day") != _today():
        return {"positions": {}, "day": _today()}
    return data


def save_armed(data: dict[str, Any]) -> None:
    data["day"] = _today()
    _save_json(ARMED, data)


def arm_position(symbol: str, card: dict[str, Any]) -> None:
    data = load_armed()
    entry = _f(card.get("entry_level"))
    stop = _f(card.get("stop"))
    target = _f(card.get("target"))
    if entry is not None:
        stop, target, _ = live_levels(entry, stop, target, card.get("orb"))
    data["positions"][symbol] = {
        "symbol": symbol,
        "armed_at": _now_ist().isoformat(),
        "entry": entry,
        "stop": stop,
        "target": target,
        "ltp_at_arm": card.get("ltp"),
        "segment": "ACTIVE",
    }
    save_armed(data)
    append_call_history(
        {
            "ts": _now_ist().isoformat(),
            "day": _today(),
            "kind": "ARMED",
            "symbol": symbol,
            "entry": card.get("entry_level"),
            "stop": card.get("stop"),
            "target": card.get("target"),
            "ltp": card.get("ltp"),
            "note": "User armed position for exit tracking",
        }
    )


def append_call_history(row: dict[str, Any]) -> None:
    hist = _load_json(CALL_HISTORY, {"calls": []})
    hist.setdefault("calls", []).append(row)
    # keep last 500
    hist["calls"] = hist["calls"][-500:]
    _save_json(CALL_HISTORY, hist)


def load_call_history(day: str | None = None) -> list[dict[str, Any]]:
    hist = _load_json(CALL_HISTORY, {"calls": []})
    calls = hist.get("calls") or []
    if day:
        return [c for c in calls if c.get("day") == day]
    return calls


def _orb_cache() -> dict[str, Any]:
    data = _load_json(ORB_CACHE, {"day": None, "levels": {}})
    if data.get("day") != _today():
        return {"day": _today(), "levels": {}}
    return data


def compute_orb_entry(symbol: str) -> dict[str, Any] | None:
    """Live ORB from today's 5m bars. Entry = OR high after 09:35 for long setups."""
    cache = _orb_cache()
    cached = (cache.get("levels") or {}).get(symbol)
    now = _now_ist()
    # Recompute every 2 min before 10:00, else use cache if present
    if cached and cached.get("or_high") is not None:
        age = 0
        try:
            age = (now - datetime.fromisoformat(cached["updated_at"])).total_seconds()
        except Exception:
            age = 999
        if now.hour >= 10 and age < 600:
            return cached
        if age < 90:
            return cached

    import yfinance as yf

    try:
        raw = yf.download(
            f"{symbol}.NS",
            period="1d",
            interval="5m",
            progress=False,
            auto_adjust=False,
            threads=False,
        )
    except Exception:
        return cached
    if raw is None or raw.empty:
        return cached
    if hasattr(raw.columns, "nlevels") and raw.columns.nlevels > 1:
        raw.columns = [c[0] for c in raw.columns]
    df = raw.copy()
    df = df.rename(columns=str.title)
    df = df.reset_index()
    ts = df.columns[0]
    df["Date"] = __import__("pandas").to_datetime(df[ts], utc=True).dt.tz_convert(IST)
    df["hm"] = df["Date"].dt.strftime("%H:%M")
    orb = df[df["hm"].between("09:15", "09:30")]
    if orb.empty:
        out = {
            "or_high": None,
            "or_low": None,
            "entry_ready": False,
            "reason": "ORB window bars not available yet",
            "updated_at": now.isoformat(),
        }
    else:
        or_high = float(orb["High"].max())
        or_low = float(orb["Low"].min())
        hm = now.strftime("%H:%M")
        ready = hm >= "09:35"
        out = {
            "or_high": round(or_high, 2),
            "or_low": round(or_low, 2),
            "entry_level": round(or_high, 2) if ready else None,
            "entry_ready": ready,
            "reason": (
                f"ORB high {or_high:.2f} / low {or_low:.2f}"
                + (" · entry live after 09:35" if ready else " · wait until 09:35")
            ),
            "updated_at": now.isoformat(),
        }
    cache["day"] = _today()
    cache.setdefault("levels", {})[symbol] = out
    _save_json(ORB_CACHE, cache)
    return out


def _f(x: Any) -> float | None:
    try:
        return float(x) if x is not None else None
    except (TypeError, ValueError):
        return None


ORB_RISK_MIN_PCT = 0.004
ORB_RISK_MAX_PCT = 0.015


def live_levels(entry: float, stop: float | None, target: float | None,
                orb: dict[str, Any] | None) -> tuple[float, float, bool]:
    """Stop / target that are always ordered stop < entry < target.

    Plan levels come from the prior close and can sit on the wrong side of today's ORB entry.
    Then the stop is the OR low, kept between 0.4% and 1.5% below entry, and the target is 2R."""
    if stop is not None and target is not None and stop < entry < target:
        return stop, target, False
    or_low = _f((orb or {}).get("or_low"))
    risk = entry - or_low if or_low is not None and or_low < entry else entry * ORB_RISK_MIN_PCT
    risk = min(max(risk, entry * ORB_RISK_MIN_PCT), entry * ORB_RISK_MAX_PCT)
    if stop is None or stop >= entry:
        stop = entry - risk
    if target is None or target <= entry:
        target = entry + 2 * (entry - stop)
    return round(stop, 2), round(target, 2), True


def classify_setup(card: dict[str, Any], quotes: dict[str, Any], armed: dict[str, Any]) -> dict[str, Any]:
    """
    Stages:
      FORMING  - setup on list, entry not live / price not near trigger (watch eye)
      NEAR_ENTRY - within 0.5% of live entry
      ENTRY_ZONE - crossed entry, not gapped past target
      GAP_SKIP - already through target without a clean entry (no EXIT notify)
      ACTIVE - armed by user / desk
      EXIT_SIGNAL - armed only, then SL/TGT
    """
    sym = card["symbol"]
    plans = _load_plans()
    plan = plans.get(sym) or {}
    ltp = ltp_for(sym, quotes)
    stop = _f(card.get("stop") or plan.get("stop"))
    target = _f(card.get("target") or plan.get("target"))
    ref = _f(plan.get("plan_ref_entry") or card.get("last_close") or plan.get("last_close"))

    # Prefer live ORB entry; never treat yesterday close as "entry" for ORB plans
    entry_style = (plan.get("entry_style") or card.get("entry") or "").lower()
    is_orb = "orb" in entry_style or "opening-range" in entry_style
    trigger = _f(plan.get("entry_trigger_level"))
    orb_info = None
    if is_orb or trigger is None:
        orb_info = compute_orb_entry(sym)
        if orb_info and orb_info.get("entry_level") is not None:
            trigger = float(orb_info["entry_level"])

    c2 = dict(card)
    c2.update(
        {
            "ltp": ltp,
            "stop": stop,
            "target": target,
            "plan_ref_entry": ref,
            "entry_level": trigger,
            "entry_ready": bool(trigger is not None),
            "orb": orb_info,
            "quote_source": quotes.get("source"),
            "side": "BUY",
        }
    )

    pos = (armed.get("positions") or {}).get(sym)
    if pos:
        c2["status"] = "ACTIVE"
        c2["segment"] = "ACTIVE"
        c2["armed_at"] = pos.get("armed_at")
        # Prefer levels stored at arm (fresh vs stale plan)
        stop_a = _f(pos.get("stop")) or stop
        tgt_a = _f(pos.get("target")) or target
        entry_a = _f(pos.get("entry")) or trigger
        c2["stop"] = stop_a
        c2["target"] = tgt_a
        c2["entry_level"] = entry_a
        if ltp is not None and tgt_a is not None and ltp >= tgt_a:
            c2["status"] = "EXIT_SIGNAL"
            c2["segment"] = "EXIT"
            c2["exit_reason"] = f"Target hit while ACTIVE (LTP {ltp:.2f} ≥ TGT {tgt_a})"
            c2["live_exit"] = "EXIT NOW - target"
        elif ltp is not None and stop_a is not None and ltp <= stop_a:
            c2["status"] = "EXIT_SIGNAL"
            c2["segment"] = "EXIT"
            c2["exit_reason"] = f"Stop hit while ACTIVE (LTP {ltp:.2f} ≤ SL {stop_a})"
            c2["live_exit"] = "EXIT NOW - stop"
        else:
            c2["live_exit"] = "Hold ACTIVE · trail toward target · fallback if news spike"
        return c2

    # No live entry yet → FORMING (keep eye)
    if trigger is None:
        c2["status"] = "FORMING"
        c2["segment"] = "FORMING"
        c2["watch_note"] = (orb_info or {}).get("reason") or "Waiting for live entry / ORB levels"
        c2["live_exit"] = "Not entered - do not exit-notify"
        return c2

    if ltp is None:
        c2["status"] = "FORMING"
        c2["segment"] = "FORMING"
        c2["watch_note"] = f"Entry level ₹{trigger} ready - waiting for LTP"
        return c2

    plan_target = target
    stop, target_usable, rebuilt = live_levels(trigger, stop, target, orb_info)
    c2["stop"], c2["target"], c2["levels_rebuilt"] = stop, target_usable, rebuilt

    # Gap/rip: already through live entry AND through target without arming → SKIP (not EXIT notify)
    if ltp >= trigger and ltp >= target_usable * (1 + GAP_PAST_TGT_PCT):
        c2["status"] = "GAP_SKIP"
        c2["segment"] = "GAP_SKIP"
        c2["watch_note"] = (
            f"Already through entry {trigger} and target {target_usable} (LTP {ltp:.2f}). "
            "No EXIT alert - do not chase."
        )
        c2["live_exit"] = "Do not chase · no false exit notify"
        return c2

    if ltp >= trigger:
        c2["status"] = "ENTRY_ZONE"
        c2["segment"] = "ENTRY"
        c2["watch_note"] = f"LTP {ltp:.2f} ≥ entry {trigger} - arm if you take it"
        return c2

    if trigger > 0 and ltp >= trigger * (1 - NEAR_PCT):
        c2["status"] = "NEAR_ENTRY"
        c2["segment"] = "ENTRY"
        c2["watch_note"] = f"Approaching entry {trigger} (LTP {ltp:.2f})"
        return c2

    c2["status"] = "FORMING"
    c2["segment"] = "FORMING"
    dist = ((trigger - ltp) / trigger * 100) if trigger else 0
    note = f"Setup forming · {dist:.1f}% below entry ₹{trigger}"
    if rebuilt:
        note += f" · plan TGT {plan_target} was stale vs live ORB entry; using SL {stop} / TGT {target_usable} (2R)"
    c2["watch_note"] = note
    return c2


def build_segment_boards() -> dict[str, list[dict[str, Any]]]:
    quotes = load_quotes()
    armed = load_armed()
    cards = [classify_setup(c, quotes, armed) for c in _build_cards()]
    out = {
        "FORMING": [],
        "ENTRY": [],
        "ACTIVE": [],
        "EXIT": [],
        "GAP_SKIP": [],
        "all": cards,
    }
    for c in cards:
        seg = c.get("segment") or "FORMING"
        if seg in out:
            out[seg].append(c)
        elif seg == "EXIT_SIGNAL":
            out["EXIT"].append(c)
    return out


def build_buy_board() -> list[dict[str, Any]]:
    """Backward-compatible: forming + entry (not exits)."""
    segs = build_segment_boards()
    return segs["FORMING"] + segs["ENTRY"] + segs["ACTIVE"]


def build_sell_board() -> list[dict[str, Any]]:
    """Exits only for ACTIVE stops/targets + manual sell list (not gap skips)."""
    segs = build_segment_boards()
    sell: dict[str, dict[str, Any]] = {}
    for c in segs["EXIT"]:
        sell[c["symbol"]] = {
            "symbol": c["symbol"],
            "side": "SELL/EXIT",
            "reason": c.get("exit_reason") or "Exit while ACTIVE",
            "trend": "Protect capital",
            "entry": c.get("entry_level"),
            "stop": c.get("stop"),
            "target": c.get("target"),
            "ltp": c.get("ltp"),
            "live_exit": c.get("live_exit"),
            "news_impact": c.get("news_impact"),
            "status": "EXIT_SIGNAL",
            "flat_by": c.get("flat_by", "15:00"),
        }

    plans = _load_plans()
    if SELL_MANUAL.exists():
        manual = json.loads(SELL_MANUAL.read_text(encoding="utf-8"))
        for row in manual.get("symbols") or []:
            sym = row if isinstance(row, str) else row.get("symbol")
            if not sym:
                continue
            plan = plans.get(sym) or {}
            sell[sym] = {
                "symbol": sym,
                "side": "SELL/EXIT",
                "reason": (row.get("reason") if isinstance(row, dict) else None)
                or "On manual sell watchlist",
                "trend": "User marked exit watch",
                "entry": plan.get("entry_trigger_level") or plan.get("plan_ref_entry"),
                "stop": plan.get("stop"),
                "target": plan.get("target"),
                "ltp": ltp_for(sym),
                "live_exit": "Manual watch",
                "news_impact": "-",
                "status": "SELL_WATCH",
                "flat_by": plan.get("flat_by", "15:00"),
            }
    return list(sell.values())


def today_watchlist_view() -> list[dict[str, Any]]:
    segs = build_segment_boards()
    rows = []
    for c in segs["all"]:
        rows.append(
            {
                "symbol": c["symbol"],
                "stage": c.get("status"),
                "segment": c.get("segment"),
                "ltp": c.get("ltp"),
                "entry": c.get("entry_level"),
                "stop": c.get("stop"),
                "target": c.get("target"),
                "note": c.get("watch_note") or c.get("reason"),
            }
        )
    return rows


def check_entry_notifications(buy_cards: list[dict[str, Any]] | None = None) -> list[str]:
    """Notify forming (soft once), near/entry, and ACTIVE exits - never gap-skip exits."""
    state = _alert_state()
    fired = state.setdefault("fired", {})
    today = _today()
    msgs: list[str] = []
    segs = build_segment_boards()

    for c in segs["FORMING"]:
        key = f"{today}:{c['symbol']}:forming"
        if fired.get(key):
            continue
        # only once per day soft watch
        msg = f"{c['symbol']} FORMING - {c.get('watch_note')}"
        fired[key] = _now_ist().isoformat()
        msgs.append(msg)
        append_call_history(
            {
                "ts": _now_ist().isoformat(),
                "day": today,
                "kind": "FORMING",
                "symbol": c["symbol"],
                "entry": c.get("entry_level"),
                "ltp": c.get("ltp"),
                "note": c.get("watch_note"),
            }
        )

    for c in segs["ENTRY"]:
        st_ = c.get("status")
        key = f"{today}:{c['symbol']}:{st_}"
        if fired.get(key):
            continue
        msg = f"{c['symbol']} {st_} - LTP {c.get('ltp')} vs entry {c.get('entry_level')}"
        fired[key] = _now_ist().isoformat()
        msgs.append(msg)
        try_toast(f"{st_} · {c['symbol']}", msg)
        append_call_history(
            {
                "ts": _now_ist().isoformat(),
                "day": today,
                "kind": st_,
                "symbol": c["symbol"],
                "entry": c.get("entry_level"),
                "stop": c.get("stop"),
                "target": c.get("target"),
                "ltp": c.get("ltp"),
                "note": c.get("watch_note"),
            }
        )
        # Auto MegaBull equity BUY × 100 when ENTRY_ZONE call generates
        if st_ == "ENTRY_ZONE":
            try:
                try:
                    from paper_trading import execute_equity_idea
                except ImportError:
                    from phone_desk.paper_trading import execute_equity_idea
                er = execute_equity_idea(
                    {
                        **c,
                        "signal_id": f"EQ_{today}_{c['symbol']}_ENTRY_ZONE",
                    },
                    force=False,
                )
                if er.get("ok"):
                    od = er.get("order") or {}
                    msgs.append(
                        f"MegaBull EQ BUY {od.get('symbol')} × {od.get('qty')} @ ₹{od.get('fill_premium')}"
                    )
                    try_toast("MegaBull equity", msgs[-1])
                    append_call_history(
                        {
                            "ts": _now_ist().isoformat(),
                            "day": today,
                            "kind": "MEGABULL_EQ_BUY",
                            "symbol": c["symbol"],
                            "entry": od.get("fill_premium"),
                            "stop": od.get("premium_stop"),
                            "target": od.get("premium_target"),
                            "ltp": c.get("ltp"),
                            "note": f"qty {od.get('qty')} · order {od.get('order_id')} · broker {od.get('broker_order_id')}",
                        }
                    )
                elif er.get("error") and "Already" not in str(er.get("error")):
                    msgs.append(f"MegaBull EQ {c['symbol']}: {er.get('error')}")
            except Exception as exc:
                msgs.append(f"MegaBull EQ {c['symbol']} failed: {exc}")

    for c in segs["EXIT"]:
        key = f"{today}:{c['symbol']}:exit"
        if fired.get(key):
            continue
        msg = f"{c['symbol']} EXIT - {c.get('exit_reason')}"
        fired[key] = _now_ist().isoformat()
        msgs.append(msg)
        try_toast(f"Exit · {c['symbol']}", msg)
        append_call_history(
            {
                "ts": _now_ist().isoformat(),
                "day": today,
                "kind": "EXIT",
                "symbol": c["symbol"],
                "entry": c.get("entry_level"),
                "stop": c.get("stop"),
                "target": c.get("target"),
                "ltp": c.get("ltp"),
                "note": c.get("exit_reason"),
            }
        )
        # Flatten matching open MegaBull equity position
        try:
            try:
                from paper_trading import close_position, load_book
            except ImportError:
                from phone_desk.paper_trading import close_position, load_book
            sym = str(c.get("symbol") or "").upper()
            for p in load_book().get("positions") or []:
                if (
                    p.get("status") == "OPEN"
                    and p.get("instrument_type") == "EQUITY"
                    and str(p.get("underlying") or p.get("symbol") or "").upper() == sym
                ):
                    close_position(p.get("position_id"), reason="EQUITY_EXIT_SIGNAL")
                    msgs.append(f"MegaBull EQ SELL {sym} (exit signal)")
                    break
        except Exception:
            pass

    # Log gap skips once (no toast - avoids false exit panic)
    for c in segs["GAP_SKIP"]:
        key = f"{today}:{c['symbol']}:gap_skip"
        if fired.get(key):
            continue
        fired[key] = _now_ist().isoformat()
        append_call_history(
            {
                "ts": _now_ist().isoformat(),
                "day": today,
                "kind": "GAP_SKIP",
                "symbol": c["symbol"],
                "entry": c.get("entry_level"),
                "target": c.get("target"),
                "ltp": c.get("ltp"),
                "note": c.get("watch_note"),
            }
        )

    _save_alert_state(state)
    return msgs


def refresh_quotes_kite_first(symbols: list[str] | None = None) -> dict[str, Any]:
    """Prefer undelayed Kite (Connect or cache); fall back to Yahoo."""
    try:
        from kite_feed import feed_status, refresh_all_kiteconnect, pull_quotes_kiteconnect
    except ImportError:
        from phone_desk.kite_feed import feed_status, refresh_all_kiteconnect, pull_quotes_kiteconnect

    st = feed_status()
    if st.get("has_credentials"):
        try:
            full = refresh_all_kiteconnect()
            if full.get("ok"):
                return load_quotes()
            # quotes-only retry
            q = pull_quotes_kiteconnect()
            if q.get("ok"):
                return load_quotes()
        except Exception:
            pass
    # If live_quotes already kite-sourced and fresh enough, keep
    cur = load_quotes()
    src = str(cur.get("source") or "")
    if src.startswith("kite"):
        return cur
    return refresh_quotes_yahoo(symbols or quiet_refresh_symbols())


def refresh_quotes_yahoo(symbols: list[str]) -> dict[str, Any]:
    """Fallback quotes (can lag). Prefer Kite-updated live_quotes.json."""
    import yfinance as yf

    quotes: dict[str, Any] = {}
    tickers = " ".join(f"{s}.NS" for s in symbols if s and ":" not in s)
    if tickers.strip():
        data = yf.Tickers(tickers)
        for s in symbols:
            if not s or ":" in s:
                continue
            try:
                t = data.tickers.get(f"{s}.NS") or yf.Ticker(f"{s}.NS")
                info = t.fast_info
                px = float(getattr(info, "last_price", None) or 0)
                if not px and hasattr(info, "get"):
                    px = float(info.get("lastPrice") or 0)
                if px:
                    quotes[s] = {"last_price": px, "instrument": f"NSE:{s}"}
            except Exception:
                continue

    # Indexes
    for label, ysym in (
        ("NSE:NIFTY 50", "^NSEI"),
        ("NSE:NIFTY BANK", "^NSEBANK"),
        ("BSE:SENSEX", "^BSESN"),
    ):
        try:
            t = yf.Ticker(ysym)
            info = t.fast_info
            px = float(getattr(info, "last_price", None) or 0)
            if px:
                quotes[label] = {"last_price": px, "instrument": label}
        except Exception:
            continue

    old = load_quotes()
    merged = dict(old.get("quotes") or {})
    merged.update(quotes)
    payload = {
        "source": "yahoo_fallback_may_lag",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "quotes": merged,
    }
    save_quotes(payload)
    return payload


def quiet_refresh_symbols() -> list[str]:
    watch = _load_watch()
    syms = [h["symbol"] for h in (watch.get("hits") or [])]
    return syms or ["RELIANCE", "TCS", "INFY", "ICICIBANK", "SBIN"]
