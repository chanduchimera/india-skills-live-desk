"""Zerodha Kite Connect helpers (login + live LTP). No order placement."""

from __future__ import annotations

import hashlib
import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

KITE_LOGIN = "https://kite.zerodha.com/connect/login"
KITE_API = "https://api.kite.trade"


def login_url(api_key: str) -> str:
    q = urllib.parse.urlencode({"v": "3", "api_key": api_key})
    return f"{KITE_LOGIN}?{q}"


def checksum(api_key: str, request_token: str, api_secret: str) -> str:
    raw = f"{api_key}{request_token}{api_secret}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _request(
    method: str,
    path: str,
    *,
    api_key: str,
    access_token: str | None = None,
    form: dict[str, str] | None = None,
    timeout: int = 20,
) -> dict[str, Any]:
    url = path if path.startswith("http") else f"{KITE_API}{path}"
    data = None
    headers = {
        "X-Kite-Version": "3",
        "User-Agent": "india-public-web/1.0",
    }
    if access_token:
        headers["Authorization"] = f"token {api_key}:{access_token}"
    if form is not None:
        data = urllib.parse.urlencode(form).encode("utf-8")
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", errors="replace")
        try:
            parsed = json.loads(detail)
        except json.JSONDecodeError:
            parsed = {"message": detail}
        raise RuntimeError(parsed.get("message") or parsed.get("error_type") or str(e)) from e
    if body.get("status") != "success":
        raise RuntimeError(body.get("message") or "Kite request failed")
    return body.get("data") or {}


def exchange_token(api_key: str, api_secret: str, request_token: str) -> dict[str, Any]:
    return _request(
        "POST",
        "/session/token",
        api_key=api_key,
        form={
            "api_key": api_key,
            "request_token": request_token,
            "checksum": checksum(api_key, request_token, api_secret),
        },
    )


def get_profile(api_key: str, access_token: str) -> dict[str, Any]:
    return _request("GET", "/user/profile", api_key=api_key, access_token=access_token)


def get_ltp(api_key: str, access_token: str, instruments: list[str]) -> dict[str, Any]:
    if not instruments:
        return {}
    q = urllib.parse.urlencode([("i", i) for i in instruments])
    return _request("GET", f"/quote/ltp?{q}", api_key=api_key, access_token=access_token)


def get_quote(api_key: str, access_token: str, instruments: list[str]) -> dict[str, Any]:
    if not instruments:
        return {}
    q = urllib.parse.urlencode([("i", i) for i in instruments])
    return _request("GET", f"/quote?{q}", api_key=api_key, access_token=access_token)


def normalize_ltp_map(raw: dict[str, Any]) -> dict[str, float]:
    """NSE:RELIANCE -> last price."""
    out: dict[str, float] = {}
    for key, val in (raw or {}).items():
        if not isinstance(val, dict):
            continue
        price = val.get("last_price")
        if price is None:
            continue
        sym = key.split(":", 1)[-1]
        out[sym] = float(price)
    return out


def write_prices_json(path, prices: dict[str, float], source: str = "kite") -> None:
    from datetime import datetime, timezone
    from pathlib import Path

    p = Path(path)
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "as_of": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": source,
        "prices": prices,
    }
    p.write_text(json.dumps(payload, indent=2), encoding="utf-8")
