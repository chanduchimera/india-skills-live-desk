"""Web-facing wrapper: build the daily suitability scan once per session date in a background thread.

On the server the bar store starts empty, so the first build of a day syncs the last SYNC_MONTHS months
(about 900 small Upstox requests, a minute or two) before scanning; later builds reuse the files."""

from __future__ import annotations

import datetime as _dt
import json
import threading
import traceback

from . import store, suitability

SYNC_MONTHS = 7
CUTOFF = _dt.time(15, 30)

_lock = threading.Lock()
_state: dict = {"asof": None, "status": "idle", "result": None, "error": None, "started": None, "finished": None}


def session_date(now: _dt.datetime | None = None) -> _dt.date:
    """The session the scan is for: today until 15:30 IST, then the next weekday."""
    now = now or store.ist_now()
    d = now.date()
    if now.time() >= CUTOFF or d.weekday() >= 5:
        d += _dt.timedelta(days=1)
        while d.weekday() >= 5:
            d += _dt.timedelta(days=1)
    return d


def _build(asof: _dt.date) -> None:
    try:
        first = asof - _dt.timedelta(days=31 * SYNC_MONTHS)
        store.sync(log=lambda *_: None, start=(first.year, first.month))
        res = suitability.scan(asof)
        suitability.save(res)
        with _lock:
            _state.update(status="ready", result=res, error=None, finished=store.ist_now().isoformat(timespec="seconds"))
    except Exception as e:  # noqa: BLE001
        with _lock:
            _state.update(status="error", error="%s: %s" % (type(e).__name__, e),
                          finished=store.ist_now().isoformat(timespec="seconds"))
        traceback.print_exc()


def _saved() -> dict | None:
    p = suitability.OUT_DIR / "scan_latest.json"
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
    except (OSError, ValueError):
        return None


def get_scan(force: bool = False) -> dict:
    """Latest scan. Starts a build when none exists for the current session date (or force)."""
    asof = session_date()
    with _lock:
        if _state["result"] is None:
            _state["result"] = _saved()
            if _state["result"] and _state["result"].get("asof") == asof.isoformat() and not force:
                _state.update(asof=asof.isoformat(), status="ready")
        stale = _state["asof"] != asof.isoformat()
        busy = _state["status"] == "building"
        if not busy and (stale or force or _state["status"] == "error"):
            _state.update(asof=asof.isoformat(), status="building", error=None,
                          started=store.ist_now().isoformat(timespec="seconds"))
            threading.Thread(target=_build, args=(asof,), daemon=True).start()
        out = {k: _state[k] for k in ("asof", "status", "error", "started", "finished")}
        res = _state["result"]
    out["ok"] = res is not None
    if res is not None:
        out.update(res)
        out["status"] = _state["status"]
        out["asof"] = res["asof"]
        out["building_for"] = asof.isoformat() if res["asof"] != asof.isoformat() else None
    return out
