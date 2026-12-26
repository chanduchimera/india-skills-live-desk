"""Read side of the builder for the web app: published research files (local workspace first, else the
research-data branch), same mechanism as the intraday tab."""

from __future__ import annotations

from intraday import service as isvc


def get_regime() -> dict:
    doc = isvc._research_file("recent.json", "builder/regime")
    if not doc:
        return {"ok": False, "error": "No market regime published yet (run `py -m builder.regime build`)."}
    return dict(doc, ok=True, summary=isvc._research_file("summary.json", "builder/regime"))


def get_backtest() -> dict:
    doc = isvc._research_file("summary.json", "builder/backtest")
    if not doc:
        return {"ok": False, "error": "No swing backtest published yet (run `py -m builder.swing_backtest run`)."}
    return dict(doc, ok=True, scan_eval=isvc._research_file("scan_eval.json", "builder/backtest"))


def get_walkforward() -> dict:
    doc = isvc._research_file("summary.json", "builder/walkforward")
    if not doc:
        return {"ok": False, "error": "No walk-forward validation published yet (run `py -m builder.swing_walkforward`)."}
    return dict(doc, ok=True)


def get_signals() -> dict:
    """Signal cards without the per-stock levels (those come from get_levels)."""
    doc = isvc._research_file("signals_latest.json", "builder/signals")
    if not doc:
        return {"ok": False, "error": "No swing signals published yet (run `py -m builder.signals`)."}
    return dict({k: v for k, v in doc.items() if k != "levels"}, ok=True)


def get_levels(symbol: str) -> dict:
    sym = symbol.strip().upper()
    doc = isvc._research_file("signals_latest.json", "builder/signals")
    if not doc:
        return {"ok": False, "error": "No swing levels published yet (run `py -m builder.signals`)."}
    lv = (doc.get("levels") or {}).get(sym)
    if lv is None:
        return {"ok": False, "error": "%s is not in the NIFTY 100 list" % sym}
    card = next((c for c in doc.get("cards", []) if c["symbol"] == sym), None)
    return {"ok": True, "symbol": sym, "asof": doc.get("asof"), "levels": lv, "card": card}


def get_size(entry: float, stop: float, capital: float | None = None, risk_pct: float | None = None,
             symbol: str | None = None) -> dict:
    """Position size from builder.signals.size; the symbol (optional) supplies its 20-day median traded value."""
    from . import signals
    value20 = None
    if symbol:
        doc = isvc._research_file("signals_latest.json", "builder/signals") or {}
        card = next((c for c in doc.get("cards", []) if c["symbol"] == symbol.strip().upper()), None)
        cr = ((card or {}).get("scores") or {}).get("liquidity_cr")
        value20 = cr * 1e7 if cr else None
    return signals.size(entry, stop, capital if capital is not None else signals.RISK["capital"],
                        risk_pct if risk_pct is not None else signals.RISK["risk_pct"], value20)


def get_paper() -> dict:
    doc = isvc._research_file("summary.json", "builder/paper")
    if not doc:
        return {"ok": False, "error": "No swing paper journal published yet (run `py -m builder.paper`)."}
    return dict(doc, ok=True, backtest_review=isvc._research_file("backtest_review.json", "builder/review"))


def get_intraday_retest() -> dict:
    doc = isvc._research_file("summary.json", "builder/intraday_retest")
    if not doc:
        return {"ok": False, "error": "No intraday re-test published yet (run `py -m builder.intraday_retest`)."}
    return dict(doc, ok=True)


def get_report() -> dict:
    doc = isvc._research_file("report_latest.json", "builder/report")
    if not doc:
        return {"ok": False, "error": "No daily report published yet (run `py -m builder.report`)."}
    scan = isvc._research_file("intraday_scan.json", "builder/report")
    return dict(doc, ok=True, intraday_scan=scan)


def get_candles(symbol: str) -> dict:
    sym = symbol.strip().upper()
    doc = isvc._research_file("candles.json", "builder/report")
    if not doc:
        return {"ok": False, "error": "No daily candles published yet (run `py -m builder.report`)."}
    rows = (doc.get("symbols") or {}).get(sym)
    if not rows:
        return {"ok": False, "error": "%s has no published daily candles" % sym}
    return {"ok": True, "symbol": sym, "asof": doc.get("asof"), "sessions": doc.get("sessions"),
            "candles": [{"time": d, "open": o, "high": h, "low": l, "close": c} for d, o, h, l, c in rows]}


def get_scan() -> dict:
    doc = isvc._research_file("scan_latest.json", "builder/scan")
    if not doc:
        return {"ok": False, "error": "No swing scan published yet (run `py -m builder.swing_scan`)."}
    return dict(doc, ok=True)
