"""Paper testing for WhatsApp-style option calls.

Messages are pasted in. Nothing is read from WhatsApp, and no Kite order is placed.
Each parsed call can be booked as a paper buy of the named CE or PE at the stated CMP.
Reply lines such as exit, trail SL, target hit, or wait update that paper call.
"""

from __future__ import annotations

import re
from datetime import datetime, timedelta, timezone
from typing import Any

IST = timezone(timedelta(hours=5, minutes=30))

INDEX_ALIASES = (
    ("bank nifty", "BANKNIFTY"),
    ("banknifty", "BANKNIFTY"),
    ("nifty bank", "BANKNIFTY"),
    ("midcap nifty", "MIDCPNIFTY"),
    ("finnifty", "FINNIFTY"),
    ("sensex", "SENSEX"),
    ("nifty", "NIFTY"),
)

_BOOK: dict[str, Any] = {"calls": [], "log": [], "seq": 0}

_NUM = r"(\d+(?:\.\d+)?)"
_SIDE = re.compile(r"(?<![A-Za-z])(ce|pe|call|put)(?![A-Za-z])", re.I)
_CMP = re.compile(rf"(?:cmp|ltp|@\s*cmp|@|entry)\s*[-:=]?\s*{_NUM}(?:\s*/\s*{_NUM})?", re.I)
_SL = re.compile(rf"(?:sl|s/l|stop(?:\s*loss)?)\s*[-:=]?\s*{_NUM}", re.I)
_TGT = re.compile(rf"(?:tgts?|targets?)\s*[-:=]?\s*([0-9][0-9./+\s]*)", re.I)
_TRAIL = re.compile(
    rf"(?:trail(?:ing)?(?:\s+sl)?|sl\s*(?:trail(?:ed)?|to|now)|new\s+sl|modify\s+sl)\s*(?:to|at)?\s*[-:=]?\s*{_NUM}",
    re.I,
)
_EXIT = re.compile(
    r"\b(exit|exited|square\s*off|close|closed|book(?:ed)?(?:\s+profit)?|sl\s*hit|stop\s*hit|get\s+out)\b",
    re.I,
)
_WAIT = re.compile(r"\b(wait|hold|keep\s+holding|do\s+not\s+exit)\b", re.I)
_TARGET_HIT = re.compile(r"\b(?:target|tgt)\s*(\d+)?\s*(?:hit|done|achieved)\b|\b(?:first|1st|second|2nd|third|3rd)\s+target\b", re.I)


def _now() -> str:
    return datetime.now(IST).strftime("%Y-%m-%d %H:%M:%S")


def _clean(text: str) -> str:
    text = (text or "").replace("–", "-").replace("—", "-").replace("＋", "+")
    text = re.sub(r"[*_`]", " ", text)
    return re.sub(r"[ \t]+", " ", text).strip()


def _side(raw: str) -> str:
    raw = raw.lower()
    return "CE" if raw in ("ce", "call") else "PE"


def _targets(blob: str) -> list[float]:
    out = []
    for part in re.findall(_NUM, blob or ""):
        val = float(part)
        if val not in out:
            out.append(val)
    return out


def _instrument(head: str) -> tuple[str | None, str]:
    low = re.sub(r"[^a-z0-9 ]+", " ", head.lower())
    low = re.sub(r"\s+", " ", low).strip()
    for alias, name in INDEX_ALIASES:
        if re.search(rf"\b{re.escape(alias)}\b", low):
            return name, "index"
    words = [w for w in re.findall(r"[a-z][a-z0-9&]*", low) if w not in {
        "add", "buy", "sell", "new", "call", "put", "fresh", "again", "cmp", "sl", "tgt", "target",
    }]
    if not words:
        return None, "unknown"
    return words[-1].upper(), "stock"


def parse_message(text: str) -> dict[str, Any]:
    """Read one WhatsApp line. A new call needs a symbol, strike, CE/PE, and CMP or SL."""
    raw = text or ""
    line = _clean(raw)
    if not line:
        return {"ok": False, "kind": "empty", "text": raw, "error": "Empty message"}

    side_m = _SIDE.search(line)
    trail_m = _TRAIL.search(line)
    exit_m = _EXIT.search(line)
    wait_m = _WAIT.search(line)
    hit_m = _TARGET_HIT.search(line)
    cmp_m = _CMP.search(line)
    sl_m = _SL.search(line)
    tgt_m = _TGT.search(line)

    symbol = strike = side = None
    kind_name = "unknown"
    if side_m:
        before = line[:side_m.start()].strip()
        strike_m = re.search(rf"{_NUM}\s*$", before)
        if strike_m:
            strike = float(strike_m.group(1))
            symbol, kind_name = _instrument(before[:strike_m.start()])
            side = _side(side_m.group(1))

    looks_new = bool(symbol and strike and side and (cmp_m or sl_m))
    if looks_new:
        cmp_low = float(cmp_m.group(1)) if cmp_m else None
        cmp_high = float(cmp_m.group(2)) if cmp_m and cmp_m.group(2) else cmp_low
        # A buy is paper-filled at the higher stated CMP, the worse price in a 45/46 range.
        entry = cmp_high
        targets = _targets(tgt_m.group(1)) if tgt_m else []
        missing = [name for name, val in (("CMP", entry), ("SL", float(sl_m.group(1)) if sl_m else None)) if val is None]
        return {
            "ok": True, "kind": "call", "text": raw, "action": "add" if re.search(r"\badd\b", line, re.I) else "buy",
            "symbol": symbol, "market": kind_name, "strike": strike, "side": side,
            "contract": f"{symbol} {int(strike) if strike == int(strike) else strike} {side}",
            "cmp": entry, "cmp_low": cmp_low, "cmp_high": cmp_high,
            "sl": float(sl_m.group(1)) if sl_m else None,
            "targets": targets,
            "missing": missing,
            "note": "Paper buy of this option at the stated CMP. No Kite order.",
        }

    action = None
    if trail_m:
        action = "trail"
    elif hit_m:
        action = "target_hit"
    elif exit_m:
        action = "exit"
    elif wait_m:
        action = "wait"
    if not action:
        return {"ok": False, "kind": "unknown", "text": raw,
                "error": "Could not read a new call or a reply such as exit, trail SL, target hit, or wait."}

    return {
        "ok": True, "kind": "update", "text": raw, "action": action,
        "symbol": symbol, "strike": strike, "side": side,
        "sl": float(trail_m.group(1)) if trail_m else None,
        "target_no": int(hit_m.group(1)) if hit_m and hit_m.group(1) else None,
        "note": "Reply to an earlier call. It changes the matching paper position only.",
    }


def parse_text(text: str) -> list[dict[str, Any]]:
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines and (text or "").strip():
        lines = [text.strip()]
    return [parse_message(ln) for ln in lines]


def _match(update: dict[str, Any], calls: list[dict[str, Any]]) -> dict[str, Any] | None:
    open_calls = [c for c in calls if c["status"] in ("open", "waiting")]
    named = [c for c in open_calls
             if (not update.get("symbol") or c["symbol"] == update["symbol"])
             and (update.get("strike") is None or c["strike"] == update["strike"])
             and (not update.get("side") or c["side"] == update["side"])]
    if update.get("symbol") or update.get("strike") is not None or update.get("side"):
        return named[0] if len(named) == 1 else None
    if len(open_calls) == 1:
        return open_calls[0]
    return None


def _public(call: dict[str, Any]) -> dict[str, Any]:
    return {k: call.get(k) for k in (
        "id", "contract", "symbol", "market", "strike", "side", "cmp", "cmp_low", "cmp_high",
        "sl", "targets", "status", "entry", "exit", "exit_reason", "opened", "updated", "note",
    )}


def snapshot() -> dict[str, Any]:
    calls = [_public(c) for c in _BOOK["calls"]]
    return {
        "ok": True, "paper": True, "live_orders": False,
        "calls": calls[::-1],
        "open": [c for c in calls if c["status"] in ("open", "waiting")][::-1],
        "log": list(_BOOK["log"])[::-1][:80],
        "note": "Paper testing only. Paste the WhatsApp text. This desk does not read the group and does not place a Kite order.",
    }


def reset() -> dict[str, Any]:
    _BOOK["calls"] = []
    _BOOK["log"] = []
    _BOOK["seq"] = 0
    return snapshot()


def _log(text: str, result: str) -> None:
    _BOOK["log"].append({"at": _now(), "text": text, "result": result})


def apply_parsed(parsed: dict[str, Any], paper: bool) -> dict[str, Any]:
    if not parsed.get("ok"):
        _log(parsed.get("text") or "", parsed.get("error") or "Not read")
        return parsed
    if parsed["kind"] == "call":
        if not paper:
            return {**parsed, "booked": False}
        _BOOK["seq"] += 1
        call = {
            "id": _BOOK["seq"],
            "contract": parsed["contract"], "symbol": parsed["symbol"], "market": parsed["market"],
            "strike": parsed["strike"], "side": parsed["side"],
            "cmp": parsed["cmp"], "cmp_low": parsed["cmp_low"], "cmp_high": parsed["cmp_high"],
            "sl": parsed["sl"], "targets": list(parsed["targets"]),
            "status": "open", "entry": parsed["cmp"], "exit": None, "exit_reason": None,
            "opened": _now(), "updated": _now(),
            "note": "Paper filled at CMP. Lot size is not resolved here, so P&L is in premium points.",
        }
        if call["entry"] is None:
            call["status"] = "waiting"
            call["note"] = "No CMP in the message, so the paper call is waiting and was not filled."
        _BOOK["calls"].append(call)
        _log(parsed["text"], f"Paper {call['status']}: {call['contract']} @ {call['entry']} SL {call['sl']}")
        return {**parsed, "booked": True, "call": _public(call)}

    target = _match(parsed, _BOOK["calls"])
    if not target:
        _log(parsed["text"], "Reply not matched to one open paper call")
        return {**parsed, "ok": False, "error": "Reply needs one matching open call. Name the contract, for example Nifty 25200 CE."}
    if not paper:
        return {**parsed, "matched": target["contract"], "booked": False}
    action = parsed["action"]
    if action == "wait":
        target["status"] = "waiting"
        target["note"] = "Reply said wait. Paper position stays open."
        result = f"Waiting on {target['contract']}"
    elif action == "trail":
        if parsed.get("sl") is None:
            return {**parsed, "ok": False, "error": "Trail reply has no new SL."}
        target["sl"] = parsed["sl"]
        target["status"] = "open"
        target["note"] = f"SL trailed to {parsed['sl']}."
        result = f"Trailed {target['contract']} SL to {parsed['sl']}"
    elif action == "target_hit":
        targets = target.get("targets") or []
        n = parsed.get("target_no") or 1
        px = targets[n - 1] if 0 < n <= len(targets) else (targets[0] if targets else None)
        if px is None:
            target["note"] = "Target-hit reply, but this call has no target price."
            result = target["note"]
        elif n >= len(targets) or len(targets) == 1:
            target["status"] = "closed"
            target["exit"] = px
            target["exit_reason"] = f"target {n}"
            result = f"Closed {target['contract']} at target {px}"
        else:
            target["status"] = "open"
            target["note"] = f"Target {n} hit at {px}. Remaining targets stay open on paper."
            target["targets"] = targets[n:]
            result = target["note"]
    else:
        target["status"] = "closed"
        target["exit"] = None
        target["exit_reason"] = "exit reply"
        target["note"] = "Closed by the exit reply. No exit price was in the message."
        result = f"Closed {target['contract']} on exit reply"
    target["updated"] = _now()
    _log(parsed["text"], result)
    return {**parsed, "booked": True, "call": _public(target), "result": result}


def run(text: str, paper: bool = True) -> dict[str, Any]:
    results = [apply_parsed(item, paper) for item in parse_text(text)]
    out = snapshot()
    out["results"] = results
    return out
