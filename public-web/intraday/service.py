"""Web-facing wrapper: build the daily suitability scan once per session date in a background thread.

On the server the bar store starts empty, so the first build of a day syncs the last SYNC_MONTHS months
(about 900 small Upstox requests, a minute or two) before scanning; later builds reuse the files."""

from __future__ import annotations

import datetime as _dt
import json
import os
import threading
import time
import traceback
import urllib.parse
import urllib.request

from . import config, indicators as ind, store, suitability, universe
from .bars import by_day

LOCAL = {"profiles": store.HERE.parent / "workspace" / "intraday" / "profiles",
         "strategies": store.HERE.parent / "workspace" / "intraday" / "wf"}
RESEARCH_URL = os.environ.get(
    "INTRADAY_RESEARCH_URL",
    "https://raw.githubusercontent.com/chanduchimera/india-skills-live-desk/research-data")
_remote: dict[str, tuple[float, dict | None]] = {}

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


def _research_file(name: str, kind: str = "profiles") -> dict | None:
    """A research output: the local workspace copy, else the research-data branch (cached an hour)."""
    p = LOCAL[kind] / name
    if p.exists():
        try:
            return json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            pass
    url = "%s/%s/%s" % (RESEARCH_URL, kind, urllib.parse.quote(name))
    hit = _remote.get(url)
    if hit and time.time() - hit[0] < 3600:
        return hit[1]
    doc = None
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "india-intraday/1.0"})
        with urllib.request.urlopen(req, timeout=20) as r:
            doc = json.load(r)
    except Exception:  # noqa: BLE001
        doc = None
    _remote[url] = (time.time(), doc)
    return doc


def get_profiles() -> dict:
    doc = _research_file("_summary.json")
    if not doc:
        return {"ok": False, "error": "No profiles published yet (run `py -m intraday.profile` and publish)."}
    return dict(doc, ok=True)


def get_strategies() -> dict:
    doc = _research_file("_summary.json", "strategies")
    if not doc:
        return {"ok": False, "error": "No strategy validation published yet (run `py -m intraday.discovery`)."}
    pooled = _research_file("_pooled.json", "strategies")
    return dict(doc, ok=True, pooled=pooled)


def get_strategy(symbol: str) -> dict:
    sym = symbol.strip().upper()
    doc = _research_file("%s.json" % sym, "strategies")
    if not doc:
        return {"ok": False, "symbol": sym, "error": "No strategy validation for %s." % sym}
    summ = _research_file("_summary.json", "strategies") or {}
    row = next((r for r in summ.get("rows", []) if r["symbol"] == sym), None)
    if row:
        doc = dict(doc, final_verdict=row["verdict"], group=row.get("group"), group_strategy=row.get("strategy"))
    return dict(doc, ok=True)


def levels_and_snapshot(sym: str) -> dict:
    """Next-session levels from the last stored session, and 5-minute indicator readings at its close."""
    end = store.ist_today()
    bars = store.load(sym, end - _dt.timedelta(days=45), end)
    days = by_day(bars)
    keys = sorted(d for d in days if len(days[d]) >= 40)
    if not keys:
        return {"levels": None, "snapshot": None, "note": "no recent bars stored on this server yet: open the scan first"}
    last = days[keys[-1]]
    h, l, c = max(b.h for b in last), min(b.l for b in last), last[-1].c
    lv = {k: round(v, 2) for k, v in ind.pivots(h, l, c).items()}
    lv.update(pdh=round(h, 2), pdl=round(l, 2), pdc=round(c, 2), from_session=keys[-1].isoformat())
    flat = [b for d in keys for b in days[d]]
    cl = [b.c for b in flat]

    def last_of(series, nd=2):
        v = series[-1] if series else None
        return None if v is None else round(v, nd)
    adx, pdi, mdi = ind.adx(flat, 14)
    mid, up, lo, wd = ind.bollinger(cl, 20, 2)
    snap = {"at": flat[-1].t.isoformat(timespec="minutes"), "close": round(c, 2),
            "ema9": last_of(ind.ema(cl, 9)), "ema20": last_of(ind.ema(cl, 20)), "ema50": last_of(ind.ema(cl, 50)),
            "ema200": last_of(ind.ema(cl, 200)), "vwap": last_of(ind.session_vwap(flat)), "rsi14": last_of(ind.rsi(cl, 14), 1),
            "macd_hist": last_of(ind.macd(cl)[2], 3), "adx14": last_of(adx, 1), "plus_di": last_of(pdi, 1),
            "minus_di": last_of(mdi, 1), "supertrend_dir": ind.supertrend(flat, 10, 3)[1][-1],
            "bb_upper": last_of(up), "bb_lower": last_of(lo), "bb_width_pct": last_of(wd), "atr14_5m": last_of(ind.atr(flat, 14))}
    return {"levels": lv, "snapshot": snap}


def get_stock(sym: str) -> dict:
    sym = sym.upper()
    if sym not in {s["symbol"] for s in universe.stocks()}:
        return {"ok": False, "error": "%s is not in the NIFTY 100 list" % sym}
    prof = _research_file("%s.json" % sym)
    strat = get_strategy(sym)
    strat = strat if strat.get("ok") else None
    try:
        live = levels_and_snapshot(sym)
    except Exception as e:  # noqa: BLE001
        live = {"levels": None, "snapshot": None, "note": "%s: %s" % (type(e).__name__, e)}
    return {"ok": True, "symbol": sym, "profile": prof, "strategy": strat,
            "holdout_from": config.HOLDOUT_START.isoformat(), **live}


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
