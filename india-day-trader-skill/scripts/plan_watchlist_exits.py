"""Plan-ahead entry triggers + stop/target for daily watchlist (market closed OK)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import yfinance as yf

ROOT = Path(__file__).resolve().parents[1]
WATCH = ROOT / "trader-in" / "watchlist.json"
OUT = ROOT / "trader-in" / "watchlist_plans.json"
EXIT_PY = Path(r"c:\Users\KambalaChandrasekhar\.cursor\skills\india-exit\exit.py")


def twenty_day_high(symbol: str) -> float | None:
    df = yf.download(f"{symbol}.NS", period="3mo", interval="1d", progress=False, auto_adjust=False)
    if df is None or df.empty:
        return None
    if hasattr(df.columns, "nlevels") and df.columns.nlevels > 1:
        df.columns = [c[0] for c in df.columns]
    closes = df["Close"].dropna()
    if len(closes) < 21:
        return None
    # last close is "today" in scanner; 20 sessions before last
    return float(closes.iloc[-21:-1].max())


def plan_one(symbol: str, entry: float, setup: str) -> dict:
    cmd = [
        sys.executable,
        str(EXIT_PY),
        "plan",
        "--symbol",
        symbol,
        "--entry",
        str(entry),
        "--stop",
        "atr:1.5",
        "--target",
        "2R",
        "--cas",
        "yes",
        "--flat-by",
        "15:00",
        "--json",
    ]
    # atr needs bars; exit.py fetches Yahoo when not offline
    p = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True)
    raw = (p.stdout or "") + (p.stderr or "")
    # try parse last JSON object from stdout
    data = None
    for line in reversed(raw.splitlines()):
        line = line.strip()
        if line.startswith("{") and "entry" in line:
            try:
                data = json.loads(line)
                break
            except json.JSONDecodeError:
                continue
    if data is None:
        # whole stdout json
        try:
            data = json.loads(p.stdout)
        except Exception:
            data = {"error": raw[-2000:], "returncode": p.returncode}
    return data


def main() -> None:
    watch = json.loads(WATCH.read_text(encoding="utf-8"))
    plans = []
    for h in watch["hits"]:
        sym = h["symbol"]
        setups = h.get("setups") or []
        setup = setups[0] if setups else "unknown"
        last = float(h["price"])
        hi20 = twenty_day_high(sym) if setup == "breakout_20d" else None

        if setup == "breakout_20d" and hi20:
            entry_trigger = round(hi20, 2)
            entry_style = f"Level: first 5m CLOSE above 20d high ₹{entry_trigger} (after 09:30)"
            plan_entry = max(last, entry_trigger)
        else:
            entry_trigger = None
            entry_style = "ORB: first 5m CLOSE above opening-range high (09:15–09:30), after 09:35"
            plan_entry = last  # reference only until OR forms

        detail = plan_one(sym, plan_entry, setup)
        stop = detail.get("stop") if isinstance(detail, dict) else None
        target = detail.get("target") if isinstance(detail, dict) else None
        risk = detail.get("risk_per_share") if isinstance(detail, dict) else None
        rr = detail.get("reward_risk") if isinstance(detail, dict) else None
        note = None
        if isinstance(detail, dict) and detail.get("error"):
            note = str(detail.get("error"))[:300]
            # fallback pct stop if atr plan failed
            stop = round(plan_entry * 0.992, 2)
            risk = round(plan_entry - stop, 2)
            target = round(plan_entry + 2 * risk, 2)
            rr = 2.0
            note = (note or "") + " | fallback stop=0.8% / target=2R"

        row = {
            "symbol": sym,
            "setup": setup,
            "last_close": last,
            "as_of": h.get("close_date"),
            "entry_style": entry_style,
            "entry_trigger_level": entry_trigger,
            "plan_ref_entry": plan_entry,
            "stop": stop,
            "stop_rule": detail.get("stop_rule") if isinstance(detail, dict) else "atr:1.5 or fallback pct",
            "target": target,
            "target_rule": "2R",
            "risk_per_share": risk,
            "reward_risk": rr,
            "flat_by": "15:00",
            "no_entries_after": "14:45",
            "cas": True,
            "square_off": "15:12",
            "status": "PLAN AHEAD — market closed; ORB levels form Mon 09:15–09:30",
            "exit_detail": detail if isinstance(detail, dict) and "error" not in detail else None,
            "note": note,
        }
        plans.append(row)
        print(sym, setup, "entry~", plan_entry, "SL", stop, "TGT", target)

    payload = {
        "mode": "plan_ahead_watchlist",
        "session_for": "next NSE cash session after watchlist as_of",
        "watchlist_as_of": watch.get("as_of"),
        "disclaimer": "Education/tooling only. Not advice. Confirm ORB/level on live bars Mon morning.",
        "plans": plans,
    }
    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print("Wrote", OUT)


if __name__ == "__main__":
    main()
