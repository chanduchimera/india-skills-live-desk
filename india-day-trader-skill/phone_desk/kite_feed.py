"""Kite-first market feed (undelayed) for index options desk.

Priority:
1. Live kiteconnect session (api_key + access_token in trader-in/kite_credentials.json)
2. Fresh MCP/agent-synced cache under trader-in/kite_cache/
3. Caller falls back to Yahoo (delayed)

Index tokens (NSE/BSE INDICES):
  NIFTY 50 → 256265 · NIFTY BANK → 260105 · SENSEX → 265
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
CACHE = TRADER / "kite_cache"
CREDS = TRADER / "kite_credentials.json"
QUOTES_OUT = TRADER / "live_quotes.json"
STATUS_PATH = CACHE / "feed_status.json"

# Stable index map used by desk / scanner / charts
INDEX_FEED: dict[str, dict[str, Any]] = {
    "NIFTY": {
        "label": "Nifty 50",
        "kite_id": "NSE:NIFTY 50",
        "instrument_token": 256265,
        "yahoo": "^NSEI",
        "tv": "NSE:NIFTY",
    },
    "BANKNIFTY": {
        "label": "Bank Nifty",
        "kite_id": "NSE:NIFTY BANK",
        "instrument_token": 260105,
        "yahoo": "^NSEBANK",
        "tv": "NSE:BANKNIFTY",
    },
    "SENSEX": {
        "label": "Sensex",
        "kite_id": "BSE:SENSEX",
        "instrument_token": 265,
        "yahoo": "^BSESN",
        "tv": "BSE:SENSEX",
    },
}

INTERVAL_MAP = {
    "1m": "minute",
    "1minute": "minute",
    "minute": "minute",
    "3m": "3minute",
    "3minute": "3minute",
    "5m": "5minute",
    "5minute": "5minute",
    "15m": "15minute",
    "15minute": "15minute",
    "60m": "60minute",
    "60minute": "60minute",
    "day": "day",
}

# Prefer kite candles newer than this (seconds)
CANDLE_MAX_AGE = 120
QUOTE_MAX_AGE = 90


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def _now_ist() -> datetime:
    return datetime.now(IST)


def load_credentials() -> dict[str, str]:
    creds: dict[str, str] = {
        "api_key": os.environ.get("KITE_API_KEY") or "",
        "access_token": os.environ.get("KITE_ACCESS_TOKEN") or "",
        "api_secret": os.environ.get("KITE_API_SECRET") or "",
    }
    if CREDS.exists():
        try:
            raw = json.loads(CREDS.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k in ("api_key", "access_token", "api_secret"):
                    if raw.get(k):
                        creds[k] = str(raw[k]).strip()
        except Exception:
            pass
    return creds


def save_credentials(api_key: str, access_token: str, api_secret: str = "") -> None:
    TRADER.mkdir(parents=True, exist_ok=True)
    payload = {
        "api_key": (api_key or "").strip(),
        "access_token": (access_token or "").strip(),
        "api_secret": (api_secret or "").strip(),
        "updated_at": _now_utc().isoformat(),
        "note": "Daily access_token from Kite login. Never commit this file.",
    }
    CREDS.write_text(json.dumps(payload, indent=2), encoding="utf-8")


def _write_status(**fields: Any) -> None:
    CACHE.mkdir(parents=True, exist_ok=True)
    cur = {}
    if STATUS_PATH.exists():
        try:
            cur = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
        except Exception:
            cur = {}
    cur.update(fields)
    cur["updated_at"] = _now_utc().isoformat()
    cur["updated_at_ist"] = _now_ist().strftime("%Y-%m-%d %H:%M:%S IST")
    STATUS_PATH.write_text(json.dumps(cur, indent=2), encoding="utf-8")


def feed_status() -> dict[str, Any]:
    st: dict[str, Any] = {
        "source": "none",
        "kiteconnect": False,
        "has_credentials": False,
        "quotes_age_sec": None,
        "message": "No Kite feed yet",
    }
    creds = load_credentials()
    st["has_credentials"] = bool(creds.get("api_key") and creds.get("access_token"))
    if STATUS_PATH.exists():
        try:
            st.update(json.loads(STATUS_PATH.read_text(encoding="utf-8")))
        except Exception:
            pass
    if QUOTES_OUT.exists():
        try:
            q = json.loads(QUOTES_OUT.read_text(encoding="utf-8"))
            st["quotes_source"] = q.get("source")
            if q.get("updated_at"):
                age = (_now_utc() - datetime.fromisoformat(q["updated_at"].replace("Z", "+00:00"))).total_seconds()
                st["quotes_age_sec"] = round(age, 1)
        except Exception:
            pass
    # live kiteconnect probe (lazy)
    if st["has_credentials"]:
        try:
            k = _kite_client()
            if k is not None:
                st["kiteconnect"] = True
                st["source"] = st.get("source") or "kiteconnect"
                st["message"] = "Kite Connect ready (undelayed)"
        except Exception as e:
            st["message"] = f"Credentials present but Kite Connect failed: {e}"
    elif (st.get("quotes_source") or "").startswith("kite"):
        st["source"] = "kite_cache"
        age = st.get("quotes_age_sec")
        if age is not None and age <= QUOTE_MAX_AGE:
            st["message"] = f"Kite cache LIVE (~{int(age)}s old)"
        else:
            st["message"] = f"Kite cache stale ({age}s) — refresh from Kite MCP / Connect"
    return st


def _kite_client():
    creds = load_credentials()
    if not creds.get("api_key") or not creds.get("access_token"):
        return None
    from kiteconnect import KiteConnect

    kite = KiteConnect(api_key=creds["api_key"])
    kite.set_access_token(creds["access_token"])
    return kite


def ingest_ltp_payload(data: dict[str, Any], *, source: str = "kite_mcp_ltp") -> dict[str, Any]:
    """Normalize Kite MCP ltp/quote response → live_quotes.json."""
    raw = data.get("data") or data.get("quotes") or data
    quotes: dict[str, Any] = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if not isinstance(v, dict):
                continue
            px = v.get("last_price") if v.get("last_price") is not None else v.get("ltp")
            if px is None:
                continue
            row = {"last_price": float(px), "instrument": k, **{kk: vv for kk, vv in v.items()}}
            quotes[k] = row
            if ":" in k:
                quotes[k.split(":", 1)[1]] = {"last_price": float(px), "instrument": k}
            # friendly aliases
            for key, meta in INDEX_FEED.items():
                if meta["kite_id"] == k:
                    quotes[key] = {"last_price": float(px), "instrument": k}
                    quotes[meta["kite_id"]] = row
    payload = {
        "source": source,
        "updated_at": _now_utc().isoformat(),
        "updated_at_ist": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
        "quotes": quotes,
    }
    TRADER.mkdir(parents=True, exist_ok=True)
    QUOTES_OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _write_status(source=source, last_quotes_count=len(quotes), mode="ltp")
    return payload


def candles_path(underlying: str, interval: str = "5minute") -> Path:
    iv = INTERVAL_MAP.get(interval, interval)
    return CACHE / f"{underlying.upper()}_{iv}.json"


def ingest_historical_payload(
    underlying: str,
    candles: list[dict[str, Any]],
    *,
    interval: str = "5minute",
    source: str = "kite_mcp_historical",
) -> pd.DataFrame:
    """Save MCP/kiteconnect candle list and return desk OHLC frame."""
    CACHE.mkdir(parents=True, exist_ok=True)
    iv = INTERVAL_MAP.get(interval, interval)
    meta = INDEX_FEED.get(underlying.upper()) or {}
    payload = {
        "underlying": underlying.upper(),
        "interval": iv,
        "instrument_token": meta.get("instrument_token"),
        "kite_id": meta.get("kite_id"),
        "source": source,
        "updated_at": _now_utc().isoformat(),
        "updated_at_ist": _now_ist().strftime("%Y-%m-%d %H:%M:%S IST"),
        "candles": candles,
    }
    candles_path(underlying, iv).write_text(json.dumps(payload, indent=2), encoding="utf-8")
    _write_status(source=source, last_underlying=underlying.upper(), last_interval=iv, last_bars=len(candles))
    return historical_to_df(candles)


def historical_to_df(candles: list[dict[str, Any]]) -> pd.DataFrame:
    if not candles:
        return pd.DataFrame()
    rows = []
    for c in candles:
        ts = c.get("date") or c.get("time") or c.get("timestamp")
        rows.append(
            {
                "Date": pd.to_datetime(ts),
                "Open": float(c.get("open")),
                "High": float(c.get("high")),
                "Low": float(c.get("low")),
                "Close": float(c.get("close")),
                "Volume": float(c.get("volume") or 0),
            }
        )
    df = pd.DataFrame(rows).dropna()
    if df.empty:
        return df
    # Ensure IST-aware
    if getattr(df["Date"].dt, "tz", None) is None:
        df["Date"] = df["Date"].dt.tz_localize(IST)
    else:
        df["Date"] = df["Date"].dt.tz_convert(IST)
    df["Label"] = df["Date"].dt.strftime("%H:%M")
    return df.reset_index(drop=True)


def load_cached_candles(
    underlying: str,
    interval: str = "5minute",
    *,
    max_age_sec: float | None = CANDLE_MAX_AGE,
    last_session_only: bool = True,
) -> tuple[pd.DataFrame | None, dict[str, Any]]:
    path = candles_path(underlying, interval)
    if not path.exists():
        return None, {"ok": False, "reason": "no_cache"}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except Exception as e:
        return None, {"ok": False, "reason": str(e)}
    age = None
    if payload.get("updated_at"):
        try:
            age = (
                _now_utc() - datetime.fromisoformat(str(payload["updated_at"]).replace("Z", "+00:00"))
            ).total_seconds()
        except Exception:
            age = None
    if max_age_sec is not None and age is not None and age > max_age_sec:
        # After market close, still allow same-day cache for charts/scanner
        df_tmp = historical_to_df(payload.get("candles") or [])
        if df_tmp.empty:
            return None, {"ok": False, "reason": "stale", "age_sec": age}
        last_day = df_tmp["Date"].dt.date.max()
        if last_day != _now_ist().date() and age > 86400:
            return None, {"ok": False, "reason": "stale", "age_sec": age}
        # same session day → accept even if "stale" clock (market closed)
    df = historical_to_df(payload.get("candles") or [])
    if df.empty:
        return None, {"ok": False, "reason": "empty"}
    if last_session_only:
        last_day = df["Date"].dt.date.max()
        df = df[df["Date"].dt.date == last_day].copy().reset_index(drop=True)
    return df, {
        "ok": True,
        "source": payload.get("source") or "kite_cache",
        "age_sec": age,
        "bars": len(df),
        "updated_at_ist": payload.get("updated_at_ist"),
    }


def pull_quotes_kiteconnect(instruments: list[str] | None = None) -> dict[str, Any]:
    kite = _kite_client()
    if kite is None:
        return {"ok": False, "error": "No kite credentials"}
    ids = instruments or [m["kite_id"] for m in INDEX_FEED.values()]
    data = kite.ltp(ids)
    # kiteconnect returns { "NSE:NIFTY 50": {"instrument_token":..., "last_price":...}, ...}
    return {"ok": True, **ingest_ltp_payload({"data": data}, source="kiteconnect_ltp")}


def pull_historical_kiteconnect(
    underlying: str,
    *,
    interval: str = "5minute",
    days: int = 5,
) -> dict[str, Any]:
    kite = _kite_client()
    if kite is None:
        return {"ok": False, "error": "No kite credentials"}
    meta = INDEX_FEED.get(underlying.upper())
    if not meta:
        return {"ok": False, "error": f"Unknown underlying {underlying}"}
    iv = INTERVAL_MAP.get(interval, interval)
    to_d = _now_ist().date()
    from_d = to_d - timedelta(days=max(1, days))
    candles = kite.historical_data(
        meta["instrument_token"],
        from_d,
        to_d,
        iv,
        continuous=False,
        oi=False,
    )
    # kiteconnect candles use datetime objects
    norm = []
    for c in candles or []:
        dt = c.get("date")
        if hasattr(dt, "isoformat"):
            dts = dt.isoformat()
        else:
            dts = str(dt)
        norm.append(
            {
                "date": dts,
                "open": c.get("open"),
                "high": c.get("high"),
                "low": c.get("low"),
                "close": c.get("close"),
                "volume": c.get("volume") or 0,
                "oi": c.get("oi") or 0,
            }
        )
    df = ingest_historical_payload(underlying, norm, interval=iv, source="kiteconnect_historical")
    return {"ok": True, "bars": len(df), "source": "kiteconnect_historical"}


def refresh_all_kiteconnect() -> dict[str, Any]:
    """Pull index LTP + 5m candles for NIFTY/BANKNIFTY/SENSEX via kiteconnect."""
    out: dict[str, Any] = {"ok": False, "quotes": None, "candles": {}}
    q = pull_quotes_kiteconnect()
    out["quotes"] = q
    if not q.get("ok"):
        out["error"] = q.get("error")
        return out
    for u in INDEX_FEED:
        r = pull_historical_kiteconnect(u, interval="5minute", days=5)
        out["candles"][u] = r
    out["ok"] = True
    _write_status(source="kiteconnect", mode="refresh_all")
    return out


def fetch_index_ohlc_prefer_kite(
    underlying_or_yahoo: str,
    *,
    interval: str = "5m",
    period: str = "5d",
    last_session_only: bool = True,
) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Return (df, meta). meta.source is kite_* or empty if caller should use Yahoo."""
    # Map yahoo → underlying key
    u = None
    y = underlying_or_yahoo
    if y in INDEX_FEED:
        u = y
    else:
        for k, meta in INDEX_FEED.items():
            if meta["yahoo"] == y or meta["kite_id"] == y or meta["tv"] == y:
                u = k
                break
    if not u:
        return pd.DataFrame(), {"ok": False, "source": None, "reason": "not_an_index"}

    iv = INTERVAL_MAP.get(interval, "5minute")

    # 1) Try live kiteconnect pull (best — undelayed)
    if load_credentials().get("api_key") and load_credentials().get("access_token"):
        try:
            days = 5 if "5d" in str(period) else 2
            r = pull_historical_kiteconnect(u, interval=iv, days=days)
            if r.get("ok"):
                df, meta = load_cached_candles(
                    u, iv, max_age_sec=None, last_session_only=last_session_only
                )
                if df is not None and not df.empty:
                    return df, {**meta, "source": "kiteconnect_historical", "live": True}
        except Exception as e:
            live_err = str(e)
        else:
            live_err = None
    else:
        live_err = None

    # 2) Fresh MCP/cache
    df, meta = load_cached_candles(
        u, iv, max_age_sec=None, last_session_only=last_session_only
    )
    if df is not None and not df.empty:
        meta = {**meta, "live": False, "kiteconnect_error": live_err}
        return df, meta

    return pd.DataFrame(), {
        "ok": False,
        "source": None,
        "reason": "no_kite_data",
        "kiteconnect_error": live_err,
    }


def spot_from_kite(underlying: str) -> float | None:
    """Best live/cached LTP for an index underlying."""
    u = underlying.upper()
    meta = INDEX_FEED.get(u)
    if not meta:
        return None
    # try kiteconnect
    try:
        if load_credentials().get("api_key") and load_credentials().get("access_token"):
            pull_quotes_kiteconnect([meta["kite_id"]])
    except Exception:
        pass
    if QUOTES_OUT.exists():
        try:
            q = json.loads(QUOTES_OUT.read_text(encoding="utf-8")).get("quotes") or {}
            for key in (meta["kite_id"], u, meta["kite_id"].split(":")[-1]):
                row = q.get(key)
                if isinstance(row, dict) and row.get("last_price") is not None:
                    return float(row["last_price"])
        except Exception:
            pass
    df, _ = load_cached_candles(u, "5minute", max_age_sec=None, last_session_only=True)
    if df is not None and not df.empty:
        return float(df.iloc[-1]["Close"])
    return None
