"""Run india-* skill CLIs for the public website (no Cursor/Claude required)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
SKILL_ROOT = ROOT / "india-day-trader-skill"
WORKSPACE = Path(os.environ.get("PUBLIC_WEB_WORKSPACE", Path(__file__).resolve().parent / "workspace"))
TRADER_IN = WORKSPACE / "trader-in"

SKILLS = {
    "scanner": SKILL_ROOT / "india-scanner" / "scan.py",
    "news": SKILL_ROOT / "india-news" / "news.py",
    "entry": SKILL_ROOT / "india-entry" / "entry.py",
    "exit": SKILL_ROOT / "india-exit" / "exit.py",
    "timemachine": SKILL_ROOT / "india-timemachine" / "timemachine.py",
    "budget": SKILL_ROOT / "india-budget" / "size.py",
    "risk": SKILL_ROOT / "india-risk" / "check.py",
    "alerts": SKILL_ROOT / "india-alerts" / "alerts.py",
    "analyst": SKILL_ROOT / "india-analyst" / "results.py",
    "insiders": SKILL_ROOT / "india-insiders" / "insiders.py",
    "broker": SKILL_ROOT / "india-broker" / "ticket.py",
}


def ensure_workspace() -> Path:
    TRADER_IN.mkdir(parents=True, exist_ok=True)
    (TRADER_IN / "state").mkdir(parents=True, exist_ok=True)
    return WORKSPACE


def run_skill(script: Path, args: list[str], timeout: int = 180) -> dict[str, Any]:
    ensure_workspace()
    if not script.is_file():
        return {"ok": False, "error": f"Skill script missing: {script}"}
    cmd = [sys.executable, str(script), *args]
    try:
        proc = subprocess.run(
            cmd,
            cwd=str(WORKSPACE),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env={**os.environ, "PYTHONUTF8": "1"},
        )
    except subprocess.TimeoutExpired:
        return {"ok": False, "error": f"Timed out after {timeout}s", "cmd": cmd}
    out = (proc.stdout or "").strip()
    err = (proc.stderr or "").strip()
    data: Any = None
    if out:
        try:
            data = json.loads(out)
        except json.JSONDecodeError:
            data = None
    return {
        "ok": proc.returncode == 0 or data is not None,
        "returncode": proc.returncode,
        "stdout": out,
        "stderr": err,
        "json": data,
        "cmd": " ".join(cmd),
    }


def catalog() -> list[dict[str, str]]:
    return [
        {"id": "scanner", "name": "Scanner", "blurb": "Find NSE / Nifty setups"},
        {"id": "news", "name": "News", "blurb": "Announcements + headlines"},
        {"id": "entry", "name": "Entry", "blurb": "ORB / level entry check"},
        {"id": "exit", "name": "Exit", "blurb": "Stop + target plan"},
        {"id": "timemachine", "name": "Strategy Lab", "blurb": "Build ORB plan + Time Machine backtest"},
        {"id": "budget", "name": "Budget", "blurb": "Share size from max loss"},
        {"id": "risk", "name": "Risk", "blurb": "PASS / BLOCK rules check"},
        {"id": "alerts", "name": "Alerts", "blurb": "List / check price alerts"},
        {"id": "analyst", "name": "Analyst", "blurb": "Quarterly results summary"},
        {"id": "insiders", "name": "Insiders", "blurb": "PIT + bulk / block deals"},
        {"id": "broker", "name": "Broker", "blurb": "Paper tickets only (no live orders)"},
    ]
