"""Paper trading desk for generated index-option calls.

Connectors:

- megabull → https://trade.megabull.in via api.megabull.in (live LTP, virtual money)
- openalgo → POST {base}/api/v1/placeorder
- webhook  → POST JSON ticket to any URL
- local    → simulate fill on this machine

MegaBull is paper/virtual capital with live market prices — not real-money brokerage.
Live Kite is never called from here.
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib import error, request
from zoneinfo import ZoneInfo

try:
    from options_engine import UNDERLYINGS
except ImportError:
    from phone_desk.options_engine import UNDERLYINGS

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
CONFIG_PATH = TRADER / "paper_trading_config.json"
BOOK_PATH = TRADER / "paper_trading_book.json"

PLATFORMS = {
    "megabull": {
        "label": "MegaBull (trade.megabull.in) — recommended",
        "why": (
            "Official paper API with live LTP. Auto 1-lot entry on generated calls + "
            "auto exit on SL/TGT. Virtual money only — https://megabull.in/paper-trading-api-india.html"
        ),
    },
    "local": {
        "label": "Local paper book",
        "why": "Simulate fills on this PC only (no Megabull / broker call).",
    },
    "openalgo": {
        "label": "OpenAlgo (paper / bridge)",
        "why": "POST placeorder to your OpenAlgo server (set paper mode there).",
    },
    "webhook": {
        "label": "Custom webhook",
        "why": "POST JSON ticket to any paper platform / Tradetron / your bot URL.",
    },
}


def _now_ist() -> datetime:
    return datetime.now(IST)


def _default_config() -> dict[str, Any]:
    return {
        "platform": "megabull",
        "enabled": True,
        "auto_execute": True,
        "auto_exit": True,
        "auto_execute_equity": True,
        "lots": 1,
        "equity_qty": 100,  # fixed share size for equity MegaBull fills
        "base_url": "https://api.megabull.in",
        "webhook_url": "",
        "api_key": "",
        "strategy_name": "IndiaTradeDesk",
        "product": "MIS",
        "starting_capital": 500000.0,
        "updated_at": None,
    }


def load_config() -> dict[str, Any]:
    cfg = _default_config()
    if CONFIG_PATH.exists():
        try:
            raw = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update(raw)
        except Exception:
            pass
    return cfg


def save_config(cfg: dict[str, Any]) -> dict[str, Any]:
    TRADER.mkdir(parents=True, exist_ok=True)
    out = {**_default_config(), **(cfg or {})}
    out["updated_at"] = datetime.now(timezone.utc).isoformat()
    # never write blank platform
    if out.get("platform") not in PLATFORMS:
        out["platform"] = "local"
    CONFIG_PATH.write_text(json.dumps(out, indent=2), encoding="utf-8")
    return out


def _empty_book(capital: float | None = None) -> dict[str, Any]:
    cap = float(capital if capital is not None else _default_config()["starting_capital"])
    return {
        "cash": cap,
        "starting_capital": cap,
        "positions": [],
        "closed": [],
        "orders": [],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }


def load_book() -> dict[str, Any]:
    if not BOOK_PATH.exists():
        return _empty_book()
    try:
        data = json.loads(BOOK_PATH.read_text(encoding="utf-8"))
    except Exception:
        return _empty_book()
    data.setdefault("positions", [])
    data.setdefault("closed", [])
    data.setdefault("orders", [])
    data.setdefault("cash", float(data.get("starting_capital") or 100000))
    return data


def save_book(book: dict[str, Any]) -> None:
    TRADER.mkdir(parents=True, exist_ok=True)
    book["updated_at"] = datetime.now(timezone.utc).isoformat()
    book["closed"] = (book.get("closed") or [])[-500:]
    book["orders"] = (book.get("orders") or [])[-500:]
    BOOK_PATH.write_text(json.dumps(book, indent=2), encoding="utf-8")


def reset_book(capital: float | None = None) -> dict[str, Any]:
    cfg = load_config()
    book = _empty_book(capital if capital is not None else cfg.get("starting_capital"))
    save_book(book)
    return book


def option_symbol(idea: dict[str, Any]) -> str:
    """Human + OpenAlgo-ish option symbol."""
    u = str(idea.get("underlying") or "NIFTY")
    strike = idea.get("strike")
    side = str(idea.get("side") or "CE").replace("CE+PE", "CE")
    expiry = str(idea.get("expiry") or "")
    # NIFTY02DEC2525900PE style when expiry known
    try:
        d = datetime.strptime(expiry[:10], "%Y-%m-%d")
        mon = d.strftime("%b").upper()
        yy = d.strftime("%y")
        dd = d.strftime("%d")
        return f"{u}{dd}{mon}{yy}{strike}{side}"
    except Exception:
        return f"{u}_{strike}_{side}"


def _exchange(underlying: str) -> str:
    meta = UNDERLYINGS.get(underlying) or {}
    return str(meta.get("exchange") or "NFO")


def _http_json(url: str, payload: dict[str, Any], timeout: float = 12.0) -> dict[str, Any]:
    body = json.dumps(payload).encode("utf-8")
    req = request.Request(
        url,
        data=body,
        headers={"Content-Type": "application/json", "Accept": "application/json"},
        method="POST",
    )
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed = json.loads(raw) if raw else {}
            except Exception:
                parsed = {"raw": raw}
            return {"ok": True, "status": getattr(resp, "status", 200), "response": parsed}
    except error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace") if e.fp else str(e)
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw}
        return {"ok": False, "status": e.code, "response": parsed, "error": str(e)}
    except Exception as e:
        return {"ok": False, "status": None, "response": None, "error": str(e)}


def _force_one_lot(idea: dict[str, Any], cfg: dict[str, Any]) -> tuple[dict[str, Any], int, int]:
    """Always 1 lot for Megabull auto desk (user rule)."""
    idea = dict(idea)
    lots = int(cfg.get("lots") or 1)
    meta = UNDERLYINGS.get(str(idea.get("underlying") or "")) or {}
    lot_size = int(idea.get("lot_size") or meta.get("lot_size") or 1)
    idea["lots"] = lots
    idea["lot_size"] = lot_size
    return idea, lots, lot_size


def push_to_platform(idea: dict[str, Any], cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    """Send order to connected paper platform (no-op success for local)."""
    cfg = cfg or load_config()
    platform = cfg.get("platform") or "local"
    idea, lots, lot_size = _force_one_lot(idea, cfg)
    qty = lots * lot_size
    action = str(idea.get("action") or "BUY").upper()
    if action not in ("BUY", "SELL"):
        action = "BUY"
    side = str(idea.get("side") or "CE")
    # Credit ideas tagged CE+PE are not auto-naked-sold
    if side == "CE+PE":
        return {
            "ok": False,
            "platform": platform,
            "skipped": True,
            "error": "CE+PE credit ideas are not auto-executed — defined-risk only manually.",
        }

    ticket = {
        "strategy": cfg.get("strategy_name") or "IndiaTradeDesk",
        "exchange": _exchange(str(idea.get("underlying") or "")),
        "symbol": option_symbol(idea),
        "action": action,
        "product": cfg.get("product") or "MIS",
        "pricetype": "MARKET",
        "quantity": str(qty),
        "price": "0",
        "trigger_price": "0",
        "disclosed_quantity": "0",
        "signal_id": idea.get("signal_id"),
        "underlying": idea.get("underlying"),
        "option_side": side,
        "strike": idea.get("strike"),
        "expiry": idea.get("expiry"),
        "premium_entry": idea.get("premium_entry"),
        "premium_stop": idea.get("premium_stop"),
        "premium_target": idea.get("premium_target"),
        "entry_index": idea.get("entry_index") or idea.get("spot"),
        "stop_index": idea.get("stop_index"),
        "target_index": idea.get("target_index"),
        "rr": idea.get("rr") or 3,
        "source": "india_trade_desk",
        "mode": "paper",
        "lots": lots,
        "lot_size": lot_size,
    }

    if platform == "local":
        return {"ok": True, "platform": "local", "ticket": ticket, "response": {"status": "simulated"}}

    if platform == "megabull":
        try:
            from megabull_client import enrich_idea_live, place_order, premium_levels_from_ltp
        except ImportError:
            from phone_desk.megabull_client import enrich_idea_live, place_order, premium_levels_from_ltp

        api_key = (cfg.get("api_key") or "").strip()
        base = (cfg.get("base_url") or "https://api.megabull.in").rstrip("/")
        if not api_key:
            return {
                "ok": False,
                "platform": "megabull",
                "error": "MegaBull API key missing — Profile → Generate API key on trade.megabull.in",
                "ticket": ticket,
            }
        # Live LTP drives entry / SL / TGT so UI matches MegaBull fill
        live = enrich_idea_live(api_key, idea, base_url=base, min_rr=float(idea.get("rr") or 3))
        if not live.get("live_ok"):
            return {
                "ok": False,
                "platform": "megabull",
                "error": live.get("live_error") or "instrument resolve / LTP failed",
                "ticket": ticket,
                "resolved": live,
            }
        ltp = float(live.get("live_ltp") or live.get("premium_entry") or 0)
        fill_px = ltp
        _rr = float(idea.get("rr") or live.get("rr") or 3)
        prem_e, prem_s, prem_t = premium_levels_from_ltp(
            fill_px,
            min_rr=_rr,
            entry_index=idea.get("entry_index") or live.get("entry_index") or idea.get("spot"),
            stop_index=idea.get("stop_index") or live.get("stop_index"),
            target_index=idea.get("target_index") or live.get("target_3") or live.get("target_index"),
        )
        # Prefer structure SL already on live enrich if present
        if live.get("premium_stop") is not None and live.get("premium_source", "").startswith("structure"):
            prem_e = float(live.get("premium_entry") or prem_e)
            prem_s = float(live["premium_stop"])
            prem_t = float(live.get("premium_target") or prem_t)
        ticket["symbol"] = live.get("trading_symbol") or ticket["symbol"]
        ticket["instrument_name"] = live.get("instrument_name")
        ticket["instrument_token"] = live.get("instrument_token")
        ticket["expiry"] = live.get("expiry") or ticket.get("expiry")
        ticket["expiry_label"] = live.get("expiry_label")
        ticket["live_ltp"] = ltp
        ticket["fill_premium"] = fill_px
        ticket["premium_entry"] = prem_e
        ticket["premium_stop"] = prem_s
        ticket["premium_target"] = prem_t
        ticket["stop_index"] = idea.get("stop_index")
        ticket["stop_structure"] = idea.get("stop_structure") or live.get("stop_structure")
        idea.update(
            {
                "trading_symbol": ticket["symbol"],
                "instrument_name": ticket.get("instrument_name"),
                "instrument_token": ticket.get("instrument_token"),
                "expiry": ticket.get("expiry") or idea.get("expiry"),
                "expiry_label": ticket.get("expiry_label"),
                "premium_entry": prem_e,
                "premium_stop": prem_s,
                "premium_target": prem_t,
                "premium_source": live.get("premium_source") or "structure_sr+megabull_ltp",
                "live_ltp": ltp,
            }
        )

        order_resp = place_order(
            api_key,
            instrument_token=str(live["instrument_token"]),
            qty=qty,
            side=action,
            order_type="MKT",
            duration=str(cfg.get("product") or "MIS"),
            price=0,
            base_url=base,
        )
        broker_id = None
        data = order_resp.get("data")
        if isinstance(data, dict):
            broker_id = data.get("id") or data.get("orderId") or data.get("order_id")
            try:
                if data.get("price") is not None and float(data["price"]) > 0:
                    fill_px = float(data["price"])
                    prem_e, prem_s, prem_t = premium_levels_from_ltp(
                        fill_px,
                        min_rr=_rr,
                        entry_index=idea.get("entry_index") or idea.get("spot"),
                        stop_index=idea.get("stop_index"),
                        target_index=idea.get("target_index") or idea.get("target_3"),
                    )
                    ticket["fill_premium"] = fill_px
                    ticket["premium_entry"] = prem_e
                    ticket["premium_stop"] = prem_s
                    ticket["premium_target"] = prem_t
                    idea["premium_entry"] = prem_e
                    idea["premium_stop"] = prem_s
                    idea["premium_target"] = prem_t
                    idea["live_ltp"] = fill_px
            except (TypeError, ValueError):
                pass
        return {
            "ok": bool(order_resp.get("ok")),
            "platform": "megabull",
            "ticket": ticket,
            "response": data,
            "status": order_resp.get("status"),
            "error": order_resp.get("error"),
            "broker_order_id": broker_id,
            "instrument_token": live.get("instrument_token"),
            "live_ltp": fill_px,
            "fill_premium": fill_px,
            "premium_stop": prem_s,
            "premium_target": prem_t,
            "enriched_idea": idea,
            "url": f"{base}/api/order/buysell",
        }

    if platform == "openalgo":
        base = (cfg.get("base_url") or "http://127.0.0.1:5000").rstrip("/")
        url = f"{base}/api/v1/placeorder"
        payload = {
            "apikey": cfg.get("api_key") or "",
            "strategy": ticket["strategy"],
            "exchange": ticket["exchange"],
            "symbol": ticket["symbol"],
            "action": ticket["action"],
            "product": ticket["product"],
            "pricetype": ticket["pricetype"],
            "quantity": ticket["quantity"],
            "price": "0",
            "trigger_price": "0",
            "disclosed_quantity": "0",
        }
        res = _http_json(url, payload)
        res["platform"] = "openalgo"
        res["ticket"] = ticket
        res["url"] = url
        return res

    # webhook
    url = (cfg.get("webhook_url") or "").strip()
    if not url:
        return {"ok": False, "platform": "webhook", "error": "webhook_url empty", "ticket": ticket}
    res = _http_json(url, ticket)
    res["platform"] = "webhook"
    res["ticket"] = ticket
    res["url"] = url
    return res


def execute_idea(
    idea: dict[str, Any],
    *,
    cfg: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """Paper-execute one generated call: platform push + local book fill."""
    cfg = cfg or load_config()
    if not cfg.get("enabled", True) and not force:
        return {"ok": False, "error": "Paper trading disabled in config"}

    idea, lots, lot_size = _force_one_lot(idea, cfg)
    sid = idea.get("signal_id") or f"manual_{uuid.uuid4().hex[:8]}"
    book = load_book()

    # Dedupe open / recent orders by signal_id
    for p in book.get("positions") or []:
        if p.get("signal_id") == sid and p.get("status") == "OPEN":
            return {"ok": False, "error": "Already open in paper book", "signal_id": sid, "position": p}
    for o in (book.get("orders") or [])[-30:]:
        if o.get("signal_id") == sid and o.get("status") in ("FILLED", "PUSHED", "SIMULATED"):
            if not force:
                return {"ok": False, "error": "Already executed this signal_id", "signal_id": sid, "order": o}

    push = push_to_platform(idea, cfg)
    platform = cfg.get("platform") or "local"
    book_fill = platform == "local" or push.get("ok")

    order_id = f"PPR-{_now_ist().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    ticket = push.get("ticket") or {}
    prem = float(
        push.get("fill_premium")
        if push.get("fill_premium") is not None
        else ticket.get("fill_premium")
        if ticket.get("fill_premium") is not None
        else idea.get("premium_entry")
        or 0
    )
    # Prefer MegaBull fill-derived SL/TGT (already 1:3 on premium)
    if push.get("premium_stop") is not None and push.get("premium_target") is not None:
        prem_stop = float(push["premium_stop"])
        prem_tgt = float(push["premium_target"])
    elif push.get("live_ltp") is not None and prem > 0:
        try:
            from megabull_client import premium_levels_from_ltp as _prem_lvls
        except ImportError:
            from phone_desk.megabull_client import premium_levels_from_ltp as _prem_lvls
        _e, prem_stop, prem_tgt = _prem_lvls(
            prem,
            min_rr=float(idea.get("rr") or 3),
            entry_index=idea.get("entry_index") or idea.get("spot"),
            stop_index=idea.get("stop_index"),
            target_index=idea.get("target_index") or idea.get("target_3"),
        )
    else:
        prem_stop = float(idea.get("premium_stop") or prem * 0.7)
        prem_tgt = float(idea.get("premium_target") or prem * 2.05)
    # Keep idea in sync for UI cards
    idea["premium_entry"] = prem
    idea["premium_stop"] = prem_stop
    idea["premium_target"] = prem_tgt
    if ticket.get("symbol"):
        idea["trading_symbol"] = ticket["symbol"]
    if ticket.get("instrument_name"):
        idea["instrument_name"] = ticket["instrument_name"]
    if ticket.get("expiry"):
        idea["expiry"] = ticket["expiry"]
    if ticket.get("expiry_label"):
        idea["expiry_label"] = ticket["expiry_label"]

    qty = lots * lot_size
    notional = prem * qty
    ts = _now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
    sym = ticket.get("symbol") or option_symbol(idea)

    order = {
        "order_id": order_id,
        "broker_order_id": push.get("broker_order_id"),
        "signal_id": sid,
        "timestamp_ist": ts,
        "platform": platform,
        "status": "SIMULATED" if platform == "local" else ("FILLED" if push.get("ok") else "PUSH_FAILED"),
        "push": {
            "ok": push.get("ok"),
            "error": push.get("error"),
            "status": push.get("status"),
            "response": push.get("response"),
            "url": push.get("url"),
        },
        "symbol": sym,
        "instrument_token": push.get("instrument_token") or ticket.get("instrument_token"),
        "underlying": idea.get("underlying"),
        "action": idea.get("action"),
        "side": idea.get("side"),
        "strike": idea.get("strike"),
        "expiry": idea.get("expiry"),
        "qty": qty,
        "lots": lots,
        "fill_premium": prem,
        "live_ltp": push.get("live_ltp"),
        "premium_stop": prem_stop,
        "premium_target": prem_tgt,
        "entry_index": idea.get("entry_index") or idea.get("spot"),
        "stop_index": idea.get("stop_index"),
        "target_index": idea.get("target_index"),
        "rr": idea.get("rr") or 3,
        "pattern": idea.get("pattern"),
    }
    book.setdefault("orders", []).append(order)

    position = None
    if book_fill and str(idea.get("action") or "BUY").upper() == "BUY":
        cash = float(book.get("cash") or 0)
        book["cash"] = round(cash - notional, 2)
        position = {
            "position_id": f"POS-{uuid.uuid4().hex[:8]}",
            "order_id": order_id,
            "broker_order_id": push.get("broker_order_id"),
            "signal_id": sid,
            "opened_ist": ts,
            "status": "OPEN",
            "symbol": sym,
            "instrument_token": order.get("instrument_token"),
            "underlying": idea.get("underlying"),
            "side": idea.get("side"),
            "strike": idea.get("strike"),
            "expiry": idea.get("expiry"),
            "action": "BUY",
            "qty": qty,
            "lots": lots,
            "entry_premium": prem,
            "premium_stop": prem_stop,
            "premium_target": prem_tgt,
            "entry_index": float(idea.get("entry_index") or idea.get("spot") or 0),
            "stop_index": idea.get("stop_index"),
            "target_index": idea.get("target_index"),
            "rr": idea.get("rr") or 3,
            "pattern": idea.get("pattern"),
            "platform": platform,
            "unrealized_pnl": 0.0,
            "mark_premium": prem,
            "auto_exit": bool(cfg.get("auto_exit", True)),
        }
        book.setdefault("positions", []).append(position)
        order["position_id"] = position["position_id"]

    save_book(book)
    return {
        "ok": bool(push.get("ok")) or platform == "local",
        "order": order,
        "position": position,
        "push": push,
        "book_cash": book.get("cash"),
        "error": None if (push.get("ok") or platform == "local") else push.get("error"),
    }


def execute_ideas(
    ideas: list[dict[str, Any]],
    *,
    only_new: bool = True,
) -> list[dict[str, Any]]:
    cfg = load_config()
    if not cfg.get("enabled", True):
        return []
    if not cfg.get("auto_execute"):
        return []
    out = []
    for idea in ideas or []:
        if str(idea.get("action") or "").upper() != "BUY":
            continue
        if idea.get("side") == "CE+PE":
            continue
        # Prefer proper R:R
        rr = float(idea.get("rr") or 0)
        if rr and rr < 2.9:
            continue
        res = execute_idea(idea, cfg=cfg, force=not only_new)
        out.append(res)
    return out


def execute_equity_idea(
    card: dict[str, Any],
    *,
    cfg: dict[str, Any] | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """MegaBull BUY equity for a generated stock call — fixed share size (default 100)."""
    cfg = cfg or load_config()
    if not cfg.get("enabled", True) and not force:
        return {"ok": False, "error": "Paper trading disabled"}
    if not cfg.get("auto_execute_equity", True) and not force:
        return {"ok": False, "error": "Equity MegaBull auto-execute off"}

    symbol = str(card.get("symbol") or "").upper().strip()
    if not symbol:
        return {"ok": False, "error": "No equity symbol"}

    qty = int(cfg.get("equity_qty") or 100)
    sid = card.get("signal_id") or f"EQ_{_now_ist().strftime('%Y%m%d')}_{symbol}_ENTRY"
    book = load_book()

    for p in book.get("positions") or []:
        if p.get("signal_id") == sid and p.get("status") == "OPEN":
            return {"ok": False, "error": "Already open", "signal_id": sid, "position": p}
        # One open equity leg per symbol
        if (
            p.get("status") == "OPEN"
            and p.get("instrument_type") == "EQUITY"
            and str(p.get("symbol") or "").upper() == symbol
        ):
            return {"ok": False, "error": f"Already open equity {symbol}", "position": p}
    for o in (book.get("orders") or [])[-40:]:
        if o.get("signal_id") == sid and o.get("status") in ("FILLED", "SIMULATED") and not force:
            return {"ok": False, "error": "Already executed this equity signal", "signal_id": sid}

    platform = cfg.get("platform") or "megabull"
    api_key = (cfg.get("api_key") or "").strip()
    base = (cfg.get("base_url") or "https://api.megabull.in").rstrip("/")
    entry_plan = float(card.get("entry_level") or card.get("entry") or card.get("ltp") or 0)
    stop_plan = card.get("stop")
    tgt_plan = card.get("target")
    # Structure fallback: ~0.4% SL / 1.2% TGT if plan missing
    if stop_plan is None and entry_plan:
        stop_plan = round(entry_plan * 0.996, 2)
    if tgt_plan is None and entry_plan and stop_plan is not None:
        risk = max(0.05, entry_plan - float(stop_plan))
        tgt_plan = round(entry_plan + 3.0 * risk, 2)

    fill_px = entry_plan
    token = None
    sym_out = symbol
    broker_id = None
    push: dict[str, Any] = {"ok": True, "platform": platform}

    if platform == "megabull":
        if not api_key:
            return {"ok": False, "error": "MegaBull API key missing"}
        try:
            from megabull_client import place_order, resolve_equity_ltp
        except ImportError:
            from phone_desk.megabull_client import place_order, resolve_equity_ltp

        resolved = resolve_equity_ltp(api_key, symbol, base_url=base)
        if not resolved.get("ok"):
            return {"ok": False, "error": resolved.get("error"), "platform": "megabull"}
        token = resolved.get("instrument_token")
        sym_out = resolved.get("trading_symbol") or symbol
        if resolved.get("ltp") is not None:
            fill_px = float(resolved["ltp"])
        order_resp = place_order(
            api_key,
            instrument_token=str(token),
            qty=qty,
            side="BUY",
            order_type="MKT",
            duration=str(cfg.get("product") or "MIS"),
            price=0,
            base_url=base,
        )
        data = order_resp.get("data")
        push = {
            "ok": bool(order_resp.get("ok")),
            "platform": "megabull",
            "response": data,
            "error": order_resp.get("error"),
            "status": order_resp.get("status"),
            "url": f"{base}/api/order/buysell",
        }
        if isinstance(data, dict):
            broker_id = data.get("id") or data.get("orderId")
            try:
                if data.get("price") is not None and float(data["price"]) > 0:
                    fill_px = float(data["price"])
            except (TypeError, ValueError):
                pass
        if not push.get("ok"):
            # still log failed order
            pass
    elif platform == "local":
        push = {"ok": True, "platform": "local", "response": {"status": "simulated"}}
    else:
        return {"ok": False, "error": f"Equity auto-exec only for megabull/local (got {platform})"}

    # Recompute SL/TGT around live fill while keeping plan structure width when possible
    if stop_plan is not None and entry_plan:
        width = abs(float(entry_plan) - float(stop_plan))
        stop_px = round(fill_px - width, 2) if fill_px else float(stop_plan)
    else:
        stop_px = round(fill_px * 0.996, 2)
    if tgt_plan is not None and entry_plan:
        reward = abs(float(tgt_plan) - float(entry_plan))
        tgt_px = round(fill_px + max(reward, 3.0 * (fill_px - stop_px)), 2)
    else:
        tgt_px = round(fill_px + 3.0 * (fill_px - stop_px), 2)

    ts = _now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
    order_id = f"PEQ-{_now_ist().strftime('%Y%m%d%H%M%S')}-{uuid.uuid4().hex[:6]}"
    notional = fill_px * qty
    order = {
        "order_id": order_id,
        "broker_order_id": broker_id,
        "signal_id": sid,
        "timestamp_ist": ts,
        "platform": platform,
        "status": "SIMULATED" if platform == "local" else ("FILLED" if push.get("ok") else "PUSH_FAILED"),
        "push": {"ok": push.get("ok"), "error": push.get("error"), "response": push.get("response")},
        "symbol": sym_out,
        "instrument_token": token,
        "instrument_type": "EQUITY",
        "underlying": symbol,
        "action": "BUY",
        "side": "EQ",
        "qty": qty,
        "fill_premium": fill_px,  # stock fill price
        "premium_stop": stop_px,
        "premium_target": tgt_px,
        "entry_index": fill_px,
        "stop_index": stop_px,
        "target_index": tgt_px,
        "pattern": card.get("status") or card.get("pattern") or "EQUITY_ENTRY",
        "rr": 3,
    }
    book.setdefault("orders", []).append(order)

    position = None
    if push.get("ok") or platform == "local":
        book["cash"] = round(float(book.get("cash") or 0) - notional, 2)
        position = {
            "position_id": f"POS-{uuid.uuid4().hex[:8]}",
            "order_id": order_id,
            "broker_order_id": broker_id,
            "signal_id": sid,
            "opened_ist": ts,
            "status": "OPEN",
            "symbol": sym_out,
            "instrument_token": token,
            "instrument_type": "EQUITY",
            "underlying": symbol,
            "side": "EQ",
            "action": "BUY",
            "qty": qty,
            "entry_premium": fill_px,
            "premium_stop": stop_px,
            "premium_target": tgt_px,
            "entry_index": fill_px,
            "stop_index": stop_px,
            "target_index": tgt_px,
            "rr": 3,
            "pattern": order["pattern"],
            "platform": platform,
            "unrealized_pnl": 0.0,
            "mark_premium": fill_px,
            "auto_exit": bool(cfg.get("auto_exit", True)),
        }
        book.setdefault("positions", []).append(position)
        order["position_id"] = position["position_id"]

    save_book(book)
    return {
        "ok": bool(push.get("ok")) or platform == "local",
        "order": order,
        "position": position,
        "push": push,
        "book_cash": book.get("cash"),
        "error": None if (push.get("ok") or platform == "local") else push.get("error"),
    }


def execute_equity_cards(
    cards: list[dict[str, Any]],
    *,
    only_entry_zone: bool = True,
) -> list[dict[str, Any]]:
    """Auto-fire MegaBull 100-share buys for newly generated equity ENTRY_ZONE calls."""
    cfg = load_config()
    if not cfg.get("enabled", True) or not cfg.get("auto_execute_equity", True):
        return []
    out = []
    for c in cards or []:
        st = str(c.get("status") or "")
        if only_entry_zone and st != "ENTRY_ZONE":
            continue
        if st not in ("ENTRY_ZONE", "NEAR_ENTRY"):
            continue
        idea = {
            **c,
            "signal_id": c.get("signal_id")
            or f"EQ_{_now_ist().strftime('%Y%m%d')}_{c.get('symbol')}_{st}",
        }
        out.append(execute_equity_idea(idea, cfg=cfg, force=False))
    return out


def _megabull_exit_sell(p: dict[str, Any], cfg: dict[str, Any]) -> dict[str, Any]:
    """Market SELL on MegaBull to flatten a long option."""
    if (p.get("platform") or cfg.get("platform")) != "megabull":
        return {"ok": True, "skipped": True}
    if not cfg.get("auto_exit", True) and p.get("auto_exit") is False:
        return {"ok": True, "skipped": True}
    api_key = (cfg.get("api_key") or "").strip()
    if not api_key:
        return {"ok": False, "error": "no api key for exit"}
    try:
        from megabull_client import extract_ltp, get_ltp, place_order
    except ImportError:
        from phone_desk.megabull_client import extract_ltp, get_ltp, place_order

    base = (cfg.get("base_url") or "https://api.megabull.in").rstrip("/")
    token = p.get("instrument_token")
    if not token:
        return {"ok": False, "error": "missing instrument_token on position"}
    ltp_resp = get_ltp(api_key, str(token), base_url=base)
    ltp = extract_ltp(ltp_resp)
    sell = place_order(
        api_key,
        instrument_token=str(token),
        qty=int(p.get("qty") or 1),
        side="SELL",
        order_type="MKT",
        duration=str(cfg.get("product") or "MIS"),
        price=0,
        base_url=base,
    )
    return {
        "ok": bool(sell.get("ok")),
        "ltp": ltp,
        "response": sell.get("data"),
        "error": sell.get("error"),
        "status": sell.get("status"),
    }


def mark_positions(spots: dict[str, float] | None = None) -> dict[str, Any]:
    """Mark open positions; auto-exit on index/premium SL·TGT (MegaBull SELL MKT)."""
    cfg = load_config()
    book = load_book()
    spots = spots or {}
    closed_now = []
    still_open = []
    exit_errors = []

    for p in book.get("positions") or []:
        if p.get("status") != "OPEN":
            still_open.append(p)
            continue
        u = p.get("underlying")
        spot = spots.get(u) if u else None
        entry_i = float(p.get("entry_index") or 0)
        stop_i = float(p["stop_index"]) if p.get("stop_index") is not None else None
        tgt_i = float(p["target_index"]) if p.get("target_index") is not None else None
        side = p.get("side")
        outcome = None
        exit_spot = spot
        mark = float(p.get("mark_premium") or p.get("entry_premium") or 0)

        # Prefer live option LTP from MegaBull when token known
        if p.get("instrument_token") and (cfg.get("platform") == "megabull" or p.get("platform") == "megabull"):
            api_key = (cfg.get("api_key") or "").strip()
            if api_key:
                try:
                    from megabull_client import extract_ltp, get_ltp
                except ImportError:
                    from phone_desk.megabull_client import extract_ltp, get_ltp
                base = (cfg.get("base_url") or "https://api.megabull.in").rstrip("/")
                ltp = extract_ltp(get_ltp(api_key, str(p["instrument_token"]), base_url=base))
                if ltp is not None:
                    mark = float(ltp)

        if spot is not None and entry_i and mark == float(p.get("entry_premium") or 0):
            move = float(spot) - entry_i
            delta = 0.4
            if side == "PE":
                mark = float(p["entry_premium"]) - move * delta
            else:
                mark = float(p["entry_premium"]) + move * delta
            mark = max(0.05, round(mark, 2))

        p["mark_premium"] = round(float(mark), 2)
        p["unrealized_pnl"] = round((float(mark) - float(p["entry_premium"])) * int(p.get("qty") or 0), 2)

        if spot is not None:
            if side == "CE":
                if tgt_i is not None and spot >= tgt_i:
                    outcome = "HIT_TGT"
                elif stop_i is not None and spot <= stop_i:
                    outcome = "HIT_SL"
            elif side == "PE":
                if tgt_i is not None and spot <= tgt_i:
                    outcome = "HIT_TGT"
                elif stop_i is not None and spot >= stop_i:
                    outcome = "HIT_SL"
            elif side == "EQ" or p.get("instrument_type") == "EQUITY":
                # Long equity: stop/target are absolute share prices
                if tgt_i is not None and spot >= tgt_i:
                    outcome = "HIT_TGT"
                elif stop_i is not None and spot <= stop_i:
                    outcome = "HIT_SL"

        if outcome is None:
            if mark <= float(p.get("premium_stop") or 0):
                outcome = "HIT_SL"
            elif mark >= float(p.get("premium_target") or 1e18):
                outcome = "HIT_TGT"

        if outcome and cfg.get("auto_exit", True) and p.get("auto_exit", True):
            exit_push = _megabull_exit_sell(p, cfg)
            if not exit_push.get("ok") and not exit_push.get("skipped"):
                exit_errors.append(
                    {"position_id": p.get("position_id"), "error": exit_push.get("error")}
                )
                still_open.append(p)
                continue
            if exit_push.get("ltp") is not None:
                mark = float(exit_push["ltp"])
                p["mark_premium"] = mark
            p["exit_broker"] = exit_push.get("response")
            exit_prem = float(mark)
            pnl = round((exit_prem - float(p["entry_premium"])) * int(p.get("qty") or 0), 2)
            p["status"] = "CLOSED"
            p["outcome"] = outcome
            p["exit_premium"] = exit_prem
            p["exit_index"] = exit_spot
            p["closed_ist"] = _now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
            p["realized_pnl"] = pnl
            book["cash"] = round(float(book.get("cash") or 0) + exit_prem * int(p.get("qty") or 0), 2)
            book.setdefault("closed", []).append(p)
            closed_now.append(p)
        elif outcome and not cfg.get("auto_exit", True):
            # Book-only close when auto_exit off
            exit_prem = float(mark)
            pnl = round((exit_prem - float(p["entry_premium"])) * int(p.get("qty") or 0), 2)
            p["status"] = "CLOSED"
            p["outcome"] = outcome
            p["exit_premium"] = exit_prem
            p["exit_index"] = exit_spot
            p["closed_ist"] = _now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
            p["realized_pnl"] = pnl
            book["cash"] = round(float(book.get("cash") or 0) + exit_prem * int(p.get("qty") or 0), 2)
            book.setdefault("closed", []).append(p)
            closed_now.append(p)
        else:
            still_open.append(p)

    book["positions"] = still_open
    save_book(book)
    return {
        "open": len(still_open),
        "closed_now": len(closed_now),
        "cash": book.get("cash"),
        "closed": closed_now,
        "exit_errors": exit_errors,
    }


def close_position(position_id: str, *, reason: str = "MANUAL") -> dict[str, Any]:
    cfg = load_config()
    book = load_book()
    left = []
    closed = None
    for p in book.get("positions") or []:
        if p.get("position_id") == position_id and p.get("status") == "OPEN":
            exit_push = _megabull_exit_sell(p, {**cfg, "auto_exit": True})
            exit_prem = float(
                exit_push.get("ltp")
                if exit_push.get("ltp") is not None
                else p.get("mark_premium") or p.get("entry_premium") or 0
            )
            pnl = round((exit_prem - float(p["entry_premium"])) * int(p.get("qty") or 0), 2)
            p["status"] = "CLOSED"
            p["outcome"] = reason
            p["exit_premium"] = exit_prem
            p["exit_broker"] = exit_push.get("response")
            p["closed_ist"] = _now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
            p["realized_pnl"] = pnl
            book["cash"] = round(float(book.get("cash") or 0) + exit_prem * int(p.get("qty") or 0), 2)
            book.setdefault("closed", []).append(p)
            closed = p
        else:
            left.append(p)
    book["positions"] = left
    save_book(book)
    return {"ok": closed is not None, "position": closed, "cash": book.get("cash")}


def summary() -> dict[str, Any]:
    cfg = load_config()
    book = load_book()
    closed = book.get("closed") or []
    wins = [c for c in closed if c.get("outcome") == "HIT_TGT" or float(c.get("realized_pnl") or 0) > 0]
    losses = [c for c in closed if c.get("outcome") == "HIT_SL" or float(c.get("realized_pnl") or 0) < 0]
    realized = sum(float(c.get("realized_pnl") or 0) for c in closed)
    unreal = sum(float(p.get("unrealized_pnl") or 0) for p in book.get("positions") or [])
    start = float(book.get("starting_capital") or cfg.get("starting_capital") or 100000)
    return {
        "platform": cfg.get("platform"),
        "platform_label": PLATFORMS.get(cfg.get("platform") or "local", {}).get("label"),
        "enabled": cfg.get("enabled", True),
        "auto_execute": bool(cfg.get("auto_execute")),
        "auto_exit": bool(cfg.get("auto_exit", True)),
        "lots": int(cfg.get("lots") or 1),
        "cash": book.get("cash"),
        "starting_capital": start,
        "open_positions": len(book.get("positions") or []),
        "closed_trades": len(closed),
        "wins": len(wins),
        "losses": len(losses),
        "realized_pnl": round(realized, 2),
        "unrealized_pnl": round(unreal, 2),
        "equity": round(float(book.get("cash") or 0) + unreal, 2),
        "positions": book.get("positions") or [],
        "closed": list(reversed(closed[-20:])),
        "orders": list(reversed((book.get("orders") or [])[-20:])),
        "config": {
            "base_url": cfg.get("base_url"),
            "webhook_url": cfg.get("webhook_url"),
            "strategy_name": cfg.get("strategy_name"),
            "has_api_key": bool(cfg.get("api_key")),
        },
    }


def test_connection(cfg: dict[str, Any] | None = None) -> dict[str, Any]:
    cfg = cfg or load_config()
    platform = cfg.get("platform") or "local"
    if platform == "local":
        return {"ok": True, "platform": "local", "message": "Local paper book ready — no network needed."}
    if platform == "megabull":
        try:
            from megabull_client import test_auth
        except ImportError:
            from phone_desk.megabull_client import test_auth
        base = (cfg.get("base_url") or "https://api.megabull.in").rstrip("/")
        return test_auth((cfg.get("api_key") or "").strip(), base_url=base)
    if platform == "openalgo":
        base = (cfg.get("base_url") or "").rstrip("/")
        if not base:
            return {"ok": False, "message": "Set OpenAlgo base URL (e.g. http://127.0.0.1:5000)"}
        if not cfg.get("api_key"):
            return {"ok": False, "message": "Set OpenAlgo API key"}
        try:
            req = request.Request(base + "/", method="GET")
            with request.urlopen(req, timeout=5) as resp:
                return {
                    "ok": True,
                    "platform": "openalgo",
                    "message": f"OpenAlgo host reachable ({resp.status}). Paper orders will POST placeorder.",
                }
        except Exception as e:
            return {
                "ok": False,
                "platform": "openalgo",
                "message": f"Cannot reach OpenAlgo at {base}: {e}",
            }
    url = (cfg.get("webhook_url") or "").strip()
    if not url:
        return {"ok": False, "message": "Set webhook URL"}
    return {"ok": True, "platform": "webhook", "message": f"Webhook set → {url} (orders POST JSON tickets)."}
