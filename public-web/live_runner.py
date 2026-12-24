"""Runs the paper traders inside the web server every 5 minutes in market hours.

GitHub drops most runs of the 5-minute schedule (it ran about twice a day), so calls were only rebuilt from
replays after the fact. This loop books and closes them on time. The journals live on local disk and,
when PAPER_GITHUB_TOKEN is set, are also saved to the paper-data branch so they survive a restart; the
GitHub workflow stays as a backup and both write the same trade keys.

Render's free plan sleeps after 15 idle minutes, so during market hours the loop requests the site's own
public URL. Something still has to wake the server in the morning (a visit, the GitHub workflow's ping,
or an uptime monitor on /api/health).
"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
import traceback
import urllib.request
from datetime import datetime, time as dtime, timedelta
from pathlib import Path
from typing import Any

from index_signals import IST

REPO = os.environ.get("PAPER_REPO", "chanduchimera/india-skills-live-desk")
BRANCH = os.environ.get("PAPER_BRANCH", "paper-data")
RAW = f"https://raw.githubusercontent.com/{REPO}/{BRANCH}/"
TOKEN = os.environ.get("PAPER_GITHUB_TOKEN", "")
SELF_URL = (os.environ.get("RENDER_EXTERNAL_URL") or os.environ.get("PUBLIC_BASE_URL") or "").rstrip("/")
DIR = Path(os.environ.get("PUBLIC_WEB_WORKSPACE") or Path(__file__).resolve().parent / "workspace") / "live"
WINDOW = (dtime(9, 10), dtime(15, 45))
FILES = {"journal.json": "paper", "intraday.json": "intraday"}

state: dict[str, Any] = {"enabled": False, "running": False, "last_run": None, "last_log": None,
                         "last_error": None, "saved_to_github": None, "runs": 0}
_started = False


def enabled() -> bool:
    flag = os.environ.get("LIVE_RUNNER", "")
    return flag == "1" or (flag != "0" and bool(os.environ.get("RENDER")))


def path(name: str) -> Path:
    return DIR / name


def _get(url: str, headers: dict[str, str] | None = None) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "india-live-runner", **(headers or {})})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.load(r)


def _remote(name: str) -> dict[str, Any] | None:
    try:
        return _get(f"{RAW}{name}?t={int(time.time())}", {"Cache-Control": "no-cache"})
    except Exception:  # noqa: BLE001
        return None


def merge_paper(local: dict[str, Any], remote: dict[str, Any]) -> dict[str, Any]:
    """Union of both journals' trades by key; a closed copy beats an open one, else the local copy wins."""
    by = {t["key"]: t for t in remote.get("trades") or []}
    for t in local.get("trades") or []:
        old = by.get(t["key"])
        if old is None or not (old.get("status") == "closed" and t.get("status") != "closed"):
            by[t["key"]] = t
    out = dict(remote, **{k: v for k, v in local.items() if k != "trades"})
    out["trades"] = sorted(by.values(), key=lambda t: (t["signal_time"], t["index"]))
    return out


def merge_intraday(local: dict[str, Any], remote: dict[str, Any]) -> dict[str, Any]:
    by = {c["id"]: c for c in remote.get("calls") or []}
    by.update({c["id"]: c for c in local.get("calls") or []})
    out = dict(remote, **{k: v for k, v in local.items() if k != "calls"})
    out["calls"] = list(by.values())
    return out


def _sync_in() -> None:
    """Start from (and fold in) whatever the GitHub workflow last saved."""
    DIR.mkdir(parents=True, exist_ok=True)
    for name, kind in FILES.items():
        p, remote = path(name), _remote(name)
        if remote is None:
            continue
        try:
            local = json.loads(p.read_text(encoding="utf-8")) if p.exists() else None
        except (OSError, ValueError):
            local = None
        doc = remote if local is None else (merge_paper if kind == "paper" else merge_intraday)(local, remote)
        p.write_text(json.dumps(doc, indent=1, default=str), encoding="utf-8")


def _save_out() -> str:
    if not TOKEN:
        return "not saved to GitHub (PAPER_GITHUB_TOKEN not set)"
    api = f"https://api.github.com/repos/{REPO}/contents/"
    hdr = {"Authorization": f"Bearer {TOKEN}", "Accept": "application/vnd.github+json"}
    done = []
    for name in FILES:
        p = path(name)
        if not p.exists():
            continue
        try:
            sha = _get(f"{api}{name}?ref={BRANCH}", hdr).get("sha")
        except Exception:  # noqa: BLE001
            sha = None
        body = {"message": f"paper journal (server) {datetime.now(IST):%Y-%m-%d %H:%M} IST", "branch": BRANCH,
                "content": base64.b64encode(p.read_bytes()).decode()}
        if sha:
            body["sha"] = sha
        req = urllib.request.Request(f"{api}{name}", data=json.dumps(body).encode(), method="PUT",
                                     headers={**hdr, "User-Agent": "india-live-runner",
                                              "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=30):
            done.append(name)
    return "saved " + ", ".join(done)


def cycle(now: datetime | None = None) -> dict[str, Any]:
    import paper
    from intraday import journal as intraday_journal

    now = now or datetime.now(IST)
    log: list[str] = []
    _sync_in()
    res = paper.run(path("journal.json"), now)
    log += res["log"] or ["paper: no change"]
    try:
        j = intraday_journal.run(path("intraday.json"), now.replace(tzinfo=None))
        r = j["runs"][-1]
        log.append(f"intraday: {r['active']} active, {len(r['new'])} new")
    except Exception as e:  # noqa: BLE001
        log.append(f"intraday failed: {e}")
    try:
        state["saved_to_github"] = _save_out()
    except Exception as e:  # noqa: BLE001
        state["saved_to_github"] = f"save failed: {e}"
    return {"at": now.strftime("%Y-%m-%d %H:%M IST"), "log": log}


def _ping() -> None:
    if SELF_URL:
        try:
            urllib.request.urlopen(f"{SELF_URL}/api/health", timeout=20).read()
        except Exception:  # noqa: BLE001
            pass


def _due(now: datetime) -> datetime:
    """40 s after the next 5-minute candle closes."""
    m = (now.minute // 5 + 1) * 5
    return now.replace(minute=0, second=40, microsecond=0) + timedelta(minutes=m)


def _loop() -> None:
    nxt = datetime.now(IST)
    while True:
        now = datetime.now(IST)
        live = now.weekday() < 5 and WINDOW[0] <= now.time() <= WINDOW[1]
        if live and now >= nxt:
            state["running"] = True
            try:
                out = cycle(now)
                state.update(last_run=out["at"], last_log=out["log"], last_error=None, runs=state["runs"] + 1)
            except Exception as e:  # noqa: BLE001
                state["last_error"] = f"{type(e).__name__}: {e}"
                traceback.print_exc()
            finally:
                state["running"] = False
            nxt = _due(datetime.now(IST))
            _ping()
        time.sleep(20)


def start() -> None:
    global _started
    state["enabled"] = enabled()
    if _started or not state["enabled"]:
        return
    _started = True
    threading.Thread(target=_loop, name="live-runner", daemon=True).start()


def local_doc(name: str) -> dict[str, Any] | None:
    p = path(name)
    if not (state["enabled"] and p.exists()):
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
