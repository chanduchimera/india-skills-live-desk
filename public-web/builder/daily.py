"""Daily bar store for the NIFTY 100 and the context indices: Upstox v3 daily candles (public, split / bonus
adjusted) from 2010, one gzip CSV per symbol: workspace/builder/daily/SYMBOL.csv.gz (d,o,h,l,c,v).

Only completed sessions are stored (today is added after 15:35 IST). A sync re-fetches the whole history,
because vendors re-adjust past prices after every split or bonus.

    py -m builder.daily sync                 # every symbol
    py -m builder.daily sync RELIANCE TCS
    py -m builder.daily quality              # workspace/builder/daily/quality.json (+ Yahoo cross-check)"""

from __future__ import annotations

import csv
import datetime as _dt
import gzip
import io
import json
import statistics
import sys
import time
import urllib.parse
from collections import namedtuple
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from intraday import store, universe

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "workspace" / "builder" / "daily"
FIRST_DAY = _dt.date(2010, 1, 1)
CHUNK_YEARS = 5          # Upstox rejects daily ranges longer than about 10 years
API = "https://api.upstox.com/v3/historical-candle/{key}/days/1/{to}/{frm}"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/{sym}?period1={p1}&period2={p2}&interval=1d"
WORKERS = 3
PAUSE_S = 0.4            # between requests per worker (Upstox answers 429 to bursts)
JUMP = 0.20              # close-to-open move flagged for review (possible unadjusted corporate action)
RATIO_BREAK = 0.03       # day-over-day change in Upstox / Yahoo close ratio that marks an adjustment mismatch

DayBar = namedtuple("DayBar", "d o h l c v")


def chunks(start: _dt.date, end: _dt.date, years: int = CHUNK_YEARS) -> list[tuple[_dt.date, _dt.date]]:
    out, a = [], start
    while a <= end:
        b = min(end, _dt.date(a.year + years, a.month, a.day) - _dt.timedelta(days=1))
        out.append((a, b))
        a = b + _dt.timedelta(days=1)
    return out


def last_complete_day(now: _dt.datetime | None = None) -> _dt.date:
    now = now or store.ist_now()
    return now.date() if now.time() >= _dt.time(15, 35) else now.date() - _dt.timedelta(days=1)


def parse(rows: list) -> list[DayBar]:
    seen = {}
    for r in rows:
        d = _dt.date.fromisoformat(r[0][:10])
        seen[d] = DayBar(d, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5] or 0))
    return [seen[d] for d in sorted(seen)]


def fetch(key: str, start: _dt.date = FIRST_DAY, end: _dt.date | None = None) -> list[DayBar]:
    end = end or last_complete_day()
    rows: list = []
    for a, b in chunks(start, end):
        url = API.format(key=urllib.parse.quote(key, safe=""), to=b.isoformat(), frm=a.isoformat())
        rows += (store._get_json(url).get("data") or {}).get("candles") or []
        time.sleep(PAUSE_S)
    return [x for x in parse(rows) if x.d <= end]


def _path(sym: str, root: Path = ROOT) -> Path:
    return root / (sym + ".csv.gz")


def write(sym: str, bars: list[DayBar], root: Path = ROOT) -> Path:
    p = _path(sym, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(DayBar._fields)
    for b in bars:
        w.writerow([b.d.isoformat(), b.o, b.h, b.l, b.c, int(b.v)])
    tmp = p.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as fh:
        fh.write(buf.getvalue())
    tmp.replace(p)
    return p


def trim_sparse(bars: list[DayBar], gap_days: int = 30) -> list[DayBar]:
    """Drop history before the last gap of over `gap_days` calendar days (Upstox returns a few monthly rows
    before some listings, e.g. MAZDOCK from 2017 although it listed in 2020)."""
    cut = 0
    for i in range(1, len(bars)):
        if (bars[i].d - bars[i - 1].d).days > gap_days:
            cut = i
    return bars[cut:]


def load(sym: str, root: Path = ROOT, start: _dt.date | None = None, end: _dt.date | None = None,
         raw: bool = False) -> list[DayBar]:
    """Stored bars, oldest first; pre-listing rows trimmed unless raw (the file keeps the vendor rows)."""
    p = _path(sym, root)
    if not p.exists():
        return []
    with gzip.open(p, "rt", encoding="utf-8", newline="") as fh:
        out = [DayBar(_dt.date.fromisoformat(r["d"]), float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]),
                      float(r["v"])) for r in csv.DictReader(fh)]
    out = out if raw else trim_sparse(out)
    return [b for b in out if (start is None or b.d >= start) and (end is None or b.d <= end)]


def weekly(bars: list[DayBar]) -> list[DayBar]:
    """ISO-week bars dated on the week's last session. The current week is included as it stands."""
    out: list[DayBar] = []
    wk = None
    for b in bars:
        k = b.d.isocalendar()[:2]
        if k != wk:
            out.append(b)
            wk = k
        else:
            p = out[-1]
            out[-1] = DayBar(b.d, p.o, max(p.h, b.h), min(p.l, b.l), b.c, p.v + b.v)
    return out


def sync(symbols: list[str] | None = None, root: Path = ROOT, log=print, force: bool = False) -> list[dict]:
    """Fetch every symbol (or `symbols`). A file already written today is kept unless force."""
    inst = universe.instruments()
    todo = [(s, inst[s]) for s in (symbols or list(inst)) if s in inst]
    today = _dt.date.today()

    def one(sk):
        s, k = sk
        p = _path(s, root)
        if not force and p.exists() and _dt.date.fromtimestamp(p.stat().st_mtime) == today:
            return {"symbol": s, "bars": -1, "first": "kept"}
        try:
            bars = fetch(k)
        except store.StoreError as e:
            return {"symbol": s, "bars": 0, "error": str(e)}
        if bars:
            write(s, bars, root)
        return {"symbol": s, "bars": len(bars), "first": bars[0].d.isoformat() if bars else None}

    out, t0 = [], time.time()
    with ThreadPoolExecutor(WORKERS) as ex:
        for i, r in enumerate(ex.map(one, todo), 1):
            out.append(r)
            log("%3d/%d %-16s %5d bars from %s%s" % (i, len(todo), r["symbol"], r["bars"], r.get("first"),
                                                    ("  ERR " + r["error"]) if r.get("error") else ""))
    log("daily sync done in %.0f s" % (time.time() - t0))
    return out


def quality(sym: str, bars: list[DayBar], ref_days: set[_dt.date], index: bool = False) -> dict:
    """Missing sessions against the NIFTY 50 calendar from the symbol's first day, extra sessions, bad OHLC,
    zero-volume days (stocks only) and close-to-open jumps over 20 %."""
    if not bars:
        return {"symbol": sym, "ok": False, "sessions": 0, "problem": "no data"}
    days = {b.d for b in bars}
    first, last = bars[0].d, bars[-1].d
    missing = sorted(d for d in ref_days if first <= d <= last and d not in days)
    extra = sorted(d for d in days if d not in ref_days)
    bad = [b.d.isoformat() for b in bars if not (0 < b.l <= min(b.o, b.c) and b.h >= max(b.o, b.c))]
    zero = [] if index else [b.d.isoformat() for b in bars if b.v <= 0]
    jumps = [b.d.isoformat() for a, b in zip(bars, bars[1:]) if a.c and abs(b.o / a.c - 1) > JUMP]
    return {"symbol": sym, "first": first.isoformat(), "last": last.isoformat(), "sessions": len(bars),
            "missing_count": len(missing), "missing": [d.isoformat() for d in missing[:10]],
            "extra_count": len(extra), "extra": [d.isoformat() for d in extra[:10]],
            "bad_ohlc": len(bad), "bad_examples": bad[:5], "zero_volume_days": len(zero),
            "jumps_over_20pct": jumps[:10],
            "ok": len(missing) <= 5 and len(bad) <= 3 and len(zero) <= 5}


def yahoo(sym: str, start: _dt.date = FIRST_DAY, end: _dt.date | None = None) -> dict[_dt.date, float]:
    """Yahoo split-adjusted (not dividend-adjusted) closes for SYMBOL.NS: an independent source for the
    adjustment check. {} on failure."""
    import momentum_engine
    end = end or _dt.date.today()
    p1 = int(_dt.datetime(start.year, start.month, start.day).timestamp())
    p2 = int(_dt.datetime(end.year, end.month, end.day).timestamp()) + 86400
    try:
        res = json.loads(momentum_engine._get(YAHOO.format(sym=urllib.parse.quote(sym + ".NS"), p1=p1, p2=p2)))
        r = res["chart"]["result"][0]
    except Exception:  # noqa: BLE001
        return {}
    ist = _dt.timezone(_dt.timedelta(hours=5, minutes=30))
    closes = r["indicators"]["quote"][0]["close"]
    return {_dt.datetime.fromtimestamp(t, ist).date(): c for t, c in zip(r.get("timestamp") or [], closes) if c}


def adjustment_check(bars: list[DayBar], other: dict[_dt.date, float], hold: int = 5) -> dict:
    """Compare Upstox closes with an independent split-adjusted series. If one source missed a corporate action,
    the ratio of their closes steps on that day and stays changed ('step'); a one-day bad print in either source
    makes the ratio jump and come back ('spike'). A step is put on whichever source has the larger move that day:
    'upstox_steps' are days the Upstox series has an unadjusted price jump (backtests must not hold across them).
    Ratios from day i are compared with day i+hold, so steps closer than `hold` days are seen as one."""
    common = [(b.d, b.c, other[b.d]) for b in bars if other.get(b.d)]
    if len(common) < 20:
        return {"common_days": len(common), "checked": False}
    ratio = [u / o for _, u, o in common]
    steps, spikes = [], []
    base, in_spike = ratio[0], False
    for i in range(1, len(common)):
        if abs(ratio[i] / base - 1) <= RATIO_BREAK:
            base, in_spike = ratio[i], False
            continue
        later = ratio[min(i + hold, len(ratio) - 1)]
        if abs(later / base - 1) <= RATIO_BREAK:
            if not in_spike:
                spikes.append((common[i][0].isoformat(), round(ratio[i] / base, 3)))
            in_spike = True
            continue
        ru = common[i][1] / common[i - 1][1] - 1
        ro = common[i][2] / common[i - 1][2] - 1
        steps.append({"day": common[i][0].isoformat(), "factor": round(ratio[i] / base, 3),
                      "upstox_move_pct": round(ru * 100, 1), "other_move_pct": round(ro * 100, 1),
                      "in": "upstox" if abs(ru) > abs(ro) else "other"})
        base, in_spike = ratio[i], False
    med = statistics.median(abs(r - 1) for r in ratio) * 100
    return {"common_days": len(common), "checked": True, "median_gap_pct": round(med, 3),
            "steps": steps[:10], "upstox_steps": [s["day"] for s in steps if s["in"] == "upstox"],
            "spikes": len(spikes), "spike_examples": spikes[:5]}


def intraday_check(sym: str, bars: list[DayBar]) -> dict:
    """Daily high / low against the 5-minute store (2022 on): share of days that differ by over 0.2 %."""
    five = store.load(sym)
    if not five:
        return {"days": 0}
    hl: dict[_dt.date, list[float]] = {}
    for b in five:
        x = hl.setdefault(b.t.date(), [b.h, b.l])
        x[0], x[1] = max(x[0], b.h), min(x[1], b.l)
    diff = n = 0
    for b in bars:
        x = hl.get(b.d)
        if x:
            n += 1
            diff += abs(x[0] / b.h - 1) > 0.002 or abs(x[1] / b.l - 1) > 0.002
    return {"days": n, "differ_pct": round(diff / n * 100, 2) if n else None}


def reference_days(all_bars: dict[str, list[DayBar]], index: str = "NIFTY50") -> tuple[set, list]:
    """Normal sessions: NIFTY 50 days on which at least half the stocks listed by then have a bar. Special
    sessions (weekend budget days, DR drills, Muhurat) that the vendor has for only a few stocks are left out.
    -> (normal days, special days)."""
    stocks = {s: b for s, b in all_bars.items() if s not in universe.INDICES and b}
    count: dict[_dt.date, int] = {}
    for b in stocks.values():
        for x in b:
            count[x.d] = count.get(x.d, 0) + 1
    firsts = sorted(b[0].d for b in stocks.values())
    normal, special = set(), []
    for x in all_bars.get(index, []):
        listed = sum(1 for f in firsts if f <= x.d)
        (normal.add(x.d) if listed and count.get(x.d, 0) >= listed / 2 else special.append(x.d))
    return normal, sorted(special)


def quality_report(root: Path = ROOT, cross_check: bool = True, log=print) -> dict:
    syms = sorted(p.name[:-7] for p in root.glob("*.csv.gz"))
    all_bars = {s: load(s, root) for s in syms}
    ref_days, special = reference_days(all_bars)

    def one(s):
        bars = all_bars[s]
        idx = s in universe.INDICES
        q = quality(s, bars, ref_days, idx)
        q["trimmed_rows"] = len(load(s, root, raw=True)) - len(bars)
        if cross_check and not idx:
            q["yahoo"] = adjustment_check(bars, yahoo(s))
            q["vs_5min"] = intraday_check(s, bars)
        return q

    with ThreadPoolExecutor(WORKERS) as ex:
        rows = list(ex.map(one, syms))
    events, unreliable = {}, {}
    for r in rows:
        if r["symbol"] in universe.INDICES:
            continue
        ev, bad = split_events((r.get("yahoo") or {}).get("upstox_steps", []), r.get("jumps_over_20pct", []))
        if ev:
            events[r["symbol"]] = ev
        if bad:
            unreliable[r["symbol"]] = bad
    rep = {"generated": _dt.datetime.now().isoformat(timespec="seconds"), "source": "Upstox v3 daily (adjusted)",
           "reference": "NIFTY50 sessions traded by at least half the listed stocks",
           "reference_sessions": len(ref_days), "special_sessions": [d.isoformat() for d in special],
           "reference_first": min(ref_days).isoformat() if ref_days else None, "symbols": len(rows),
           "ok": sum(1 for r in rows if r.get("ok")), "events": events, "unreliable": unreliable, "rows": rows}
    root.mkdir(parents=True, exist_ok=True)
    (root / "quality.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    (root / "events.json").write_text(json.dumps({
        "note": "events: days with a price discontinuity in the Upstox daily series (unadjusted corporate action, "
                "or a close-to-open move over 20 %); a backtest must not enter on or hold across them. unreliable: "
                "periods where Upstox and Yahoo disagree repeatedly; excluded from research.",
        "events": events, "unreliable": unreliable}, indent=1), encoding="utf-8")
    return rep


def split_events(steps: list[str], jumps: list[str], cluster_days: int = 120,
                 cluster_min: int = 4) -> tuple[list[str], list[list[str]]]:
    """Upstox-side adjustment steps + 20 % jumps -> (single event days, unreliable [from, to] periods). Steps
    closer than cluster_days in runs of at least cluster_min mean noisy data, not one corporate action."""
    ds = sorted(_dt.date.fromisoformat(x) for x in steps)
    runs: list[list[_dt.date]] = []
    for x in ds:
        if runs and (x - runs[-1][-1]).days <= cluster_days:
            runs[-1].append(x)
        else:
            runs.append([x])
    bad = [[r[0].isoformat(), r[-1].isoformat()] for r in runs if len(r) >= cluster_min]
    single = {x.isoformat() for r in runs if len(r) < cluster_min for x in r} | set(jumps)
    in_bad = lambda s: any(a <= s <= b for a, b in bad)
    return sorted(s for s in single if not in_bad(s)), bad


def events(root: Path = ROOT) -> dict[str, set[_dt.date]]:
    p = root / "events.json"
    if not p.exists():
        return {}
    doc = json.loads(p.read_text(encoding="utf-8"))
    return {s: {_dt.date.fromisoformat(x) for x in v} for s, v in doc.get("events", {}).items()}


def unreliable(root: Path = ROOT) -> dict[str, list[tuple[_dt.date, _dt.date]]]:
    p = root / "events.json"
    if not p.exists():
        return {}
    doc = json.loads(p.read_text(encoding="utf-8"))
    return {s: [(_dt.date.fromisoformat(a), _dt.date.fromisoformat(b)) for a, b in v]
            for s, v in doc.get("unreliable", {}).items()}


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("sync", "quality"):
        print(__doc__)
        return 2
    if argv[0] == "sync":
        res = sync(argv[1:] or None)
        return 1 if any(r.get("error") for r in res) else 0
    rep = quality_report()
    print("%d of %d symbols pass; %d reference sessions from %s" % (
        rep["ok"], rep["symbols"], rep["reference_sessions"], rep["reference_first"]))
    for r in rep["rows"]:
        y = r.get("yahoo") or {}
        if not r.get("ok") or y.get("steps") or r.get("jumps_over_20pct"):
            print("  %-16s sessions %5s missing %4s bad %s zero-vol %s jumps %s steps %s" % (
                r["symbol"], r.get("sessions"), r.get("missing_count"), r.get("bad_ohlc"),
                r.get("zero_volume_days"), r.get("jumps_over_20pct"),
                [(s["day"], s["factor"], s["in"]) for s in y.get("steps", [])]))
    print("events:", rep["events"])
    print("unreliable periods:", rep["unreliable"])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
