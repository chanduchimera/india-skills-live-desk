"""Upstox API helpers (login + live LTP). No order placement."""

from __future__ import annotations

import csv
import gzip
import io
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

AUTH_DIALOG = "https://api.upstox.com/v2/login/authorization/dialog"
TOKEN_URL = "https://api.upstox.com/v2/login/authorization/token"
LTP_URL = "https://api.upstox.com/v3/market-quote/ltp"
INSTRUMENTS_NSE = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.csv.gz"

_CACHE: dict[str, Any] = {"map": {}, "fetched_at": 0.0}


def login_url(api_key: str, redirect_uri: str, state: str = "upstox") -> str:
    q = urllib.parse.urlencode(
        {
            "response_type": "code",
            "client_id": api_key,
            "redirect_uri": redirect_uri,
            "state": state,
        }
    )
    return f"{AUTH_DIALOG}?{q}"


def _request(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    form: dict[str, str] | None = None,
    timeout: int = 30,
) -> Any:
    data = None
    hdrs = {"User-Agent": "india-public-web/1.0", "Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        hdrs["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(detail)
        except json.JSONDecodeError:
            parsed = {"message": detail}
        msg = parsed.get("message") or parsed.get("error") or str(e)
        if isinstance(parsed.get("errors"), list) and parsed["errors"]:
            msg = parsed["errors"][0].get("message") or msg
        raise RuntimeError(msg) from e
    if not body:
        return {}
    return json.loads(body)


def exchange_token(api_key: str, api_secret: str, code: str, redirect_uri: str) -> dict[str, Any]:
    raw = _request(
        "POST",
        TOKEN_URL,
        form={
            "code": code,
            "client_id": api_key,
            "client_secret": api_secret,
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code",
        },
    )
    # Token endpoint returns fields at top level (and sometimes nested).
    if isinstance(raw, dict) and raw.get("access_token"):
        return raw
    if isinstance(raw, dict) and isinstance(raw.get("data"), dict):
        return raw["data"]
    raise RuntimeError("No access_token from Upstox")


def get_ltp(access_token: str, instrument_keys: list[str]) -> dict[str, Any]:
    if not instrument_keys:
        return {}
    q = urllib.parse.urlencode({"instrument_key": ",".join(instrument_keys)})
    raw = _request(
        "GET",
        f"{LTP_URL}?{q}",
        headers={"Authorization": f"Bearer {access_token}"},
    )
    if isinstance(raw, dict) and raw.get("status") == "error":
        raise RuntimeError(raw.get("message") or "Upstox LTP failed")
    return (raw or {}).get("data") or {}


def ensure_symbol_map(cache_path: Path | None = None) -> dict[str, str]:
    """trading_symbol -> instrument_key for NSE EQ."""
    now = time.time()
    if _CACHE["map"] and now - float(_CACHE["fetched_at"]) < 24 * 3600:
        return _CACHE["map"]

    text = None
    if cache_path and cache_path.is_file() and now - cache_path.stat().st_mtime < 24 * 3600:
        text = cache_path.read_text(encoding="utf-8", errors="replace")
    else:
        req = urllib.request.Request(INSTRUMENTS_NSE, headers={"User-Agent": "india-public-web/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            raw = resp.read()
        text = gzip.GzipFile(fileobj=io.BytesIO(raw)).read().decode("utf-8", errors="replace")
        if cache_path:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            cache_path.write_text(text, encoding="utf-8")

    mapping: dict[str, str] = {}
    reader = csv.DictReader(io.StringIO(text))
    for row in reader:
        exch = (row.get("exchange") or row.get("Exchange") or "").upper()
        itype = (row.get("instrument_type") or row.get("instrumenttype") or row.get("Instrument Type") or "").upper()
        sym = (row.get("tradingsymbol") or row.get("trading_symbol") or row.get("Trading Symbol") or "").upper()
        key = row.get("instrument_key") or row.get("instrumentKey") or row.get("Instrument Key") or ""
        if not sym or not key:
            continue
        # Prefer equity cash segment
        if exch and exch not in ("NSE", "NSE_EQ"):
            continue
        if itype and itype not in ("EQ", "EQUITY", ""):
            # Many NSE rows are EQ; keep EQ / blank
            if "EQ" not in itype and itype not in ("",):
                continue
        # Keep first EQ-like mapping
        if sym not in mapping:
            mapping[sym] = key

    _CACHE["map"] = mapping
    _CACHE["fetched_at"] = now
    return mapping


def symbols_to_keys(symbols: list[str], cache_path: Path | None = None) -> tuple[list[str], dict[str, str]]:
    """Returns (keys, key->symbol)."""
    mapping = ensure_symbol_map(cache_path)
    keys: list[str] = []
    reverse: dict[str, str] = {}
    for s in symbols:
        sym = s.strip().upper()
        if not sym:
            continue
        key = mapping.get(sym)
        if not key:
            # Fallback guess used by some Upstox samples (may fail for some names)
            key = f"NSE_EQ|{sym}"
        keys.append(key)
        reverse[key] = sym
        # Also map alternate response keys like NSE_EQ:SYM
        reverse[f"NSE_EQ:{sym}"] = sym
    return keys, reverse


def normalize_ltp_map(raw: dict[str, Any], key_to_symbol: dict[str, str] | None = None) -> dict[str, float]:
    out: dict[str, float] = {}
    key_to_symbol = key_to_symbol or {}
    for key, val in (raw or {}).items():
        if not isinstance(val, dict):
            continue
        price = val.get("last_price")
        if price is None:
            continue
        sym = key_to_symbol.get(key)
        if not sym:
            # Response keys often look like NSE_EQ:RELIANCE
            if ":" in key:
                sym = key.split(":", 1)[-1].upper()
            elif "|" in key:
                sym = key_to_symbol.get(key) or key.split("|", 1)[-1].upper()
            else:
                sym = str(key).upper()
        out[sym] = float(price)
    return out


def to_kite_style_ltp(prices: dict[str, float]) -> dict[str, Any]:
    """Shape skills expect from --kite-ltp files."""
    data = {f"NSE:{sym}": {"last_price": px} for sym, px in prices.items()}
    return {"status": "success", "data": data}
