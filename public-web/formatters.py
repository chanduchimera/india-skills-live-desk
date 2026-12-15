"""Turn skill JSON into plain tables the website can show (not raw code)."""

from __future__ import annotations

from typing import Any


def scan_view(payload: dict[str, Any]) -> dict[str, Any]:
    scan = payload.get("scan") or {}
    data = scan.get("json") or {}
    hits = data.get("hits") or []
    live = payload.get("live_ltp") or {}
    rows = []
    for h in hits:
        sym = h.get("symbol")
        setups = h.get("setups") or []
        if isinstance(setups, list):
            setup_txt = ", ".join(str(s) for s in setups)
        else:
            setup_txt = str(setups)
        ltp = live.get(sym) if isinstance(live, dict) else None
        rows.append({
            "symbol": sym,
            "setup": setup_txt,
            "price": h.get("price") or h.get("close"),
            "live_ltp": ltp,
            "rsi": h.get("rsi"),
            "volume": h.get("volume"),
            "as_of": h.get("close_date") or data.get("as_of"),
        })
    return {
        "title": "Scan results",
        "summary": (
            f"{len(rows)} setup(s) · scanned {data.get('scanned', data.get('universe', '?'))}"
            f" · source {data.get('source') or 'yahoo'}"
            + (f" · as of {data.get('as_of')}" if data.get('as_of') else "")
        ),
        "columns": ["symbol", "setup", "price", "live_ltp", "rsi", "volume", "as_of"],
        "rows": rows,
        "empty": "No setups matched. Try Nifty 500 or check again in market hours.",
    }


def entry_view(result: dict[str, Any]) -> dict[str, Any]:
    data = (result.get("json") if result else None) or {}
    orng = data.get("opening_range") or {}
    trig = data.get("trigger") or {}
    last = data.get("last") or {}
    rows = [{
        "symbol": data.get("symbol"),
        "status": data.get("status"),
        "reason": data.get("reason"),
        "level": data.get("level"),
        "trigger_price": trig.get("price") or trig.get("close"),
        "trigger_time": trig.get("time") or trig.get("close_time"),
        "last": last.get("close"),
        "or_high": orng.get("high"),
        "or_low": orng.get("low"),
    }]
    return {
        "title": f"Entry — {data.get('symbol') or ''}",
        "summary": f"{data.get('status') or 'unknown'}: {data.get('reason') or ''}",
        "columns": ["symbol", "status", "level", "trigger_price", "trigger_time", "last", "or_high", "or_low"],
        "rows": rows if data else [],
        "empty": result.get("stdout") or result.get("stderr") or "No entry data",
    }


def exit_view(result: dict[str, Any]) -> dict[str, Any]:
    data = (result.get("json") if result else None) or {}
    rows = [{
        "symbol": data.get("symbol"),
        "entry": data.get("entry"),
        "stop": data.get("stop"),
        "target": data.get("target"),
        "risk_per_share": data.get("risk_per_share"),
        "reward_risk": data.get("reward_risk"),
        "flat_by": data.get("flat_by"),
        "stop_rule": data.get("stop_rule") or data.get("stop_label"),
    }] if data else []
    return {
        "title": f"Exit plan — {data.get('symbol') or ''}",
        "summary": data.get("stop_detail") or data.get("note") or "",
        "columns": ["symbol", "entry", "stop", "target", "risk_per_share", "reward_risk", "flat_by", "stop_rule"],
        "rows": rows,
        "empty": result.get("stdout") or result.get("stderr") or "No plan",
    }


def news_view(result: dict[str, Any]) -> dict[str, Any]:
    data = (result.get("json") if result else None) or {}
    items = []
    if isinstance(data, dict):
        for key in ("items", "announcements", "headlines", "news"):
            if isinstance(data.get(key), list):
                items = data[key]
                break
        if not items and "moves" in data:
            # news.py json often has moves + separate feeds; keep moves as rows
            for m in data.get("moves") or []:
                items.append({
                    "symbol": m.get("ticker") or m.get("symbol"),
                    "title": f"Price {m.get('pct')}% vs prev close",
                    "price": m.get("price"),
                    "time": m.get("time"),
                    "tag": "move",
                })
    rows = []
    for it in items[:40]:
        if not isinstance(it, dict):
            continue
        rows.append({
            "symbol": it.get("symbol") or it.get("ticker") or "",
            "title": (it.get("title") or it.get("subject") or it.get("headline") or it.get("desc") or "")[:120],
            "tag": ",".join(it.get("tags") or []) if isinstance(it.get("tags"), list) else (it.get("tag") or ""),
            "time": it.get("time") or it.get("datetime") or it.get("an_dt") or "",
        })
    text = (result.get("stdout") or "")[:2000]
    return {
        "title": "News",
        "summary": f"{len(rows)} item(s)" if rows else "See text below if table empty",
        "columns": ["symbol", "title", "tag", "time"],
        "rows": rows,
        "empty": text or "No news items",
    }


def ltp_view(prices: dict[str, Any]) -> dict[str, Any]:
    rows = [{"symbol": k, "ltp": v} for k, v in (prices or {}).items() if not str(k).startswith("_")]
    return {
        "title": "Live LTP (Kite)",
        "summary": f"{len(rows)} symbol(s)",
        "columns": ["symbol", "ltp"],
        "rows": rows,
        "empty": "Connect Kite and try again",
    }


def timemachine_view(result: dict[str, Any], *, title: str = "Time Machine") -> dict[str, Any]:
    data = (result.get("json") if result else None) or {}
    if not isinstance(data, dict) or not data:
        return {
            "title": title,
            "summary": "Time Machine failed — build a plan first (Strategy Lab).",
            "columns": [],
            "rows": [],
            "empty": result.get("stderr") or result.get("stdout") or "No result",
            "text": (result.get("stdout") or result.get("stderr") or "")[:4000],
        }
    plan = data.get("plan") or {}
    mc = data.get("mc") or {}
    hist = data.get("history") or {}
    verdict = data.get("verdict") or data.get("verdict_line") or ""
    if isinstance(verdict, dict):
        verdict = verdict.get("line") or verdict.get("text") or str(verdict)

    def pct(x: Any) -> str:
        try:
            return f"{float(x) * 100:.1f}%"
        except (TypeError, ValueError):
            return "—"

    rows = [{
        "symbol": plan.get("symbol"),
        "entry": plan.get("entry"),
        "stop": plan.get("stop"),
        "target": plan.get("target"),
        "target_first": pct(mc.get("p_target")),
        "stop_first": pct(mc.get("p_stop")),
        "neither": pct(mc.get("p_neither")),
        "avg_R_gross": mc.get("avg_R"),
        "avg_R_net": mc.get("avg_R_net"),
        "history": (
            f"{hist.get('triggered') or hist.get('fires') or 0} fires "
            f"({hist.get('target', '—')}T/{hist.get('stop', '—')}S) · "
            f"avg R {hist.get('avg_R') if hist.get('avg_R') is not None else '—'}"
        ),
        "verdict": verdict,
    }]
    summary = " · ".join(
        p for p in [
            f"{plan.get('symbol') or ''} ORB {plan.get('target_r') or ''}R".strip(),
            f"target {pct(mc.get('p_target'))} / stop {pct(mc.get('p_stop'))}",
            str(verdict)[:120] if verdict else "",
        ] if p
    )
    text_bits = []
    if data.get("session", {}).get("label"):
        text_bits.append(data["session"]["label"])
    note = data.get("note") or data.get("notes")
    if note:
        text_bits.append(str(note))
    return {
        "title": title,
        "summary": summary,
        "columns": [
            "symbol", "entry", "stop", "target",
            "target_first", "stop_first", "neither",
            "avg_R_gross", "avg_R_net", "history", "verdict",
        ],
        "rows": rows,
        "empty": "No odds",
        "text": "\n".join(text_bits),
    }


def strategy_lab_view(payload: dict[str, Any]) -> dict[str, Any]:
    entry = ((payload.get("entry") or {}).get("json") if isinstance(payload.get("entry"), dict) else None) or {}
    plan = ((payload.get("plan") or {}).get("json") if isinstance(payload.get("plan"), dict) else None) or {}
    tm = payload.get("timemachine") or {}
    base = timemachine_view(tm, title="Strategy Lab — ORB build & backtest")
    mode = payload.get("mode") or ""
    orng = entry.get("opening_range") or {}
    extra = (
        f"Mode: {mode}. "
        f"Today OR {orng.get('high')} / {orng.get('low')}. "
        f"Entry status: {entry.get('status') or '—'}. "
        f"Plan stop {plan.get('stop')} → target {plan.get('target')}."
    )
    base["summary"] = (base.get("summary") or "") + (" · " if base.get("summary") else "") + extra
    if not base.get("text"):
        base["text"] = extra
    else:
        base["text"] = extra + "\n" + str(base["text"])
    err = payload.get("error")
    if err:
        base["summary"] = f"Failed: {err}"
        base["empty"] = err
    return base


def generic_view(title: str, result: dict[str, Any]) -> dict[str, Any]:
    data = result.get("json") if result else None
    if isinstance(data, dict) and data:
        # flatten top-level scalars into one row
        row = {k: v for k, v in data.items() if not isinstance(v, (dict, list))}
        rows = [row] if row else []
        cols = list(row.keys()) if row else []
        return {
            "title": title,
            "summary": "",
            "columns": cols,
            "rows": rows,
            "empty": result.get("stdout") or "Done",
            "text": result.get("stdout") or "",
        }
    return {
        "title": title,
        "summary": "",
        "columns": [],
        "rows": [],
        "empty": "No structured data",
        "text": (result.get("stdout") or result.get("stderr") or "")[:4000],
    }


def text_view(title: str, text: str) -> dict[str, Any]:
    return {
        "title": title,
        "summary": "",
        "columns": [],
        "rows": [],
        "empty": text or "No output",
        "text": text or "",
    }
