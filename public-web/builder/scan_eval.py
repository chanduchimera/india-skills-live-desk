"""Does the swing scanner's score pick better stocks? Runs builder.swing_scan on every 5th session of the TRAIN
period and measures what each stock did over the next 20 sessions (next open to the open 20 sessions later),
minus the average of all eligible stocks that day. Selection quality only: no stops, no costs.

    py -m builder.scan_eval
"""

from __future__ import annotations

import collections
import datetime as _dt
import json
import sys
import time
from concurrent.futures import ProcessPoolExecutor

from intraday import stats

from . import daily, swing_backtest, swing_scan

OUT = swing_backtest.OUT
HOLD = 20
STEP = 5
LISTS = ("strong_bullish", "breakout", "pullback", "event_driven", "avoid")


def forward(bars: list[daily.DayBar], asof: _dt.date, hold: int = HOLD) -> float | None:
    """% from the open after `asof` to the open `hold` sessions later; None if not available or a gap in data."""
    ds = [b.d for b in bars]
    import bisect

    i = bisect.bisect_right(ds, asof)
    if i + hold >= len(bars) or ds[i - 1] != asof:
        return None
    return (bars[i + hold].o / bars[i].o - 1) * 100


def one(asof: _dt.date) -> list[dict]:
    res = swing_scan.scan(asof, with_catalysts=False)
    ev = daily.events()
    out = []
    for r in res["rows"]:
        bars = daily.load(r["symbol"])
        f = forward(bars, asof)
        if f is None:
            continue
        end = bars[min(len(bars) - 1, [b.d for b in bars].index(asof) + HOLD + 1)].d
        if any(asof < x <= end for x in ev.get(r["symbol"], ())):
            continue                                   # a corporate-action break inside the window
        out.append({"d": asof.isoformat(), "symbol": r["symbol"], "score": r["score"], "lists": r["lists"], "fwd": f})
    if out:
        mean = sum(x["fwd"] for x in out) / len(out)
        for x in out:
            x["excess"] = x["fwd"] - mean
    return out


def evaluate(rows: list[dict]) -> dict:
    by_day: dict[str, list] = collections.defaultdict(list)
    for x in rows:
        by_day[x["d"]].append(x)
    quint: dict[int, dict[str, list]] = collections.defaultdict(lambda: collections.defaultdict(list))
    lists: dict[str, dict[str, list]] = collections.defaultdict(lambda: collections.defaultdict(list))
    for d, xs in by_day.items():
        xs.sort(key=lambda x: x["score"])
        n = len(xs)
        for k, x in enumerate(xs):
            quint[min(4, k * 5 // n) + 1][d].append(x["excess"])
            for l in x["lists"]:
                lists[l][d].append(x["excess"])
    z = stats.z_for(0.90, 5 + len(LISTS))

    def block(groups: dict[str, list]) -> dict:
        cm = stats.clustered_mean(groups.values(), z)
        r = lambda v: None if v is None else round(v, 3)  # noqa: E731
        return {"n": cm["n"], "dates": cm["days"], "mean_excess_pct": r(cm["mean"]), "ci_low": r(cm["lo"]),
                "ci_high": r(cm["hi"]), "beat_average_share": r(cm["hit"] * 100 if cm["hit"] is not None else None)}

    return {"quintiles": {q: block(quint[q]) for q in sorted(quint)},
            "lists": {l: block(lists[l]) for l in LISTS if l in lists}}


def run(log=print) -> dict:
    start, end = swing_backtest.SPLITS["train"]
    days = [b.d for b in daily.load("NIFTY50") if start <= b.d <= end][::STEP]
    t0 = time.time()
    rows: list[dict] = []
    with ProcessPoolExecutor(6) as ex:
        for k, part in enumerate(ex.map(one, days), 1):
            rows += part
            if k % 50 == 0:
                log("%d/%d dates, %.0fs" % (k, len(days), time.time() - t0))
    doc = {"version": swing_scan.VERSION, "split": "train", "period": [start.isoformat(), end.isoformat()],
           "dates": len(days), "hold_sessions": HOLD, "step_sessions": STEP, **evaluate(rows),
           "notes": ["Excess = stock's 20-session return minus the average eligible stock's on the same date.",
                     "No costs or stops: this measures selection, not a tradable strategy.",
                     "Scans run without the NSE calendar (it starts in 2021), so the event list here is "
                     "price / volume events only.",
                     "Overlapping 20-session windows (every 5 sessions): intervals cluster by scan date only and "
                     "are therefore optimistic."]}
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "scan_eval.json").write_text(json.dumps(doc), encoding="utf-8")
    log("done in %.0fs" % (time.time() - t0))
    return doc


def main(argv: list[str]) -> int:
    doc = run()
    for q, b in doc["quintiles"].items():
        print("quintile %s: %s" % (q, b))
    for l, b in doc["lists"].items():
        print("%-15s %s" % (l, b))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
