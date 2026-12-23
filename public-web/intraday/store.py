"""5-minute bar store: Upstox v3 historical candles (public, split/bonus adjusted, from Jan 2022) saved
as gzip CSV, one file per symbol and month: workspace/bars/5m/SYMBOL/YYYY-MM.csv.gz (t,o,h,l,c,v).

A month that has ended is fetched once and kept. The current month is re-fetched on every sync. Today's
session (still open) is never stored: callers add it from the intraday endpoint.

    py -m intraday.store sync                 # every symbol, Jan 2022 to last month + this month
    py -m intraday.store sync RELIANCE TCS    # some symbols
    py -m intraday.store quality              # rebuild workspace/bars/quality.json"""

from __future__ import annotations

import csv
import datetime as _dt
import gzip
import io
import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import universe
from .bars import Bar, by_day, minute_of_session

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent / "workspace" / "bars"
FIRST_MONTH = (2022, 1)
API = "https://api.upstox.com/v3/historical-candle/{key}/minutes/5/{to}/{frm}"
INTRADAY_API = "https://api.upstox.com/v3/historical-candle/intraday/{key}/minutes/5"
WORKERS = 6
RETRIES = 4
BARS_PER_SESSION = 75


class StoreError(RuntimeError):
    pass


def ist_now() -> _dt.datetime:
    return _dt.datetime.now(_dt.timezone.utc).replace(tzinfo=None) + _dt.timedelta(hours=5, minutes=30)


def ist_today() -> _dt.date:
    return ist_now().date()


def session_closed(day: _dt.date) -> bool:
    """True once `day` is today and past 15:35 IST, so today's bars are final and can be stored."""
    now = ist_now()
    return day == now.date() and now.time() >= _dt.time(15, 35)


def _get_json(url: str, timeout: int = 30) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/json", "User-Agent": "india-intraday/1.0"})
    wait = 1.0
    for attempt in range(RETRIES):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                if attempt < RETRIES - 1:
                    time.sleep(wait)
                    wait *= 2
                    continue
            raise StoreError("HTTP %s for %s" % (e.code, url)) from e
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            if attempt < RETRIES - 1:
                time.sleep(wait)
                wait *= 2
                continue
            raise StoreError("%s for %s" % (e, url)) from e
    raise StoreError("gave up on " + url)


def parse_candles(rows: list) -> list[Bar]:
    """Upstox [ts, o, h, l, c, volume, oi] rows (newest first, ts with +05:30) -> Bars, oldest first,
    IST-naive, de-duplicated by time."""
    seen = {}
    for r in rows:
        t = _dt.datetime.fromisoformat(r[0]).replace(tzinfo=None)
        seen[t] = Bar(t, float(r[1]), float(r[2]), float(r[3]), float(r[4]), float(r[5] or 0))
    return [seen[t] for t in sorted(seen)]


def _month_bounds(y: int, m: int) -> tuple[_dt.date, _dt.date]:
    first = _dt.date(y, m, 1)
    nxt = _dt.date(y + (m == 12), m % 12 + 1, 1)
    return first, nxt - _dt.timedelta(days=1)


def fetch_month(key: str, y: int, m: int, today: _dt.date | None = None) -> list[Bar]:
    """One calendar month of 5-minute bars, completed sessions only (today's bars are dropped)."""
    today = today or ist_today()
    first, last = _month_bounds(y, m)
    last = min(last, today - _dt.timedelta(days=1))
    if last < first:
        return []
    url = API.format(key=urllib.parse.quote(key, safe=""), to=last.isoformat(), frm=first.isoformat())
    doc = _get_json(url)
    return [b for b in parse_candles((doc.get("data") or {}).get("candles") or []) if b.t.date() <= last]


def fetch_today(key: str) -> list[Bar]:
    """Today's bars so far (the last one may still be forming)."""
    doc = _get_json(INTRADAY_API.format(key=urllib.parse.quote(key, safe="")))
    return parse_candles((doc.get("data") or {}).get("candles") or [])


def _path(sym: str, y: int, m: int, root: Path = ROOT) -> Path:
    return root / "5m" / sym / ("%04d-%02d.csv.gz" % (y, m))


def write_month(sym: str, y: int, m: int, bars: list[Bar], root: Path = ROOT) -> Path:
    p = _path(sym, y, m, root)
    p.parent.mkdir(parents=True, exist_ok=True)
    buf = io.StringIO()
    w = csv.writer(buf, lineterminator="\n")
    w.writerow(["t", "o", "h", "l", "c", "v"])
    for b in bars:
        w.writerow([b.t.strftime("%Y-%m-%d %H:%M"), b.o, b.h, b.l, b.c, int(b.v)])
    tmp = p.with_suffix(".tmp")
    with gzip.open(tmp, "wt", encoding="utf-8", newline="") as fh:
        fh.write(buf.getvalue())
    tmp.replace(p)
    return p


def read_month(sym: str, y: int, m: int, root: Path = ROOT) -> list[Bar] | None:
    p = _path(sym, y, m, root)
    if not p.exists():
        return None
    with gzip.open(p, "rt", encoding="utf-8", newline="") as fh:
        return [Bar(_dt.datetime.strptime(r["t"], "%Y-%m-%d %H:%M"), float(r["o"]), float(r["h"]), float(r["l"]),
                    float(r["c"]), float(r["v"])) for r in csv.DictReader(fh)]


def months(start: tuple[int, int], end: tuple[int, int]) -> list[tuple[int, int]]:
    out, (y, m) = [], start
    while (y, m) <= end:
        out.append((y, m))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def untradable(b: Bar) -> bool:
    """A flat zero-volume stock bar: no trade printed (from Aug 2026, the 15:15 and 15:20 bars of closing
    auction (CAS) stocks look like this, since continuous trading stops at 15:15)."""
    return b.v <= 0 and b.o == b.h == b.l == b.c


def load(sym: str, start: _dt.date | None = None, end: _dt.date | None = None, root: Path = ROOT,
         drop_untradable: bool = True) -> list[Bar]:
    """Stored session bars for sym between start and end (inclusive), oldest first. Stock bars with no
    trade are dropped unless drop_untradable is False (index bars always have zero volume and are kept)."""
    start = start or _dt.date(*FIRST_MONTH, 1)
    end = end or ist_today()
    drop = drop_untradable and sym not in universe.INDICES
    out: list[Bar] = []
    for y, m in months((start.year, start.month), (end.year, end.month)):
        rows = read_month(sym, y, m, root) or []
        out += [repair(b) for b in rows if start <= b.t.date() <= end and 0 <= minute_of_session(b.t) < 375
                and not (drop and untradable(b))]
    return out


def repair(b: Bar) -> Bar:
    """Widen high/low to hold open and close (Upstox's 2024-06-25 09:15 bar has the open outside the range
    for a few stocks). Raw files keep the vendor values; the quality report counts them."""
    if b.l <= min(b.o, b.c) and b.h >= max(b.o, b.c):
        return b
    return b._replace(h=max(b.h, b.o, b.c), l=min(b.l, b.o, b.c))


def special_sessions(root: Path = ROOT, min_bars: int = 60) -> set[_dt.date]:
    """Exchange-wide short sessions (Muhurat, Saturday DR drills): NIFTY 50 sessions under min_bars bars.
    Research skips them."""
    return {d for d, v in by_day(load("NIFTY50", root=root)).items() if len(v) < min_bars}


def sync_symbol(sym: str, key: str, today: _dt.date | None = None, root: Path = ROOT,
                start: tuple[int, int] = FIRST_MONTH) -> dict:
    """Fetch the months from `start` this symbol is missing (and always the current month). -> summary."""
    today = today or ist_today()
    fetched = kept = 0
    errors = []
    for y, m in months(max(start, FIRST_MONTH), (today.year, today.month)):
        current = (y, m) == (today.year, today.month)
        if not current and _path(sym, y, m, root).exists():
            kept += 1
            continue
        try:
            bars = fetch_month(key, y, m, today)
            if current and session_closed(today):
                done = {b.t for b in bars}
                bars += [b for b in fetch_today(key)
                         if b.t.date() == today and 0 <= minute_of_session(b.t) < 375 and b.t not in done]
        except StoreError as e:
            errors.append("%04d-%02d: %s" % (y, m, e))
            continue
        write_month(sym, y, m, bars, root)
        fetched += 1
    return {"symbol": sym, "fetched": fetched, "kept": kept, "errors": errors}


def sync(symbols: list[str] | None = None, root: Path = ROOT, log=print,
         start: tuple[int, int] = FIRST_MONTH) -> list[dict]:
    inst = universe.instruments()
    todo = [(s, inst[s]) for s in (symbols or list(inst)) if s in inst]
    unknown = [s for s in (symbols or []) if s not in inst]
    if unknown:
        log("not in the universe: " + ", ".join(unknown))
    out = []
    t0 = time.time()
    with ThreadPoolExecutor(WORKERS) as ex:
        for i, r in enumerate(ex.map(lambda sk: sync_symbol(sk[0], sk[1], root=root, start=start), todo), 1):
            out.append(r)
            log("%3d/%d %-14s fetched %3d kept %3d%s" % (i, len(todo), r["symbol"], r["fetched"], r["kept"],
                                                      ("  ERR " + r["errors"][0]) if r["errors"] else ""))
    log("sync done in %.0f s" % (time.time() - t0))
    return out


def quality(sym: str, root: Path = ROOT, ref_days: set[_dt.date] | None = None,
            special: set[_dt.date] | None = None) -> dict:
    """Data checks for one symbol over normal sessions (special ones skipped): sessions missing against
    the reference calendar from the symbol's first session, short sessions, out-of-session bars, bad OHLC,
    no-trade bars (CAS auction bars from Aug 2026 are expected) and bar-to-bar jumps over 10 %. A few bad
    OHLC bars are tolerated: load() repairs them."""
    special = special or set()
    raw: list[Bar] = []
    for p in sorted((root / "5m" / sym).glob("*.csv.gz")):
        y, m = map(int, p.name[:7].split("-"))
        raw += read_month(sym, y, m, root) or []
    if not raw:
        return {"symbol": sym, "ok": False, "sessions": 0, "problem": "no data"}
    outside = sum(1 for b in raw if not 0 <= minute_of_session(b.t) < 375)
    days = {d: v for d, v in by_day(raw).items() if d not in special}
    if not days:
        return {"symbol": sym, "ok": False, "sessions": 0, "problem": "no normal sessions"}
    first = min(days)
    short = {d.isoformat(): len(v) for d, v in days.items() if len(v) < BARS_PER_SESSION}
    bad = sum(1 for b in raw if not (b.l <= min(b.o, b.c) and b.h >= max(b.o, b.c) and b.l > 0))
    flat = [b for rows in days.values() for b in rows]
    no_trade = sum(1 for b in flat if untradable(b))
    cas_bars = sum(1 for b in flat if untradable(b) and b.t.time() >= _dt.time(15, 15))
    jumps = [b.t.strftime("%Y-%m-%d %H:%M") for a, b in zip(flat, flat[1:]) if a.c and abs(b.o / a.c - 1) > 0.10]
    missing = sorted(d.isoformat() for d in (ref_days or set()) - set(days) - special if d >= first)
    return {"symbol": sym, "first": first.isoformat(), "last": max(days).isoformat(), "sessions": len(days),
            "missing_sessions": missing[:20], "missing_count": len(missing), "short_sessions": len(short),
            "short_examples": dict(list(short.items())[:5]), "outside_session_bars": outside, "bad_ohlc": bad,
            "no_trade_bars": no_trade, "no_trade_auction_bars": cas_bars, "jumps_over_10pct": jumps[:10],
            "ok": bad <= 3 and len(missing) <= 5 and len(short) <= max(5, len(days) // 50)}


def quality_report(root: Path = ROOT) -> dict:
    ref = by_day(load("NIFTY50", root=root))
    special = {d for d, v in ref.items() if len(v) < 60}
    ref_days = set(ref) - special
    rows = []
    for d in sorted(p for p in (root / "5m").iterdir() if p.is_dir()):
        idx = d.name in universe.INDICES
        q = quality(d.name, root, ref_days, special)
        if idx:
            q["no_trade_bars"] = q["no_trade_auction_bars"] = None
        rows.append(q)
    rep = {"generated": _dt.datetime.now().isoformat(timespec="seconds"), "reference_sessions": len(ref_days),
           "special_sessions": sorted(d.isoformat() for d in special),
           "symbols": len(rows), "ok": sum(1 for r in rows if r.get("ok")), "rows": rows}
    (root / "quality.json").write_text(json.dumps(rep, indent=1), encoding="utf-8")
    return rep


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("sync", "quality"):
        print(__doc__)
        return 2
    if argv[0] == "sync":
        res = sync(argv[1:] or None)
        return 1 if any(r["errors"] for r in res) else 0
    rep = quality_report()
    print("%d of %d symbols pass; %d reference sessions" % (rep["ok"], rep["symbols"], rep["reference_sessions"]))
    for r in rep["rows"]:
        if not r.get("ok"):
            print("  %-14s sessions %4s missing %4s short %4s bad %s" % (
                r["symbol"], r.get("sessions"), r.get("missing_count"), r.get("short_sessions"), r.get("bad_ohlc")))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
