"""Unified skill orchestrator for Phone Desk (text/voice prompts)."""

from __future__ import annotations

import json
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
TRADER = ROOT / "trader-in"
SKILLS = Path(r"c:\Users\KambalaChandrasekhar\.cursor\skills")
SCAN_PY = SKILLS / "india-scanner" / "scan.py"
ENTRY_PY = SKILLS / "india-entry" / "entry.py"
EXIT_PY = SKILLS / "india-exit" / "exit.py"
NEWS_PY = SKILLS / "india-news" / "news.py"
RESEARCH = ROOT.parent / "research-engine"
VENV_PY = RESEARCH / ".venv" / "Scripts" / "python.exe"
PLAN_SCRIPT = ROOT / "scripts" / "plan_watchlist_exits.py"

SKILL_CATALOG = [
    {"id": "scanner", "name": "india-scanner", "does": "Find stocks matching daily / ORB rules"},
    {"id": "news", "name": "india-news", "does": "Announcements + headlines that can move price"},
    {"id": "entry", "name": "india-entry", "does": "Bar-close entry trigger (ORB / level)"},
    {"id": "exit", "name": "india-exit", "does": "Stop, target, flat-by time"},
    {"id": "risk", "name": "india-risk", "does": "Risk check before size/order"},
    {"id": "alerts", "name": "india-alerts", "does": "Price alerts near stop/target"},
    {"id": "budget", "name": "india-budget", "does": "Position sizing / budget"},
    {"id": "broker", "name": "india-broker", "does": "Orders via Kite (needs your yes)"},
    {"id": "research", "name": "research-engine", "does": "Strategy build / backtest / briefing"},
]


@dataclass
class OrchestratorResult:
    intent: str
    summary: str
    cards: list[dict[str, Any]] = field(default_factory=list)
    logs: list[str] = field(default_factory=list)
    share_text: str = ""


def _py() -> str:
    return str(VENV_PY) if VENV_PY.exists() else sys.executable


def _run(cmd: list[str], timeout: int = 180) -> tuple[int, str]:
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, timeout=timeout)
    out = ((p.stdout or "") + ("\n" + p.stderr if p.stderr else "")).strip()
    return p.returncode, out


def detect_intent(prompt: str) -> str:
    p = (prompt or "").strip().lower()
    if not p:
        return "full"
    if any(w in p for w in ("share", "send", "other people", "friend", "whatsapp")):
        return "share"
    if any(w in p for w in ("orb", "opening range", "after 9:35", "breakout now")):
        return "orb"
    if any(w in p for w in ("news", "announcement", "impact", "why falling", "headline")):
        return "news"
    if any(w in p for w in ("strategy", "pine", "backtest", "rebuild", "research")):
        return "strategy"
    if any(w in p for w in ("entry status", "triggered", "live entry", "did it break")):
        return "entry_status"
    if any(w in p for w in ("exit", "stop", "target", "plan only")) and "scan" not in p:
        return "plans"
    if any(w in p for w in ("scan", "tomorrow", "watchlist", "find stock", "best volume")):
        return "scan"
    if any(w in p for w in ("full", "brief", "morning", "everything", "all skill", "ready")):
        return "full"
    # default: full desk flow so “all skills” work from one prompt
    return "full"


def _trend_label(rsi: float | None, setups: list[str]) -> str:
    parts = []
    if rsi is not None:
        if rsi >= 60:
            parts.append("momentum up (RSI≥60)")
        elif rsi <= 40:
            parts.append("weak/oversold zone (RSI≤40)")
        else:
            parts.append("neutral RSI")
    if "breakout_20d" in setups:
        parts.append("20-day closing high breakout")
    if "bull_flag" in setups:
        parts.append("bull flag consolidation")
    if "reclaim_ma20" in setups:
        parts.append("reclaimed MA20")
    return ", ".join(parts) or "setup match only"


def _load_watch() -> dict:
    path = TRADER / "watchlist.json"
    if not path.exists():
        return {}
    return json.loads(path.read_text(encoding="utf-8"))


def _load_plans() -> dict[str, dict]:
    path = TRADER / "watchlist_plans.json"
    if not path.exists():
        return {}
    data = json.loads(path.read_text(encoding="utf-8"))
    return {p["symbol"]: p for p in data.get("plans") or []}


def _build_cards(news_by_sym: dict[str, list] | None = None) -> list[dict[str, Any]]:
    watch = _load_watch()
    plans = _load_plans()
    news_by_sym = news_by_sym or {}
    cards = []
    for h in watch.get("hits") or []:
        sym = h["symbol"]
        setups = h.get("setups") or []
        plan = plans.get(sym) or {}
        items = news_by_sym.get(sym) or []
        impact = "none new" if not items else "; ".join(
            (i.get("title") or i.get("subject") or str(i))[:90] for i in items[:2]
        )
        # Live exit guidance (plan-ahead / rule-based)
        stop = plan.get("stop")
        target = plan.get("target")
        live_exit = (
            f"EXIT if price closes below SL ₹{stop} OR hit TGT ₹{target}; "
            f"flat by {plan.get('flat_by', h.get('flat_by_default', '15:00'))}; "
            f"also EXIT / stay out if high-impact news hits (results/SEBI/rating)."
        )
        cards.append(
            {
                "symbol": sym,
                "reason": f"Matched rule(s): {', '.join(setups)} on daily scan (not a buy call)",
                "trend": _trend_label(h.get("rsi"), setups),
                "last_close": h.get("price"),
                "volume": h.get("volume"),
                "entry": plan.get("entry_style")
                or "Wait Mon: 5m close above opening-range high after 09:35",
                "entry_level": plan.get("entry_trigger_level") or plan.get("plan_ref_entry"),
                "stop": stop,
                "target": target,
                "risk_per_share": plan.get("risk_per_share"),
                "flat_by": plan.get("flat_by") or h.get("flat_by_default"),
                "news_impact": impact,
                "live_exit": live_exit,
                "cas": h.get("cas"),
            }
        )
    return cards


def _parse_news_json(raw: str) -> dict[str, list]:
    """Best-effort map symbol -> news items from news.py --json output."""
    by: dict[str, list] = {}
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        # try find a JSON blob
        m = re.search(r"(\{.*\}|\[.*\])", raw, re.S)
        if not m:
            return by
        try:
            data = json.loads(m.group(1))
        except json.JSONDecodeError:
            return by
    items = []
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("items", "news", "events", "announcements", "results"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
        if not items:
            # maybe {SYM: [..]}
            for k, v in data.items():
                if isinstance(v, list):
                    by[str(k).upper()] = v
            return by
    for it in items:
        if not isinstance(it, dict):
            continue
        syms = it.get("symbols") or it.get("symbol") or []
        if isinstance(syms, str):
            syms = [syms]
        for s in syms:
            by.setdefault(str(s).upper(), []).append(it)
    return by


def action_scan(logs: list[str]) -> None:
    code, out = _run([_py(), str(SCAN_PY), "universe", "--index", "nifty50"], timeout=120)
    logs.append(f"[universe {code}]\n{out[-1200:]}")
    code, out = _run([_py(), str(SCAN_PY), "daily", "--show", "20"], timeout=180)
    logs.append(f"[daily {code}]\n{out[-2000:]}")


def action_orb(logs: list[str]) -> None:
    code, out = _run([_py(), str(SCAN_PY), "orb", "--show", "20"], timeout=180)
    logs.append(f"[orb {code}]\n{out[-2500:]}")


def action_plans(logs: list[str]) -> None:
    code, out = _run([_py(), str(PLAN_SCRIPT)], timeout=180)
    logs.append(f"[plans {code}]\n{out[-1500:]}")


def action_entry_status(logs: list[str]) -> str:
    code, out = _run([_py(), str(ENTRY_PY), "watchlist"], timeout=120)
    logs.append(f"[entry {code}]\n{out[-2500:]}")
    return out


def action_news(logs: list[str]) -> dict[str, list]:
    watch = _load_watch()
    syms = [h["symbol"] for h in watch.get("hits") or []]
    if not syms:
        logs.append("[news] no watchlist symbols")
        return {}
    cmd = [_py(), str(NEWS_PY), "--symbols", *syms, "--hours", "24", "--json"]
    code, out = _run(cmd, timeout=180)
    logs.append(f"[news {code}]\n{out[-2000:]}")
    return _parse_news_json(out)


def action_strategy(logs: list[str]) -> str:
    notify = RESEARCH / ".venv" / "Scripts" / "python.exe"
    if notify.exists():
        code, out = _run([str(notify), "-m", "research_engine.alerts.daily_notify"], timeout=180)
        logs.append(f"[research brief {code}]\n{out[-1500:]}")
        brief = RESEARCH / "data" / "processed" / "daily_briefing.md"
        if brief.exists():
            return brief.read_text(encoding="utf-8")[:3500]
    logs.append("[research] briefing module not available")
    return "Strategy/research: use Cursor prompt 'rebuild strategy for SYMBOL' or open research dashboard."


def cards_to_share_text(cards: list[dict[str, Any]], summary: str) -> str:
    lines = [summary, "", "Setups matched a rule — not buy calls.", ""]
    for c in cards:
        lines += [
            f"*{c['symbol']}*",
            f"Reason: {c['reason']}",
            f"Trend: {c['trend']}",
            f"Entry: {c['entry']}",
            f"Ref/Level: {c.get('entry_level')}",
            f"Stop: {c.get('stop')} | Target: {c.get('target')}",
            f"Live exit: {c['live_exit']}",
            f"News: {c['news_impact']}",
            "",
        ]
    lines.append("Education/tooling only.")
    return "\n".join(lines)


def run_prompt(prompt: str) -> OrchestratorResult:
    intent = detect_intent(prompt)
    logs: list[str] = []
    cards: list[dict[str, Any]] = []
    summary = ""

    if intent == "share":
        summary = (
            "Share modes: (1) Phone Desk LAN link while PC runs — anyone on same Wi‑Fi. "
            "(2) Copy WhatsApp text from Full brief. (3) Cursor chat — others chat their own agent. "
            "All India skills stay available by default from one prompt."
        )
        return OrchestratorResult(intent, summary, logs=logs)

    if intent == "orb":
        action_orb(logs)
        summary = "ORB scan finished. Refresh cards if watchlist updated."
        cards = _build_cards()
    elif intent == "scan":
        action_scan(logs)
        action_plans(logs)
        news = action_news(logs)
        cards = _build_cards(news)
        summary = f"Daily scan + plans + news. {len(cards)} stock cards."
    elif intent == "plans":
        action_plans(logs)
        cards = _build_cards()
        summary = "Entry / stop / target plans refreshed."
    elif intent == "news":
        news = action_news(logs)
        cards = _build_cards(news)
        summary = "News impact layered on current watchlist."
    elif intent == "entry_status":
        out = action_entry_status(logs)
        cards = _build_cards()
        summary = "Entry timer status (see log). Live EXIT rules on each card."
        logs.append(out[-500:])
    elif intent == "strategy":
        text = action_strategy(logs)
        summary = "Strategy / research briefing"
        logs.append(text)
        cards = _build_cards()
    else:  # full
        action_scan(logs)
        action_plans(logs)
        news = action_news(logs)
        action_entry_status(logs)
        cards = _build_cards(news)
        summary = (
            f"Full desk: scan + entry/exit plans + news + live-exit rules. "
            f"{len(cards)} stocks. All core skills wired by default."
        )

    share = cards_to_share_text(cards, summary) if cards else summary
    return OrchestratorResult(intent=intent, summary=summary, cards=cards, logs=logs, share_text=share)
