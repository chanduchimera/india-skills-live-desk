"""Phase 9: the daily learning report and a compact daily-candle file for the builder dashboards.

The report only restates files the earlier phases already wrote. A missing file is listed as missing; nothing
is filled in. No call is created here.

    py -m builder.report
"""

from __future__ import annotations

import datetime as _dt
import json
import sys
from collections import Counter
from pathlib import Path

from intraday import universe

from . import daily

HERE = Path(__file__).resolve().parent
WS = HERE.parent / "workspace"
OUT = WS / "builder" / "report"
VERSION = "builder-report-v1 2026-12-26"
CANDLE_SESSIONS = 260


def _read(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _top(counter: Counter, n: int = 8) -> list[dict]:
    return [{"reason": k, "n": v} for k, v in counter.most_common(n)]


def build(ws: Path = WS) -> dict:
    regime = _read(ws / "builder" / "regime" / "recent.json")
    scan = _read(ws / "builder" / "scan" / "scan_latest.json")
    signals = _read(ws / "builder" / "signals" / "signals_latest.json")
    paper = _read(ws / "builder" / "paper" / "summary.json")
    review = _read(ws / "builder" / "review" / "backtest_review.json")
    retest = _read(ws / "builder" / "intraday_retest" / "summary.json")
    intra = _read(ws / "intraday" / "scan_latest.json")
    missing = [name for name, doc in (
        ("regime", regime), ("swing scan", scan), ("signal cards", signals), ("paper journal", paper),
        ("failure review", review), ("intraday re-test", retest), ("intraday scan", intra)) if not doc]

    latest = (regime or {}).get("latest") or {}
    sectors = (regime or {}).get("sectors") or []
    ranked = sorted((s for s in sectors if s.get("rs_vs_nifty_pct") is not None),
                    key=lambda s: s["rs_vs_nifty_pct"], reverse=True)
    cards = (signals or {}).get("cards") or []
    reasons = Counter(r for c in cards for r in (c.get("reasons") or []))
    lists = (scan or {}).get("lists") or {}
    paper_sum = (paper or {}).get("summary") or {}
    ideas = (review or {}).get("ideas") or {}
    primary = Counter()
    for idea in ideas.values():
        primary.update(idea.get("primary") or {})
    books = (retest or {}).get("books") or []
    walk = _read(ws / "builder" / "walkforward" / "summary.json")
    ideas = []
    for sid, idea in ((walk or {}).get("ideas") or {}).items():
        test = idea.get("test") or {}
        ideas.append({
            "id": sid,
            "name": idea.get("name"),
            "state": idea.get("state"),
            "exit": idea.get("picked_exit"),
            "reasons": idea.get("reasons") or [],
            "test_n": test.get("n"),
            "test_expectancy_r": test.get("expectancy_r"),
            "test_profit_factor": test.get("profit_factor_r"),
            "test_win_rate": test.get("win_rate"),
            "test_max_drawdown_r": test.get("max_drawdown_r"),
            "test_2x_slippage_r": test.get("expectancy_r_2x_slip"),
            "test_3x_slippage_r": test.get("expectancy_r_3x_slip"),
        })
    fresh = {
        "regime": (regime or {}).get("asof"),
        "swing_scan": (scan or {}).get("asof"),
        "signals": (signals or {}).get("asof"),
        "intraday_scan": (intra or {}).get("data_through") or (intra or {}).get("asof"),
    }
    dates = [d for d in (fresh["regime"], fresh["swing_scan"], fresh["signals"]) if d]
    stale = len(set(dates)) > 1

    report = {
        "version": VERSION,
        "generated": _dt.datetime.now().isoformat(timespec="seconds"),
        "asof": (signals or {}).get("asof") or (scan or {}).get("asof") or (regime or {}).get("asof"),
        "missing": missing,
        "overview": {
            "regime": latest.get("trend"),
            "volatility": latest.get("volatility"),
            "vix": latest.get("vix"),
            "breadth50": latest.get("breadth50"),
            "nifty_close": latest.get("close"),
            "strong_sectors": [{"sector": s["sector"], "rs_vs_nifty_pct": s["rs_vs_nifty_pct"]} for s in ranked[:3]],
            "weak_sectors": [{"sector": s["sector"], "rs_vs_nifty_pct": s["rs_vs_nifty_pct"]} for s in ranked[-3:][::-1]],
            "freshness": dict(fresh, paper=(paper or {}).get("updated")),
            "provider": "Upstox daily and 5-minute bars, stored locally and published as research JSON",
            "upcoming_events": "No forward event calendar is stored. Cards show NSE filings already published.",
        },
        "swing": {
            "eligible": (scan or {}).get("eligible"),
            "excluded": len((scan or {}).get("excluded") or []),
            "lists": {k: len(v) for k, v in lists.items()},
        },
        "intraday": {
            "eligible": (intra or {}).get("eligible"),
            "excluded": (intra or {}).get("excluded_count"),
            "top": [{"symbol": r.get("symbol"), "score": r.get("score"), "bias": r.get("bias"),
                     "sector": r.get("sector_index")} for r in ((intra or {}).get("rows") or [])[:5]],
        },
        "signals": {
            "counts": (signals or {}).get("counts") or {},
            "rejection_reasons": _top(reasons),
            "buy": sum(1 for c in cards if c.get("status") == "BUY"),
        },
        "paper": {
            "closed": paper_sum.get("closed", 0),
            "open": paper_sum.get("open", 0),
            "missed": paper_sum.get("missed", 0),
            "skipped": paper_sum.get("skipped", 0),
            "not_entered": paper_sum.get("not_entered", 0),
            "wins": paper_sum.get("wins"),
            "expectancy_r": paper_sum.get("expectancy_r"),
            "net_rupees": paper_sum.get("net_rupees"),
            "note": "The journal stays empty until a strategy reaches candidate.",
        },
        "strategies": ideas,
        "failures": {
            "source": "backtest review of the rejected swing ideas, not paper trades",
            "primary": _top(primary),
            "patterns": (review or {}).get("patterns") or [],
            "validated_improvements": [],
            "suspended": [],
        },
        "intraday_retest": {
            "books": len(books),
            "candidates": (retest or {}).get("candidates") or [],
            "stocks": (retest or {}).get("stocks"),
        },
        "investigation": [
            "No swing strategy is at candidate or validated.",
            "No intraday re-test book passed its gates.",
            "Failure categories from the test period are hypotheses. None is applied.",
        ],
        "warnings": [
            "Today's NIFTY 100 membership is used for the past (survivorship bias).",
            "This report has no live price. It describes the last completed research files.",
        ] + (["Missing inputs: " + ", ".join(missing)] if missing else [])
          + (["Regime, swing scan and signal cards are not all from the same session."] if stale else []),
    }
    return report


def intraday_scan(doc: dict | None) -> dict | None:
    """The saved intraday scan, cut down to the dashboard columns. Prices are the last stored session, not a live quote."""
    if not doc:
        return None
    rows = []
    for r in doc.get("rows") or []:
        m = r.get("m") or {}
        parts = r.get("components") or {}
        rows.append({
            "rank": r.get("rank"), "symbol": r.get("symbol"), "name": r.get("name"),
            "sector": r.get("sector_index"), "score": r.get("score"), "bias": r.get("bias"),
            "price": m.get("price"), "change_pct": m.get("last_move_pct"), "atr_pct": m.get("atr_pct"),
            "rel_volume": m.get("rel_volume"), "liquidity": parts.get("liquidity"),
            "rs20": m.get("rs20"), "adv_cr": m.get("adv_cr"), "last_session": m.get("last_session"),
        })
    return {
        "asof": doc.get("asof"), "data_through": doc.get("data_through"),
        "eligible": doc.get("eligible"), "excluded_count": doc.get("excluded_count"),
        "note": "Last stored session. Not a live price. No intraday strategy is validated, so status stays NO TRADE.",
        "rows": rows,
    }


def candles(sessions: int = CANDLE_SESSIONS, root: Path = daily.ROOT) -> dict:
    out = {"version": VERSION, "sessions": sessions, "symbols": {}}
    names = ["NIFTY50"] + [s["symbol"] for s in universe.stocks()]
    for sym in names:
        bars = daily.load(sym, root)[-sessions:]
        if bars:
            out["symbols"][sym] = [[b.d.isoformat(), b.o, b.h, b.l, b.c] for b in bars]
    if out["symbols"]:
        out["asof"] = max(rows[-1][0] for rows in out["symbols"].values())
    return out


def run(ws: Path = WS, log=print) -> dict:
    OUT.mkdir(parents=True, exist_ok=True)
    report = build(ws)
    (OUT / "report_latest.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    packed = candles()
    (OUT / "candles.json").write_text(json.dumps(packed), encoding="utf-8")
    scan = intraday_scan(_read(ws / "intraday" / "scan_latest.json"))
    if scan:
        (OUT / "intraday_scan.json").write_text(json.dumps(scan), encoding="utf-8")
    log("report %s: missing %s; candles %d symbols; intraday scan %s" % (
        report.get("asof"), report["missing"] or "none", len(packed["symbols"]),
        "written" if scan else "missing"))
    return report


def main(argv: list[str]) -> int:
    run()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
