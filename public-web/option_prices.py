"""Real traded option premiums from Upstox's public 5-minute candles (no login needed).

Used for replays and paper-trade P&L, so the site shows what the option actually traded at instead of a
Black-Scholes estimate. Contracts that have expired are not served by this endpoint: callers fall back to
the estimate and must say so.
"""

from __future__ import annotations

import time as _time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from typing import Any

from index_signals import IST
from intraday import store

SOURCE_NAME = "Upstox 5-min candles (real traded prices)"
_CACHE: dict[tuple[str, date], tuple[float, list]] = {}


def candles(key: str, day: date) -> list:
    """The contract's 5-min candles for one session (IST-naive start times); [] when not available."""
    today = datetime.now(IST).date()
    hit = _CACHE.get((key, day))
    if hit and (day != today or _time.time() - hit[0] < 60):
        return hit[1]
    try:
        if day == today:
            bars = store.fetch_today(key)
        else:
            doc = store._get_json(store.API.format(key=urllib.parse.quote(key, safe=""), to=day.isoformat(),
                                                   frm=day.isoformat()))
            bars = store.parse_candles((doc.get("data") or {}).get("candles") or [])
    except store.StoreError:
        bars = []
    out = [b for b in bars if b.t.date() == day]
    _CACHE[(key, day)] = (_time.time(), out)
    return out


def _naive(t: datetime) -> datetime:
    return t.astimezone(IST).replace(tzinfo=None) if t.tzinfo else t


def at(key: str, when: datetime) -> float | None:
    """Close of the last candle that finished by `when`: the premium you could actually trade at then."""
    w = _naive(when)
    done = [b for b in candles(key, w.date()) if b.t + timedelta(minutes=5) <= w]
    return done[-1].c if done else None


def bar(key: str, start: datetime) -> Any:
    """The candle starting at `start` (None when missing)."""
    s = _naive(start)
    return next((b for b in candles(key, s.date()) if b.t == s), None)


def path(key: str, t0: datetime, t1: datetime) -> dict[str, float] | None:
    """Lowest / highest premium of the candles that started in [t0, t1)."""
    a, b = _naive(t0), _naive(t1)
    xs = [x for x in candles(key, a.date()) if a <= x.t < b]
    if not xs:
        return None
    return {"low": min(x.l for x in xs), "high": max(x.h for x in xs), "last": xs[-1].c}


def fetcher(when: datetime) -> Any:
    """Drop-in for options.plan's ltp_fetch, priced at `when` from real candles."""

    def fetch(contracts: list[dict[str, Any]]) -> dict[str, float]:
        keys = [c["key"] for c in contracts if not str(c["key"]).startswith("replay:")]
        with ThreadPoolExecutor(max_workers=6) as ex:
            prices = dict(zip(keys, ex.map(lambda k: at(k, when), keys)))
        return {k: p for k, p in prices.items() if p}

    fetch.source_name = SOURCE_NAME  # type: ignore[attr-defined]
    fetch.extra = {}  # type: ignore[attr-defined]
    return fetch


def exit_premium(key: str, stage: str, exit_time: datetime) -> float | None:
    """Premium when the index rule closed the trade. Stops fill near the candle's premium low and targets
    near its high (we only buy options); a time exit is the close of the candle ending at exit_time."""
    if stage == "time exit":
        return at(key, exit_time)
    x = bar(key, exit_time)
    if x is None:
        return at(key, exit_time + timedelta(minutes=5))
    return x.h if stage == "target" else x.l
