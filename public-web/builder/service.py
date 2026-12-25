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


def get_scan() -> dict:
    doc = isvc._research_file("scan_latest.json", "builder/scan")
    if not doc:
        return {"ok": False, "error": "No swing scan published yet (run `py -m builder.swing_scan`)."}
    return dict(doc, ok=True)
