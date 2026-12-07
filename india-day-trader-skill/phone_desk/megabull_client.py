"""MegaBull paper trading API client — https://trade.megabull.in

Docs: https://megabull.in/paper-trading-api-india.html
Base: https://api.megabull.in  · Auth header: api-key

This is virtual/paper capital with live LTP — not real-money brokerage.
"""

from __future__ import annotations

import csv
import io
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib import error, request
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
CACHE_DIR = TRADER / "megabull_cache"
INSTRUMENTS_CSV = CACHE_DIR / "instruments.csv"
INSTRUMENTS_META = CACHE_DIR / "instruments_meta.json"

DEFAULT_BASE = "https://api.megabull.in"
CACHE_TTL_SEC = 6 * 3600  # refresh instrument file every 6h


def _now_ist() -> datetime:
    return datetime.now(IST)


class MegabullError(RuntimeError):
    pass


def _req(
    method: str,
    url: str,
    *,
    api_key: str,
    body: dict[str, Any] | list[Any] | None = None,
    timeout: float = 20.0,
) -> dict[str, Any]:
    data = None
    headers = {
        "api-key": api_key,
        "Accept": "application/json",
        "User-Agent": "IndiaTradeDesk/1.0",
    }
    if body is not None:
        data = json.dumps(body).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = request.Request(url, data=data, headers=headers, method=method.upper())
    try:
        with request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                parsed: Any = json.loads(raw) if raw else {}
            except Exception:
                parsed = {"raw": raw}
            return {"ok": True, "status": getattr(resp, "status", 200), "data": parsed}
    except error.HTTPError as e:
        raw = e.read().decode("utf-8", errors="replace") if e.fp else str(e)
        try:
            parsed = json.loads(raw)
        except Exception:
            parsed = {"raw": raw}
        return {
            "ok": False,
            "status": e.code,
            "data": parsed,
            "error": _err_message(parsed) or str(e),
        }
    except Exception as e:
        return {"ok": False, "status": None, "data": None, "error": str(e)}


def _err_message(parsed: Any) -> str:
    if not isinstance(parsed, dict):
        return str(parsed or "")
    msg = parsed.get("message")
    if isinstance(msg, list):
        return "; ".join(str(x) for x in msg)
    if msg:
        return str(msg)
    return str(parsed.get("error") or parsed.get("raw") or "")


def get_user(api_key: str, base_url: str = DEFAULT_BASE) -> dict[str, Any]:
    return _req("GET", f"{base_url.rstrip('/')}/api/user/my", api_key=api_key)


def get_ltp(api_key: str, instrument_token: str, base_url: str = DEFAULT_BASE) -> dict[str, Any]:
    tok = str(instrument_token).strip()
    return _req("GET", f"{base_url.rstrip('/')}/api/marketwatch/ltp/{tok}", api_key=api_key)


def get_positions(api_key: str, base_url: str = DEFAULT_BASE) -> dict[str, Any]:
    return _req("GET", f"{base_url.rstrip('/')}/api/position/my", api_key=api_key)


def get_orders(api_key: str, base_url: str = DEFAULT_BASE) -> dict[str, Any]:
    return _req("GET", f"{base_url.rstrip('/')}/api/order/my", api_key=api_key)


def place_order(
    api_key: str,
    *,
    instrument_token: str,
    qty: int,
    side: str,
    order_type: str = "MKT",
    duration: str = "MIS",
    price: float = 0.0,
    trigger_price: float | None = None,
    base_url: str = DEFAULT_BASE,
) -> dict[str, Any]:
    """POST /api/order/buysell — type BUY/SELL, orderType LIMIT|MKT|SL."""
    payload: dict[str, Any] = {
        "instrumentToken": str(instrument_token),
        "qty": int(qty),
        "type": str(side).upper(),  # BUY / SELL
        "duration": duration,
        "orderType": order_type,
        "price": float(price or 0),
    }
    if order_type == "SL" and trigger_price is not None:
        payload["triggerPrice"] = float(trigger_price)
    return _req(
        "POST",
        f"{base_url.rstrip('/')}/api/order/buysell",
        api_key=api_key,
        body=payload,
    )


def extract_ltp(ltp_resp: dict[str, Any]) -> float | None:
    if not ltp_resp.get("ok"):
        return None
    data = ltp_resp.get("data")
    if isinstance(data, (int, float)):
        return float(data)
    if isinstance(data, dict):
        for k in ("ltp", "lastPrice", "last_price", "price", "LTP", "close"):
            if data.get(k) is not None:
                try:
                    return float(data[k])
                except (TypeError, ValueError):
                    pass
        # nested
        for v in data.values():
            if isinstance(v, (int, float)):
                return float(v)
            if isinstance(v, dict):
                for k in ("ltp", "lastPrice", "price"):
                    if v.get(k) is not None:
                        try:
                            return float(v[k])
                        except (TypeError, ValueError):
                            pass
    return None


def refresh_instruments(api_key: str, base_url: str = DEFAULT_BASE, force: bool = False) -> Path:
    CACHE_DIR.mkdir(parents=True, exist_ok=True)
    if INSTRUMENTS_CSV.exists() and INSTRUMENTS_META.exists() and not force:
        try:
            meta = json.loads(INSTRUMENTS_META.read_text(encoding="utf-8"))
            age = time.time() - float(meta.get("fetched_at") or 0)
            if age < CACHE_TTL_SEC and INSTRUMENTS_CSV.stat().st_size > 100:
                return INSTRUMENTS_CSV
        except Exception:
            pass

    meta_resp = _req(
        "GET",
        f"{base_url.rstrip('/')}/api/marketwatch/instruments",
        api_key=api_key,
    )
    if not meta_resp.get("ok"):
        raise MegabullError(meta_resp.get("error") or "instruments endpoint failed")
    data = meta_resp.get("data") or {}
    download_url = data.get("downloadUrl") or data.get("download_url")
    if not download_url:
        # try redirect endpoint
        download_url = f"{base_url.rstrip('/')}/api/marketwatch/instruments?redirect=true"

    req = request.Request(
        download_url,
        headers={"api-key": api_key, "User-Agent": "IndiaTradeDesk/1.0"},
        method="GET",
    )
    with request.urlopen(req, timeout=60) as resp:
        raw = resp.read()
    INSTRUMENTS_CSV.write_bytes(raw)
    INSTRUMENTS_META.write_text(
        json.dumps(
            {
                "fetched_at": time.time(),
                "downloadUrl": download_url,
                "bytes": len(raw),
                "asof_ist": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    return INSTRUMENTS_CSV


def _parse_instruments(path: Path) -> list[dict[str, str]]:
    text = path.read_text(encoding="utf-8", errors="replace")
    # strip BOM
    if text.startswith("\ufeff"):
        text = text[1:]
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    for row in reader:
        # normalize keys
        norm = {str(k).strip().strip('"'): (v or "").strip().strip('"') for k, v in row.items() if k}
        # common aliases
        ts = (
            norm.get("tradingSymbol")
            or norm.get("tradingsymbol")
            or norm.get("TradingSymbol")
            or norm.get("symbol")
            or ""
        )
        name = norm.get("instrumentName") or norm.get("name") or ""
        tok = (
            norm.get("instrumentToken")
            or norm.get("instrument_token")
            or norm.get("token")
            or ""
        )
        if tok:
            rows.append({"tradingSymbol": ts, "instrumentName": name, "instrumentToken": tok})
    return rows


def _month_codes(expiry: str) -> list[str]:
    """Return possible month tokens for an expiry date string."""
    try:
        d = datetime.strptime(str(expiry)[:10], "%Y-%m-%d")
    except Exception:
        return []
    # NSE/MegaBull weekly: YY + month letter (O/N/D for Oct/Nov/Dec, else 1-9) + DD → 26D08
    m_letter = {10: "O", 11: "N", 12: "D"}.get(d.month, str(d.month))
    yy, dd = d.strftime("%y"), d.strftime("%d")
    mon = d.strftime("%b").upper()
    return [
        f"{yy}{m_letter}{dd}",  # 26D08 (MegaBull Nifty/Sensex weekly)
        f"{dd}{mon}{yy}",  # 08DEC26
        f"{yy}{mon}{dd}",  # 26DEC08
        f"{yy}{mon}",  # 26DEC (BankNifty monthly-ish)
        d.strftime("%d%b%y").upper(),
        d.strftime("%d%b%Y").upper(),
        d.strftime("%y%b").upper(),
        d.strftime("%b%y").upper(),
        d.strftime("%b%Y").upper(),
        mon,  # DEC
        f"{dd} {mon}",  # 08 DEC in instrumentName
        d.strftime("%y%m%d"),
        d.strftime("%Y%m%d"),
        d.strftime("%d%m%y"),
    ]


def _is_option_row(row: dict[str, str], strike_s: str, opt: str) -> bool:
    """True only for real CE/PE contracts (avoid 'NIFTY FIN SERVICE' matching CE)."""
    ts = (row.get("tradingSymbol") or "").upper().replace(" ", "")
    name = (row.get("instrumentName") or "").upper()
    if re.search(rf"{re.escape(strike_s)}{opt}$", ts):
        return True
    if re.search(rf"{re.escape(strike_s)}\s*{opt}\b", name):
        return True
    return False


def _parse_name_expiry(name: str) -> datetime | None:
    """Parse 'NIFTY 08 DEC 25900 PE' → datetime(year-guess, 12, 8)."""
    m = re.search(r"\b(\d{1,2})\s+([A-Z]{3})\s+\d+\s+(?:CE|PE)\b", (name or "").upper())
    if not m:
        return None
    day = int(m.group(1))
    mon = m.group(2)
    try:
        # Prefer current IST year; if month already passed far, still OK for Dec 2026 session
        year = _now_ist().year
        return datetime.strptime(f"{day:02d}{mon}{year}", "%d%b%Y")
    except Exception:
        return None


def find_option_instrument(
    api_key: str,
    *,
    underlying: str,
    strike: int | float | str,
    side: str,
    expiry: str,
    base_url: str = DEFAULT_BASE,
    force_refresh: bool = False,
) -> dict[str, Any] | None:
    """Match CE/PE row in Megabull instruments CSV (exact expiry day preferred)."""
    path = refresh_instruments(api_key, base_url=base_url, force=force_refresh)
    rows = _parse_instruments(path)
    u = str(underlying).upper().replace(" ", "")
    opt = str(side).upper().replace("CE+PE", "CE")
    if opt not in ("CE", "PE"):
        return None
    strike_s = str(int(float(strike)))
    try:
        want = datetime.strptime(str(expiry)[:10], "%Y-%m-%d")
    except Exception:
        want = None
    day_token = want.strftime("%d %b").upper() if want else ""  # 08 DEC
    weekly_code = ""
    if want:
        m_letter = {10: "O", 11: "N", 12: "D"}.get(want.month, str(want.month))
        weekly_code = f"{want.strftime('%y')}{m_letter}{want.strftime('%d')}"  # 26D08

    def _underlying_ok(ts: str, name: str) -> bool:
        blob = f"{ts} {name}".upper().replace(" ", "")
        if u == "NIFTY":
            if blob.startswith("BANKNIFTY") or blob.startswith("FINNIFTY") or "NIFTYNXT" in blob:
                return False
            if "FINSERVICE" in blob:
                return False
            return blob.startswith("NIFTY") or name.strip().upper().startswith("NIFTY ")
        return blob.startswith(u) or name.strip().upper().startswith(u + " ")

    candidates: list[tuple[int, dict[str, str]]] = []
    for row in rows:
        ts = (row.get("tradingSymbol") or "").upper().replace(" ", "")
        name = (row.get("instrumentName") or "").upper()
        if not _is_option_row(row, strike_s, opt):
            continue
        if not _underlying_ok(ts, name):
            continue
        sc = 50
        # Exact day in name ("08 DEC") or weekly code in symbol
        if day_token and day_token in name:
            sc += 40
        if weekly_code and weekly_code in ts:
            sc += 40
        # Month-only soft match (weaker — avoids picking wrong weekly)
        elif want and want.strftime("%b").upper() in name:
            sc += 5
        exp_dt = _parse_name_expiry(name)
        if want and exp_dt:
            # Prefer closest expiry on/after wanted; penalize far mismatch
            delta = abs((exp_dt.date() - want.date()).days)
            sc += max(0, 30 - delta)
        candidates.append((sc, row))

    if not candidates:
        return None
    candidates.sort(key=lambda x: x[0], reverse=True)
    best_sc, best = candidates[0]
    # Require at least underlying+strike+CE/PE; prefer exact day (≥90)
    if best_sc >= 90:
        return best
    # If no exact day, pick nearest future expiry for this strike from candidates
    if want:
        dated = []
        for sc, row in candidates:
            exp_dt = _parse_name_expiry(row.get("instrumentName") or "")
            if not exp_dt:
                continue
            days = (exp_dt.date() - want.date()).days
            # Prefer same-or-next listed expiry (not past if possible)
            dated.append((abs(days) if days >= -1 else 999 + abs(days), abs(days), row))
        if dated:
            dated.sort(key=lambda x: (x[0], x[1]))
            return dated[0][2]
    return best if best_sc >= 50 else None


def find_equity_instrument(
    api_key: str,
    symbol: str,
    *,
    base_url: str = DEFAULT_BASE,
    force_refresh: bool = False,
) -> dict[str, Any] | None:
    """Match cash equity row (e.g. RELIANCE) in Megabull instruments CSV."""
    path = refresh_instruments(api_key, base_url=base_url, force=force_refresh)
    rows = _parse_instruments(path)
    sym = str(symbol or "").upper().strip().replace("NSE:", "").replace("BSE:", "")
    if not sym:
        return None
    def _looks_like_option(ts: str) -> bool:
        # RELIANCE ends with "CE" as letters — require digit before CE/PE
        return bool(re.search(r"\d(CE|PE)$", ts)) or bool(re.search(r"\d{2}([A-Z]|O|N|D)\d{2}\d+(CE|PE)$", ts))

    # Exact tradingSymbol first
    for row in rows:
        ts = (row.get("tradingSymbol") or "").upper().strip()
        name = (row.get("instrumentName") or "").upper().strip()
        if ts == sym or name == sym:
            if _looks_like_option(ts):
                continue
            if any(x in ts for x in ("NIFTY", "SENSEX", "BANKNIFTY")) and ts != sym:
                continue
            return row
    # Soft: symbol as prefix of name without spaces
    for row in rows:
        ts = (row.get("tradingSymbol") or "").upper().replace(" ", "")
        if ts == sym.replace(" ", "") and not _looks_like_option(ts):
            return row
    return None


def resolve_equity_ltp(
    api_key: str,
    symbol: str,
    *,
    base_url: str = DEFAULT_BASE,
) -> dict[str, Any]:
    inst = find_equity_instrument(api_key, symbol, base_url=base_url)
    if not inst:
        return {"ok": False, "error": f"No MegaBull equity instrument for {symbol}"}
    token = inst["instrumentToken"]
    ltp = extract_ltp(get_ltp(api_key, token, base_url=base_url))
    return {
        "ok": True,
        "instrument": inst,
        "instrument_token": token,
        "trading_symbol": inst.get("tradingSymbol"),
        "ltp": ltp,
    }


def premium_levels_from_ltp(
    ltp: float,
    min_rr: float = 3.0,
    *,
    entry_index: float | None = None,
    stop_index: float | None = None,
    target_index: float | None = None,
) -> tuple[float, float, float]:
    """Live LTP entry; SL/TGT from index structure when available (else soft fallback)."""
    entry = round(float(ltp), 2)
    if entry_index is not None and stop_index is not None:
        try:
            try:
                from index_strategy import premium_from_structure
            except ImportError:
                from phone_desk.index_strategy import premium_from_structure

            stop, tgt, _meta = premium_from_structure(
                entry,
                entry_index=float(entry_index),
                stop_index=float(stop_index),
                target_index=float(target_index) if target_index is not None else None,
                min_rr=min_rr,
            )
            return entry, stop, tgt
        except Exception:
            pass
    # Fallback only if structure missing — still not a huge flat cut
    stop = round(entry * 0.88, 2)
    risk = max(0.05, entry - stop)
    tgt = round(entry + min_rr * risk, 2)
    return entry, stop, tgt


def enrich_idea_live(
    api_key: str,
    idea: dict[str, Any],
    *,
    base_url: str = DEFAULT_BASE,
    min_rr: float = 3.0,
) -> dict[str, Any]:
    """Live MegaBull LTP + structure-based premium SL/TGT from index S/R."""
    out = dict(idea)
    resolved = resolve_and_ltp(api_key, out, base_url=base_url)
    if not resolved.get("ok"):
        out["live_ok"] = False
        out["live_error"] = resolved.get("error")
        return out
    inst = resolved.get("instrument") or {}
    ltp = resolved.get("ltp")
    if ltp is None or float(ltp) <= 0:
        out["live_ok"] = False
        out["live_error"] = "MegaBull LTP unavailable"
        out["trading_symbol"] = inst.get("tradingSymbol")
        out["instrument_name"] = inst.get("instrumentName")
        out["instrument_token"] = resolved.get("instrument_token")
        return out
    entry, stop, tgt = premium_levels_from_ltp(
        float(ltp),
        min_rr=min_rr,
        entry_index=out.get("entry_index") or out.get("spot"),
        stop_index=out.get("stop_index"),
        target_index=out.get("target_index") or out.get("target_3"),
    )
    name = inst.get("instrumentName") or ""
    exp_dt = _parse_name_expiry(name)
    out.update(
        {
            "live_ok": True,
            "trading_symbol": inst.get("tradingSymbol"),
            "instrument_name": name,
            "instrument_token": resolved.get("instrument_token"),
            "premium_entry": entry,
            "premium_stop": stop,
            "premium_target": tgt,
            "premium_source": "structure_sr+megabull_ltp",
            "live_ltp": entry,
        }
    )
    if exp_dt:
        out["expiry"] = exp_dt.strftime("%Y-%m-%d")
        out["expiry_label"] = exp_dt.strftime("%d %b %Y").upper()
    return out


def resolve_and_ltp(
    api_key: str,
    idea: dict[str, Any],
    *,
    base_url: str = DEFAULT_BASE,
) -> dict[str, Any]:
    """Find option token + live LTP for a generated call."""
    inst = find_option_instrument(
        api_key,
        underlying=str(idea.get("underlying") or ""),
        strike=idea.get("strike") or 0,
        side=str(idea.get("side") or "CE"),
        expiry=str(idea.get("expiry") or ""),
        base_url=base_url,
    )
    if not inst:
        return {
            "ok": False,
            "error": (
                f"No Megabull instrument for {idea.get('underlying')} "
                f"{idea.get('strike')}{idea.get('side')} exp {idea.get('expiry')}. "
                "Refresh instruments / check expiry listing."
            ),
        }
    token = inst["instrumentToken"]
    ltp_resp = get_ltp(api_key, token, base_url=base_url)
    ltp = extract_ltp(ltp_resp)
    return {
        "ok": True,
        "instrument": inst,
        "instrument_token": token,
        "ltp": ltp,
        "ltp_raw": ltp_resp,
        "fallback_premium": idea.get("premium_entry"),
    }


def test_auth(api_key: str, base_url: str = DEFAULT_BASE) -> dict[str, Any]:
    if not api_key:
        return {"ok": False, "message": "Paste your MegaBull API key (Profile → Generate API key)."}
    user = get_user(api_key, base_url=base_url)
    if not user.get("ok"):
        return {
            "ok": False,
            "message": user.get("error") or "Auth failed — key invalid/expired (keys last ~1 month).",
            "raw": user.get("data"),
        }
    data = user.get("data") or {}
    # try refresh instruments lightly
    try:
        refresh_instruments(api_key, base_url=base_url, force=False)
        inst_ok = True
        inst_msg = "instruments cache ready"
    except Exception as e:
        inst_ok = False
        inst_msg = f"instruments: {e}"
    bal = None
    if isinstance(data, dict):
        for k in ("virtualMoney", "virtual_money", "balance", "funds", "money"):
            if data.get(k) is not None:
                bal = data.get(k)
                break
        # nested user object
        if bal is None:
            for v in data.values():
                if isinstance(v, dict):
                    for k in ("virtualMoney", "balance", "funds"):
                        if v.get(k) is not None:
                            bal = v.get(k)
                            break
    return {
        "ok": True,
        "message": (
            f"Connected to MegaBull · virtual bal≈{bal} · {inst_msg}. "
            "Paper only (live LTP, virtual money) — https://trade.megabull.in"
        ),
        "user": data,
        "instruments_ok": inst_ok,
        "balance": bal,
    }
