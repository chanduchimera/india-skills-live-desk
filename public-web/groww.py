"""Free live option chain and index prices from Groww's public web API (no login, no API key).

Used when no broker is connected: live premiums, open interest, volume and live index levels.
Unofficial endpoints, so every caller must cope with this returning None.
"""

from __future__ import annotations

import json
import time as _time
import urllib.request
from typing import Any

SLUG = {"NIFTY": "nifty", "BANKNIFTY": "nifty-bank", "SENSEX": "sp-bse-sensex"}
INDEX_QUOTE = {"NIFTY": ("NSE", "NIFTY"), "BANKNIFTY": ("NSE", "BANKNIFTY"), "SENSEX": ("BSE", "SENSEX"),
               "INDIAVIX": ("NSE", "INDIAVIX")}
CHAIN_URL = "https://groww.in/v1/api/option_chain_service/v1/option_chain/derivatives/{slug}"
QUOTE_URL = ("https://groww.in/v1/api/stocks_data/v1/accord_points/exchange/{ex}/segment/CASH/"
             "latest_indices_ohlc/{sym}")
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/124 Safari/537.36",
           "Accept": "application/json", "Referer": "https://groww.in/options"}
CHAIN_TTL = 30.0
QUOTE_TTL = 15.0

_CHAINS: dict[str, tuple[float, dict[str, Any] | None]] = {}
_QUOTES: dict[str, tuple[float, dict[str, Any] | None]] = {}
_last_error: dict[str, str] = {}


def _get(url: str) -> Any:
    req = urllib.request.Request(url, headers=HEADERS)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.load(r)


def _side(o: dict[str, Any] | None) -> dict[str, Any] | None:
    if not o:
        return None
    return {"ltp": o.get("ltp"), "oi": o.get("openInterest") or 0, "prev_oi": o.get("prevOpenInterest") or 0,
            "volume": o.get("volume") or 0, "buy_qty": o.get("totalBuyQty") or 0,
            "sell_qty": o.get("totalSellQty") or 0, "contract": o.get("growwContractId"),
            "lot": o.get("marketLot")}


def chain(name: str, expiry: str | None = None) -> dict[str, Any] | None:
    """Option chain for one expiry (YYYY-MM-DD; None = nearest). Strikes in index points."""
    key = f"{name}|{expiry or ''}"
    hit = _CHAINS.get(key)
    if hit and _time.time() - hit[0] < CHAIN_TTL:
        return hit[1]
    out: dict[str, Any] | None = None
    try:
        url = CHAIN_URL.format(slug=SLUG[name]) + (f"?expiry={expiry}" if expiry else "")
        d = _get(url)
        oc = d["optionChain"]
        exp = (oc.get("expiryDetailsDto") or {})
        rows = []
        for r in oc.get("optionChains") or []:
            rows.append({"strike": (r.get("strikePrice") or 0) / 100,
                         "ce": _side(r.get("callOption")), "pe": _side(r.get("putOption"))})
        live = d.get("livePrice") or {}
        out = {"expiry": exp.get("currentExpiry"), "expiries": exp.get("expiryDates") or [],
               "lot": exp.get("expiryLotSize"), "spot": live.get("value"), "rows": rows}
        _last_error.pop("chain", None)
    except Exception as e:  # noqa: BLE001
        _last_error["chain"] = str(e)[:160]
    _CHAINS[key] = (_time.time(), out)
    return out


def index_quote(name: str) -> dict[str, Any] | None:
    hit = _QUOTES.get(name)
    if hit and _time.time() - hit[0] < QUOTE_TTL:
        return hit[1]
    out = None
    try:
        ex, sym = INDEX_QUOTE[name]
        d = _get(QUOTE_URL.format(ex=ex, sym=sym))
        if d.get("value"):
            out = {"ltp": d["value"], "prev_close": d.get("close"), "change_pct": d.get("dayChangePerc"),
                   "open": d.get("open"), "high": d.get("high"), "low": d.get("low"), "vwap": d.get("vwapPrice")}
        _last_error.pop("quote", None)
    except Exception as e:  # noqa: BLE001
        _last_error["quote"] = str(e)[:160]
    _QUOTES[name] = (_time.time(), out)
    return out


STOCK_URL = "https://groww.in/v1/api/stocks_data/v1/accord_points/exchange/NSE/segment/CASH/latest_prices_ohlc/{sym}"


def stock_ltp(symbols: list[str]) -> dict[str, float]:
    """NSE stock last prices, one request per symbol (run in parallel, max 60 symbols)."""
    from concurrent.futures import ThreadPoolExecutor

    syms = [s.strip().upper() for s in symbols if s and s.strip()][:60]

    def one(sym: str) -> tuple[str, float | None]:
        try:
            d = _get(STOCK_URL.format(sym=urllib.request.quote(sym)))
            return sym, float(d["ltp"]) if d.get("ltp") is not None else None
        except Exception as e:  # noqa: BLE001
            _last_error["stock"] = f"{sym}: {str(e)[:100]}"
            return sym, None

    with ThreadPoolExecutor(max_workers=8) as ex:
        return {s: p for s, p in ex.map(one, syms) if p is not None}


def ltp_fetcher() -> Any:
    """Drop-in for options.plan's ltp_fetch: {upstox instrument key: live premium}."""
    extra: dict[str, dict[str, Any]] = {}

    def fetch(contracts: list[dict[str, Any]]) -> dict[str, float]:
        out: dict[str, float] = {}
        by_exp: dict[tuple[str, str], list[dict[str, Any]]] = {}
        for c in contracts:
            by_exp.setdefault((c["index"], c["expiry"].strftime("%Y-%m-%d")), []).append(c)
        for (name, exp), cs in by_exp.items():
            ch = chain(name, exp)
            if not ch or ch.get("expiry") != exp:
                continue
            by_strike = {r["strike"]: r for r in ch["rows"]}
            for c in cs:
                row = by_strike.get(float(c["strike"]))
                side = (row or {}).get("ce" if c["type"] == "CE" else "pe")
                if side and side.get("ltp"):
                    out[c["key"]] = float(side["ltp"])
                    extra[c["key"]] = side
        return out

    fetch.source_name = "Groww (free, no login)"  # type: ignore[attr-defined]
    fetch.extra = extra  # type: ignore[attr-defined]
    return fetch


def status() -> dict[str, Any]:
    ch = chain("NIFTY")
    q = index_quote("NIFTY")
    return {"provider": "Groww public API", "option_chain": bool(ch and ch["rows"]),
            "index_quote": bool(q), "nifty": q.get("ltp") if q else None, "errors": dict(_last_error)}
