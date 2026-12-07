"""India Trade Desk — fresh FastAPI website (Equity / Index Options / Scanner)."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

DESK = Path(__file__).resolve().parents[1]
ROOT = DESK.parent
if str(DESK) not in sys.path:
    sys.path.insert(0, str(DESK))

from boards import (  # noqa: E402
    arm_position,
    build_segment_boards,
    build_sell_board,
    check_entry_notifications,
    load_call_history,
    load_quotes,
    quiet_refresh_symbols,
    refresh_quotes_kite_first,
    today_watchlist_view,
)
from index_options_scanner import (  # noqa: E402
    SCAN_CATALOG as IDX_OPT_SCANS,
    load_index_options_wl,
    load_signal_log,
    scan_index_options,
)
from index_strategy import load_index_strategy, run_index_strategy  # noqa: E402
from paper_trading import (  # noqa: E402
    close_position as paper_close_position,
    execute_idea as paper_execute_idea,
    load_config as paper_load_config,
    mark_positions as paper_mark_positions,
    save_config as paper_save_config,
    summary as paper_summary,
    test_connection as paper_test_connection,
)
from screener_engine import (  # noqa: E402
    SCREEN_CATALOG,
    clear_scanner_watchlist,
    load_last_screener,
    load_scanner_watchlist,
    push_hits_to_watchlist,
    remove_from_scanner_watchlist,
    run_screener,
)

STATIC = Path(__file__).resolve().parent / "static"

app = FastAPI(title="India Trade Desk", version="2.0.0")
app.mount("/static", StaticFiles(directory=str(STATIC)), name="static")


class MegaBullConfigIn(BaseModel):
    api_key: str | None = None
    auto_execute: bool | None = None
    auto_execute_equity: bool | None = None
    equity_qty: int | None = Field(default=None, ge=1, le=10000)
    enabled: bool | None = None
    platform: str | None = "megabull"
    base_url: str | None = None


class ExecuteIdeaIn(BaseModel):
    idea: dict[str, Any]
    force: bool = False


class ArmIn(BaseModel):
    symbol: str
    card: dict[str, Any] = Field(default_factory=dict)


class CloseIn(BaseModel):
    position_id: str
    reason: str = "MANUAL"


class ScannerRunIn(BaseModel):
    screen_id: str = "intraday_ready"
    limit_universe: int = Field(default=80, ge=10, le=200)


class IndexOptScanIn(BaseModel):
    scan_id: str = "combined"
    mode: str | None = None


class PushHitsIn(BaseModel):
    max_n: int = Field(default=15, ge=1, le=50)


def _safe(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/")
def home():
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health():
    return {"ok": True, "service": "india-trade-desk", "version": "2.0.0"}


@app.get("/api/equity/boards")
def equity_boards():
    segs = _safe(build_segment_boards)
    sell = _safe(build_sell_board)
    watch = _safe(today_watchlist_view)
    quotes = _safe(load_quotes)
    return {
        "forming": segs.get("FORMING") or [],
        "entry": segs.get("ENTRY") or [],
        "active": segs.get("ACTIVE") or [],
        "exit": segs.get("EXIT") or [],
        "gap_skip": segs.get("GAP_SKIP") or [],
        "sell": sell,
        "watchlist": watch,
        "quotes_updated_at": quotes.get("updated_at"),
        "quotes_source": quotes.get("source"),
    }


@app.post("/api/equity/refresh")
def equity_refresh():
    syms = _safe(quiet_refresh_symbols)
    q = _safe(refresh_quotes_kite_first, syms)
    alerts = _safe(check_entry_notifications)
    marked = _safe(paper_mark_positions)
    return {
        "quotes": {
            "source": q.get("source"),
            "updated_at": q.get("updated_at"),
            "count": len((q.get("quotes") or {})),
        },
        "alerts": alerts,
        "mark": {
            "closed": marked.get("closed_now") if isinstance(marked, dict) else None,
            "open": marked.get("open") if isinstance(marked, dict) else None,
        },
        "boards": equity_boards(),
    }


@app.post("/api/equity/arm")
def equity_arm(body: ArmIn):
    _safe(arm_position, body.symbol.upper(), body.card or {})
    return {"ok": True, "symbol": body.symbol.upper()}


@app.get("/api/equity/history")
def equity_history(limit: int = 40):
    rows = _safe(load_call_history) or []
    return {"items": list(reversed(rows[-limit:]))}


@app.get("/api/options/strategy")
def options_strategy():
    data = _safe(load_index_strategy) or {}
    return data


@app.post("/api/options/strategy/run")
def options_strategy_run():
    return _safe(run_index_strategy)


@app.get("/api/options/scans")
def options_scans_catalog():
    return {"catalog": IDX_OPT_SCANS}


@app.post("/api/options/scan")
def options_scan(body: IndexOptScanIn):
    mode = body.mode or body.scan_id or "combined"
    return _safe(scan_index_options, mode=mode)


@app.get("/api/options/watchlist")
def options_watchlist():
    return _safe(load_index_options_wl)


@app.get("/api/options/signals")
def options_signals(limit: int = 40):
    rows = _safe(load_signal_log) or []
    return {"items": list(reversed(rows[-limit:]))}


@app.get("/api/scanner/catalog")
def scanner_catalog():
    return {
        "catalog": {
            k: {"label": v.get("label"), "why": v.get("why"), "rules": v.get("rules_human")}
            for k, v in SCREEN_CATALOG.items()
        }
    }


@app.get("/api/scanner/watchlist")
def scanner_watchlist():
    return _safe(load_scanner_watchlist)


@app.get("/api/scanner/last")
def scanner_last():
    return _safe(load_last_screener) or {}


@app.post("/api/scanner/run")
def scanner_run(body: ScannerRunIn):
    return _safe(run_screener, screen_id=body.screen_id, limit_universe=body.limit_universe)


@app.post("/api/scanner/clear")
def scanner_clear():
    _safe(clear_scanner_watchlist)
    return {"ok": True}


@app.delete("/api/scanner/watchlist/{symbol}")
def scanner_remove(symbol: str):
    n = _safe(remove_from_scanner_watchlist, symbol.upper())
    return {"ok": True, "removed": n}


@app.post("/api/scanner/push-equity")
def scanner_push_equity(body: PushHitsIn):
    wl = _safe(load_scanner_watchlist)
    hits = wl.get("items") or []
    n = _safe(push_hits_to_watchlist, hits, max_n=body.max_n)
    return {"ok": True, "pushed": n}


@app.get("/api/megabull/summary")
def megabull_summary():
    cfg = _safe(paper_load_config)
    summ = _safe(paper_summary)
    return {
        "config": {
            "platform": cfg.get("platform"),
            "enabled": cfg.get("enabled"),
            "auto_execute": cfg.get("auto_execute"),
            "auto_execute_equity": cfg.get("auto_execute_equity"),
            "equity_qty": cfg.get("equity_qty"),
            "lots": cfg.get("lots"),
            "has_api_key": bool(cfg.get("api_key")),
            "base_url": cfg.get("base_url"),
            "api_key_masked": (("*" * 8) + (cfg.get("api_key") or "")[-4:]) if cfg.get("api_key") else "",
        },
        "summary": summ,
    }


@app.post("/api/megabull/config")
def megabull_config(body: MegaBullConfigIn):
    cfg = paper_load_config()
    data = body.model_dump(exclude_none=True)
    if "api_key" in data and data["api_key"] is not None:
        key = str(data["api_key"]).strip()
        if key and not key.startswith("*"):
            cfg["api_key"] = key
        data.pop("api_key", None)
    cfg.update(data)
    cfg["platform"] = cfg.get("platform") or "megabull"
    cfg["enabled"] = True if cfg.get("enabled") is None else cfg["enabled"]
    saved = _safe(paper_save_config, cfg)
    return {"ok": True, "config": {
        "platform": saved.get("platform"),
        "enabled": saved.get("enabled"),
        "auto_execute": saved.get("auto_execute"),
        "auto_execute_equity": saved.get("auto_execute_equity"),
        "equity_qty": saved.get("equity_qty"),
        "has_api_key": bool(saved.get("api_key")),
    }}


@app.post("/api/megabull/test")
def megabull_test():
    return _safe(paper_test_connection)


@app.post("/api/megabull/execute")
def megabull_execute(body: ExecuteIdeaIn):
    return _safe(paper_execute_idea, body.idea, force=body.force)


@app.post("/api/megabull/close")
def megabull_close(body: CloseIn):
    return _safe(paper_close_position, body.position_id, reason=body.reason)


@app.post("/api/megabull/mark")
def megabull_mark():
    return _safe(paper_mark_positions)


@app.get("/api/alerts/poll")
def alerts_poll():
    """Lightweight poll: refresh quotes, fire entry/exit alerts, mark positions."""
    try:
        syms = quiet_refresh_symbols()
        q = refresh_quotes_kite_first(syms)
    except Exception as exc:
        q = {"source": "error", "updated_at": None, "error": str(exc), "quotes": {}}
    try:
        alerts = check_entry_notifications()
    except Exception as exc:
        alerts = [f"alert error: {exc}"]
    try:
        marked = paper_mark_positions()
    except Exception:
        marked = {}
    segs = build_segment_boards()
    return {
        "alerts": alerts,
        "quotes": {
            "source": q.get("source"),
            "updated_at": q.get("updated_at"),
            "count": len(q.get("quotes") or {}),
        },
        "counts": {
            "forming": len(segs.get("FORMING") or []),
            "entry": len(segs.get("ENTRY") or []),
            "active": len(segs.get("ACTIVE") or []),
            "exit": len(segs.get("EXIT") or []),
        },
        "open_positions": (marked.get("open") if isinstance(marked, dict) else 0) or 0,
    }
