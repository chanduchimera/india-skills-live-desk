"""Phase 8: pre-registered re-test of three intraday ideas on the existing engine.

The ideas, families, parameters, timeframe, exit and gates below were fixed before this module was run.
Nothing here selects a setting after seeing the result. A book that passes every gate is a research
candidate only: it does not become a live call, and the production intraday engine is not changed.

    py -m builder.intraday_retest

Ideas (audit, 25 Dec 2026):
- Regime filter, using the previous session's builder regime (known before the open).
- Wider stops on 30-minute signals held to 15:10, so costs are a smaller share of R.
- Sector confirmation: the sector index has moved with the trade since the open, using only bars closed
  by the signal.

Families are the four with the best before-cost edge in the Phase 3 screen, plus mean reversion, which the
master prompt says to test only in a range. Each uses its first pre-registered parameter set, 30-minute
bars, both sides, and the hold-to-close exit. Five books per family: baseline, each idea alone, and all three.
"""

from __future__ import annotations

import bisect
import datetime as _dt
import gzip
import json
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from intraday import backtest as bt, config, store, strategies as S, universe
from intraday.bars import minute_of_session
from intraday.discovery import bootstrap_mean
from intraday.profile import sessions_of

HERE = Path(__file__).resolve().parent
OUT = HERE.parent / "workspace" / "builder" / "intraday_retest"
REGIME = HERE.parent / "workspace" / "builder" / "regime" / "regime.json.gz"
VERSION = "intraday-retest-v1 2026-12-26"

# Frozen before the run. The first parameter set of each family, in the library's own order.
FAMILIES = (
    ("volume_breakout", "trend"),
    ("supertrend", "trend"),
    ("cpr_breakout", "trend"),
    ("ema_trend", "trend"),
    ("mean_reversion", "range"),
)
TIMEFRAME = 30
EXIT = "hold_to_close"
WIDE_MIN_ATR = 1.0
WIDE_MAX_ATR = 3.0
BOOKS = (
    ("baseline", False, False, False),
    ("regime", True, False, False),
    ("wide_stop", False, True, False),
    ("sector", False, False, True),
    ("all_three", True, True, True),
)
BULL = {"strong_bull", "weak_bull"}
BEAR = {"strong_bear", "weak_bear"}
MIN_SESSIONS = 300
GATES = {
    "research_trades": 60,
    "research_pf": 1.2,
    "holdout_trades": 15,
    "holdout_pf": 1.1,
}
TREND_RULE = "long only after a bull regime; short only after a bear regime; no trade after sideways"
RANGE_RULE = "either side only after a sideways regime"


def _r(x, n=3):
    return None if x is None else round(x, n)


def regime_rows(path: Path = REGIME) -> list[dict]:
    with gzip.open(path, "rt", encoding="utf-8") as fh:
        return json.load(fh)["rows"]


def regime_before(rows: list[dict], day: _dt.date) -> dict | None:
    """The latest regime row strictly before `day`. The session's own close is not used."""
    dates = [r["d"] for r in rows]
    i = bisect.bisect_left(dates, day.isoformat()) - 1
    return rows[i] if i >= 0 else None


def regime_allows(row: dict | None, side: int, kind: str) -> bool:
    if not row:
        return False
    trend = row.get("trend")
    if kind == "range":
        return trend == "sideways"
    return trend in (BULL if side > 0 else BEAR)


def sector_confirms(bars: list | None, signal_close_min: int, side: int) -> bool:
    """True when the sector index, from the session open to the last bar closed by the signal, moved with the side.
    Missing bars do not confirm."""
    if not bars:
        return False
    known = [b for b in bars if minute_of_session(b.t) + 5 <= signal_close_min]
    if not known:
        return False
    return side * (known[-1].c - bars[0].o) > 0


def stats(trades: list[dict]) -> dict:
    n = len(trades)
    if not n:
        return {"n": 0}
    rs = [t["net_r"] for t in trades]
    nets = [t["net"] for t in trades]
    pos = sum(x for x in nets if x > 0)
    neg = -sum(x for x in nets if x <= 0)
    by_day = [( _dt.date.fromisoformat(t["date"]).toordinal(), t["net_r"]) for t in trades]
    lo, hi = bootstrap_mean(by_day) if n >= 2 else (None, None)
    return {
        "n": n,
        "expectancy_r": _r(sum(rs) / n),
        "gross_r": _r(sum(t["gross_r"] for t in trades) / n),
        "profit_factor": _r(pos / neg, 2) if neg else None,
        "ci90_r": [_r(lo), _r(hi)],
        "win_rate": _r(sum(1 for x in nets if x > 0) / n * 100, 1),
        "net_rupees": round(sum(nets), 2),
    }


def judge(research: dict, holdout: dict, slip2: dict) -> list[str]:
    failed = []
    if research.get("n", 0) < GATES["research_trades"]:
        failed.append("research trades")
    else:
        lo = (research.get("ci90_r") or [None])[0]
        if not (research.get("expectancy_r") or 0) > 0 or lo is None or lo <= 0:
            failed.append("research expectancy")
        pf = research.get("profit_factor")
        if pf is None or pf < GATES["research_pf"]:
            failed.append("research profit factor")
    if not (slip2.get("n") and (slip2.get("expectancy_r") or 0) > 0):
        failed.append("2x slippage")
    if holdout.get("n", 0) < GATES["holdout_trades"]:
        failed.append("hold-out trades")
    else:
        if not (holdout.get("expectancy_r") or 0) > 0:
            failed.append("hold-out expectancy")
        pf = holdout.get("profit_factor")
        if pf is None or pf < GATES["holdout_pf"]:
            failed.append("hold-out profit factor")
    return failed


def _filter(sigs, frame, base, side, kind, rows, sector, use_regime, use_sector):
    kept = []
    for s in sigs:
        day = base.days[frame.day[s.i]]
        if use_regime and not regime_allows(regime_before(rows, day), side, kind):
            continue
        if use_sector:
            close_min = frame.end_min[s.i]
            if not sector_confirms(sector.get(day), close_min, side):
                continue
        kept.append(s)
    return kept


_ROWS: list[dict] | None = None
_SECTOR: dict[str, dict] = {}
_END: _dt.date | None = None


def _init(rows, end_iso):
    global _ROWS, _END
    _ROWS = rows
    _END = _dt.date.fromisoformat(end_iso)


def _sector(idx: str) -> dict:
    if idx not in _SECTOR:
        _SECTOR[idx] = sessions_of(idx, config.RESEARCH_START, _END)
    return _SECTOR[idx]


def one_stock(meta: dict) -> dict:
    sym = meta["symbol"]
    base = bt.load_base(sym, config.RESEARCH_START, _END)
    if len(base.days) < MIN_SESSIONS:
        return {"symbol": sym, "skipped": "only %d sessions" % len(base.days)}
    frame = bt.Frame(base, TIMEFRAME)
    sector = _sector(meta["sector_index"])
    books = {}
    for name, kind in FAMILIES:
        params = S.STRATEGIES[name][2][0]
        fn = S.STRATEGIES[name][1]
        raw = {side: bt.signals(frame, fn, params, side) for side in (1, -1)}
        for book, use_regime, wide, use_sector in BOOKS:
            trades, slip = [], []
            kw = {"stop_min_atr": WIDE_MIN_ATR, "stop_max_atr": WIDE_MAX_ATR} if wide else {}
            for side in (1, -1):
                sigs = _filter(raw[side], frame, base, side, kind, _ROWS, sector, use_regime, use_sector)
                trades += bt.simulate(base, sigs, side, EXIT, **kw)
                slip += bt.simulate(base, sigs, side, EXIT, slip_mult=2.0, **kw)
            books["%s|%s" % (name, book)] = {"trades": trades, "slip2": slip}
    return {"symbol": sym, "sector": meta["sector_index"], "books": books}


def _split(trades: list[dict]) -> tuple[list[dict], list[dict]]:
    cut = config.HOLDOUT_START.isoformat()
    return [t for t in trades if t["date"] < cut], [t for t in trades if t["date"] >= cut]


def run(symbols: list[dict] | None = None, workers: int = 6, log=print) -> dict:
    rows = regime_rows()
    end = store.ist_today()
    metas = symbols or universe.stocks()
    OUT.mkdir(parents=True, exist_ok=True)
    pooled: dict[str, dict[str, list]] = {}
    skipped = []
    with ProcessPoolExecutor(workers, initializer=_init, initargs=(rows, end.isoformat())) as ex:
        for k, doc in enumerate(ex.map(one_stock, metas), 1):
            if doc.get("skipped"):
                skipped.append(doc)
                log("%3d/%d %-12s skipped: %s" % (k, len(metas), doc["symbol"], doc["skipped"]))
                continue
            for key, pack in doc["books"].items():
                slot = pooled.setdefault(key, {"trades": [], "slip2": []})
                slot["trades"] += pack["trades"]
                slot["slip2"] += pack["slip2"]
            log("%3d/%d %-12s ok" % (k, len(metas), doc["symbol"]))
    books = []
    for name, kind in FAMILIES:
        params = S.STRATEGIES[name][2][0]
        for book, *_ in BOOKS:
            key = "%s|%s" % (name, book)
            pack = pooled.get(key, {"trades": [], "slip2": []})
            research, hold = _split(pack["trades"])
            slip_r, _ = _split(pack["slip2"])
            st_r, st_h, st_s = stats(research), stats(hold), stats(slip_r)
            failed = judge(st_r, st_h, st_s)
            books.append({
                "id": key, "family": name, "label": S.STRATEGIES[name][0], "kind": kind,
                "params": params, "book": book, "timeframe": TIMEFRAME, "exit": EXIT,
                "research": st_r, "holdout": st_h, "research_2x_slippage": st_s,
                "failed": failed, "verdict": "candidate" if not failed else "rejected",
            })
            log("%-28s research n=%s exp=%s hold n=%s exp=%s %s" % (
                key, st_r.get("n"), st_r.get("expectancy_r"), st_h.get("n"), st_h.get("expectancy_r"),
                "CANDIDATE" if not failed else "rejected: " + ", ".join(failed)))
    passed = [b["id"] for b in books if b["verdict"] == "candidate"]
    summary = {
        "version": VERSION,
        "generated": _dt.datetime.now().isoformat(timespec="seconds"),
        "period": {"research": [config.RESEARCH_START.isoformat(),
                                (config.HOLDOUT_START - _dt.timedelta(days=1)).isoformat()],
                   "holdout_from": config.HOLDOUT_START.isoformat()},
        "pre_registered": {
            "families": [{"id": n, "kind": k, "params": S.STRATEGIES[n][2][0]} for n, k in FAMILIES],
            "timeframe": TIMEFRAME, "exit": EXIT, "sides": ["LONG", "SHORT"],
            "wide_stop_atr": [WIDE_MIN_ATR, WIDE_MAX_ATR],
            "regime": {"trend": TREND_RULE, "range": RANGE_RULE, "known": "previous session's close"},
            "sector": "sector index moved with the side from the open to the last bar closed by the signal",
            "gates": GATES,
            "books_judged": len(FAMILIES) * len(BOOKS),
        },
        "stocks": len(metas) - len(skipped),
        "skipped": skipped,
        "books": books,
        "candidates": passed,
        "notes": [
            "Rules were fixed before the run. No setting was chosen from these results.",
            "Trades are pooled across the NIFTY 100. Same-day trades are one bootstrap cluster.",
            "The hold-out starts %s. These filtered books were not fitted on it, but the window itself was already seen in the Phase 4 study of other configurations."
            % config.HOLDOUT_START.isoformat(),
            "%d books were judged. A single pass would still need paper trading; none is promoted automatically."
            % (len(FAMILIES) * len(BOOKS)),
            "A pass is a research candidate only. No intraday calls are generated and no production strategy is changed.",
            "Today's NIFTY 100 membership is used for the past (survivorship bias).",
        ],
    }
    (OUT / "summary.json").write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return summary


def main(argv: list[str]) -> int:
    syms = None
    if argv:
        want = set(argv)
        syms = [s for s in universe.stocks() if s["symbol"] in want]
    run(syms)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
