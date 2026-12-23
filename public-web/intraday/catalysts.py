"""Event calendar per stock from NSE: quarterly results filing times (2007 to Jan 2025 from the legacy
results API, 2025 on from integrated filings) and tagged corporate announcements since 2022.

Each event is mapped to the session it can move: filed before 15:30 on a trading day -> that session,
later -> the next session. Saved to workspace/catalysts/SYMBOL.json, refreshed after a week.

    py -m intraday.catalysts sync [SYMBOL ...]

Not covered (no free historical source): analyst rating changes, management commentary, earnings
surprise versus estimates. Bulk / block deals are left for a later pass."""

from __future__ import annotations

import bisect
import datetime as _dt
import http.cookiejar
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import store, universe

OUT = store.HERE.parent / "workspace" / "catalysts"
UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130 Safari/537.36")
WARM = "https://www.nseindia.com/companies-listing/corporate-filings-insider-trading"
LEGACY = "https://www.nseindia.com/api/corporates-financial-results?index=equities&symbol=%s&period=Quarterly"
INTEGRATED = ("https://www.nseindia.com/api/integrated-filing-results?index=equities&symbol=%s"
              "&period_ended=all&type=Integrated%%20Filing-%%20Financials")
ANN = ("https://www.nseindia.com/api/corporate-announcements?index=equities&symbol=%s"
       "&from_date=%s&to_date=%s")
PAUSE = 1.0
MAX_AGE_DAYS = 7
STOCK_TIMEOUT = 240
VERSION = 2  # bump when fetch() changes what it collects; older files are refetched
FIRST_YEAR = 2022

# subject tags, from india-news ANN_TAGS, plus order wins
TAGS = [
    ("results", r"financial result|integrated filing.{0,3}financ|results? update|limited review"),
    ("dividend/bonus/split", r"\bdividend\b|\bbonus\b|sub-?division|stock split|split of|record date|book closure"),
    ("buyback", r"\bbuy-?back\b"),
    ("deal", r"acquisition|amalgamation|merger|demerger|scheme of arrangement|sale or disposal|"
             r"divest|disinvest|joint venture|restructuring|\bstake\b|binding agreement"),
    ("order", r"\border\b.{0,40}(?:win|won|receiv|bag|secur)|award of (?:contract|order)|letter of (?:award|intent)|"
              r"\bLoA\b|bagging|receipt of order"),
    ("rating", r"credit rating|\bCRISIL\b|\bICRA\b|\bCARE Ratings\b|India Ratings"),
    ("management", r"change in director|resignation|cessation|managing director|\bCEO\b|\bCFO\b"),
    ("regulatory", r"action\(s\) taken or orders passed|\bSEBI\b.{0,40}(?:order|notice|penalt)|"
                   r"show cause|penalt|\border(?:s)? passed\b|\bNCLT\b|\bCCI\b|regulator|GST demand|tax demand"),
    ("capital", r"preferential|\bQIP\b|rights issue|fund rais"),
    ("risk", r"\bdefault\b|insolvency|\bIBC\b|\bfraud\b|forensic|\braid\b|search and seizure|"
             r"winding up|delay in (?:payment|servicing)|suspension"),
]
TAG_RE = [(t, re.compile(p, re.I)) for t, p in TAGS]
# NSE's announcement category for results; the only results source for insurers before 2025
RESULTS_DESC = re.compile(r"\s*financial results?\b", re.I)
ROUTINE = re.compile(r"loss of share certificate|duplicate share|copy of newspaper|newspaper publication|"
                     r"trading window|certificate under sebi|compliance certificate|reg\.? ?74", re.I)


class CatalystError(RuntimeError):
    pass


class NSE:
    """A cookie session for nseindia.com JSON APIs, at most one request a second."""

    def __init__(self):
        self.op = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
        self.hdr = {"User-Agent": UA, "Accept": "text/html,*/*", "Accept-Language": "en-US,en;q=0.9"}
        self.last = 0.0
        self.warm()

    def _pace(self):
        wait = PAUSE - (time.time() - self.last)
        if wait > 0:
            time.sleep(wait)
        self.last = time.time()

    def warm(self):
        self._pace()
        try:
            self.op.open(urllib.request.Request(WARM, headers=self.hdr), timeout=20).read()
        except (urllib.error.URLError, OSError):
            pass

    def get(self, url: str):
        for attempt in range(3):
            self._pace()
            try:
                req = urllib.request.Request(url, headers=dict(self.hdr, Accept="application/json",
                                                               Referer="https://www.nseindia.com/"))
                deadline, buf = time.time() + 60, bytearray()
                with self.op.open(req, timeout=30) as r:
                    while chunk := r.read(65536):
                        buf += chunk
                        if time.time() > deadline:
                            raise OSError("download still trickling after 60 s")
                return json.loads(bytes(buf) or b"null")
            except urllib.error.HTTPError as e:
                if e.code in (401, 403, 429) and attempt < 2:
                    time.sleep(3 * (attempt + 1))
                    self.warm()
                    continue
                raise CatalystError("HTTP %s for %s" % (e.code, url)) from e
            except (urllib.error.URLError, OSError, ValueError) as e:
                if attempt < 2:
                    time.sleep(2)
                    continue
                raise CatalystError("%s for %s" % (e, url)) from e
        raise CatalystError("gave up on " + url)


def _ts(text: str | None) -> _dt.datetime | None:
    if not text:
        return None
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
        try:
            return _dt.datetime.strptime(text.strip()[:20], fmt)
        except ValueError:
            continue
    return None


def tags_for(subject: str, text: str = "") -> list[str]:
    s = "%s %s" % (subject or "", (text or "")[:400])
    if ROUTINE.search(s):
        return []
    return [t for t, rx in TAG_RE if rx.search(s)]


def fetch(sym: str, nse: NSE, today: _dt.date | None = None) -> dict:
    today = today or store.ist_today()
    q = urllib.parse.quote(sym, safe="")
    results = set()
    errors = []
    try:
        for r in nse.get(LEGACY % q) or []:
            t = _ts(r.get("broadCastDate"))
            if t and t.year >= FIRST_YEAR - 1:
                results.add(t)
    except CatalystError as e:
        errors.append(str(e))
    try:
        doc = nse.get(INTEGRATED % q) or {}
        for r in (doc.get("data") if isinstance(doc, dict) else doc) or []:
            t = _ts(r.get("broadcast_Date"))
            if t:
                results.add(t)
    except CatalystError as e:
        errors.append(str(e))
    events = []
    for y in range(FIRST_YEAR, today.year + 1):
        frm, to = _dt.date(y, 1, 1), min(_dt.date(y, 12, 31), today)
        try:
            rows = nse.get(ANN % (q, frm.strftime("%d-%m-%Y"), to.strftime("%d-%m-%Y"))) or []
        except CatalystError as e:
            errors.append(str(e))
            continue
        for r in rows:
            t = _ts(r.get("an_dt") or r.get("sort_date"))
            if t and RESULTS_DESC.match(r.get("desc") or ""):
                results.add(t)
            tg = tags_for(r.get("desc") or "", r.get("attchmntText") or "")
            if t and tg:
                events.append({"t": t.isoformat(timespec="minutes"), "tags": tg,
                               "desc": (r.get("desc") or "")[:80], "text": (r.get("attchmntText") or "")[:160]})
    # one results filing per day (standalone and consolidated come minutes apart)
    by_day: dict[_dt.date, _dt.datetime] = {}
    for t in sorted(results):
        by_day.setdefault(t.date(), t)
    return {"symbol": sym, "fetched": store.ist_now().isoformat(timespec="seconds"), "version": VERSION,
            "results": [t.isoformat(timespec="minutes") for t in sorted(by_day.values())],
            "events": sorted(events, key=lambda e: e["t"]), "errors": errors}


def path(sym: str) -> Path:
    return OUT / ("%s.json" % sym)


def load(sym: str) -> dict | None:
    p = path(sym)
    if not p.exists():
        return None
    return json.loads(p.read_text(encoding="utf-8"))


def sync(symbols: list[str] | None = None, force: bool = False, log=print) -> list[dict]:
    OUT.mkdir(parents=True, exist_ok=True)
    syms = symbols or [s["symbol"] for s in universe.stocks()]
    nse = NSE()
    out = []
    for i, s in enumerate(syms, 1):
        old = load(s)
        if old and not force and not old.get("errors") and old.get("version") == VERSION:
            age = store.ist_now() - _dt.datetime.fromisoformat(old["fetched"])
            if age.days < MAX_AGE_DAYS:
                out.append(old)
                continue
        # NSE's CDN sometimes holds a connection open without answering; abandon it (a daemon thread, so it
        # cannot keep the process alive) and start a new session
        box: list = []
        th = threading.Thread(target=lambda: box.append(fetch(s, nse)), daemon=True)
        th.start()
        th.join(STOCK_TIMEOUT)
        if box:
            doc = box[0]
        else:
            doc = {"symbol": s, "fetched": store.ist_now().isoformat(timespec="seconds"), "version": VERSION,
                   "results": (old or {}).get("results", []), "events": (old or {}).get("events", []),
                   "errors": ["no answer from NSE within %d s" % STOCK_TIMEOUT]}
            time.sleep(30)
            nse = NSE()
        path(s).write_text(json.dumps(doc, indent=1), encoding="utf-8")
        out.append(doc)
        log("%3d/%d %-12s results %3d events %4d%s" % (i, len(syms), s, len(doc["results"]), len(doc["events"]),
                                                       ("  ERR " + doc["errors"][0][:90]) if doc["errors"] else ""))
    return out


def reaction_session(t: _dt.datetime, sessions: list[_dt.date]) -> _dt.date | None:
    """The first session an event at time t can move (sessions sorted)."""
    d = t.date()
    if t.time() >= _dt.time(15, 30):
        d += _dt.timedelta(days=1)
    i = bisect.bisect_left(sessions, d)
    return sessions[i] if i < len(sessions) else None


def event_sessions(doc: dict | None, sessions: list[_dt.date]) -> dict[_dt.date, set[str]]:
    """session -> tags of the events that can move it ('results' from the results APIs and filings)."""
    out: dict[_dt.date, set[str]] = {}
    if not doc:
        return out
    for t in doc.get("results", []):
        d = reaction_session(_dt.datetime.fromisoformat(t), sessions)
        if d:
            out.setdefault(d, set()).add("results")
    for e in doc.get("events", []):
        d = reaction_session(_dt.datetime.fromisoformat(e["t"]), sessions)
        if d:
            out.setdefault(d, set()).update(e["tags"])
    return out


def main(argv: list[str]) -> int:
    if not argv or argv[0] != "sync":
        print(__doc__)
        return 2
    res = sync([a for a in argv[1:] if not a.startswith("--")] or None, force="--force" in argv)
    bad = [r["symbol"] for r in res if r.get("errors")]
    print("done: %d symbols, %d with errors %s" % (len(res), len(bad), bad[:10]))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main([a for a in sys.argv[1:]]))
