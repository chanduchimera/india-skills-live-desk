"""Live tracker for calls the user saved: where each one stands now (stage, R, premium, P&L)."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import expiry_signals
import index_signals
import options
from index_signals import IST, INDICES, fetch_bars, r2

CLOSED = {"stop", "breakeven", "trail +1R", "target", "time exit"}


def _engine(kind: str) -> Any:
    return expiry_signals if kind == "expiry" else index_signals


def _premium(c: dict[str, Any], px: float, now: datetime, ltp_fetch: Any,
             stage: str | None = None) -> tuple[float | None, str]:
    """Live quote while open, else the real candle price (at the exit for a closed trade), else the estimate."""
    import option_prices

    op = c.get("option") or {}
    key = op.get("instrument_key")
    real = bool(key) and not str(key).startswith("replay:")
    if real and stage:
        p = option_prices.exit_premium(key, stage, now)
        if p is not None:
            return r2(p), "real candle"
    if ltp_fetch and real:
        try:
            exch = INDICES[c["index"]]["exchange"]
            hit = [k for k in options._contracts(exch) if k["key"] == key]
            if hit:
                live = ltp_fetch(hit) or {}
                if key in live:
                    return r2(live[key]), "live"
        except Exception:  # noqa: BLE001
            pass
    if real and not stage:
        p = option_prices.at(key, now)
        if p is not None:
            return r2(p), "real candle"
    try:
        exp = datetime.fromisoformat(op["expiry_dt"])
        if exp.tzinfo is None:
            exp = exp.replace(tzinfo=IST)
        T = options._years(options._close(exp), now)
        iv = float(op.get("iv_pct") or 14) / 100
        return options._tick(options.bs(px, float(op["strike"]), T, iv, op["type"])[0]), "estimate"
    except Exception:  # noqa: BLE001
        return None, "n/a"


def track(calls: list[dict[str, Any]], ltp_fetch: Any = None) -> dict[str, Any]:
    now = datetime.now(IST)
    out = []
    for c in calls[:40]:
        row: dict[str, Any] = {"id": c.get("id")}
        try:
            name = c["index"]
            eng = _engine(c.get("engine", "index"))
            t0 = datetime.strptime(c["time"], "%Y-%m-%d %H:%M").replace(tzinfo=IST)
            rng = "5d" if (now - t0).days < 4 else "60d"
            bars = [b for b in fetch_bars(INDICES[name]["yahoo"], rng) if b.t.date() == t0.date()]
            after = [b for b in bars if b.t >= t0 and b.end <= now]
            if not after:
                row.update({"status": "waiting", "stage": "not started", "R": 0.0})
                out.append(row)
                continue
            res = eng._outcome(c, after)
            last = after[-1].c
            long = c["direction"] == "long"
            r_now = ((last - c["entry"]) if long else (c["entry"] - last)) / c["risk_points"]
            best = max(((b.h - c["entry"]) if long else (c["entry"] - b.l)) / c["risk_points"] for b in after)
            session_over = now.date() > t0.date() or now.time() >= eng.EXIT_BY
            if res["result"] == "time exit" and not session_over:
                be_r = c.get("breakeven_r", eng.BREAKEVEN_AT_R)
                stage = ("trail +1R" if eng.TRAIL_AT_R and best >= eng.TRAIL_AT_R else
                         "breakeven" if be_r and best >= be_r else "initial stop")
                row.update({"status": "open", "stage": stage, "R": r2(r_now)})
            else:
                row.update({"status": "closed", "stage": res["result"], "R": res["R"],
                            "exit_time": res.get("exit_time"), "exit": res.get("exit")})
            row["index_now"] = r2(last)
            row["best_R"] = r2(best)
            px = last if row["status"] == "open" else (res.get("exit") or last)
            # a live quote is only the right price while the trade is open; a closed trade is priced at its exit
            prem, src = _premium(c, float(px), now if row["status"] == "open" else
                                 t0.replace(hour=int((res.get("exit_time") or "15:15")[:2]),
                                            minute=int((res.get("exit_time") or "15:15")[3:])),
                                 ltp_fetch if row["status"] == "open" else None,
                                 None if row["status"] == "open" else row["stage"])
            op = c.get("option") or {}
            key = op.get("instrument_key")
            if key and not str(key).startswith("replay:"):
                import option_prices

                seen = option_prices.path(key, t0, now if row["status"] == "open" else
                                          t0.replace(hour=int(row["exit_time"][:2]), minute=int(row["exit_time"][3:]))
                                          + timedelta(minutes=5))
                if seen:
                    row["premium_low"], row["premium_high"] = seen["low"], seen["high"]
            row["premium_now"] = prem
            row["premium_source"] = src
            if prem is not None and op.get("premium_entry"):
                row["pnl_per_lot"] = round((prem - float(op["premium_entry"])) * int(op.get("lot_size") or 1))
        except Exception as e:  # noqa: BLE001
            row.update({"status": "error", "error": str(e)[:160]})
        out.append(row)
    return {"ok": True, "as_of": now.strftime("%Y-%m-%d %H:%M IST"), "calls": out}
