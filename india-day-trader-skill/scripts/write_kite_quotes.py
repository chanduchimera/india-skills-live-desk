"""
Write trader-in/live_quotes.json from a Kite LTP JSON blob.

Usage (agent saves Kite MCP ltp response then):
  python scripts/write_kite_quotes.py path/to/kite_ltp.json
"""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "trader-in" / "live_quotes.json"


def normalize(data: dict) -> dict:
    # Kite MCP shape: {"data": {"NSE:SBIN": {"last_price": ...}}}
    raw = data.get("data") or data.get("quotes") or data
    quotes = {}
    if isinstance(raw, dict):
        for k, v in raw.items():
            if not isinstance(v, dict):
                continue
            px = v.get("last_price") or v.get("ltp")
            if px is None:
                continue
            quotes[k] = {"last_price": float(px), **{kk: vv for kk, vv in v.items() if kk != "last_price"}}
            if ":" in k:
                sym = k.split(":", 1)[1]
                quotes[sym] = {"last_price": float(px)}
    return {
        "source": "kite_ltp",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "quotes": quotes,
    }


def main() -> None:
    if len(sys.argv) < 2:
        print("Usage: write_kite_quotes.py <kite_ltp.json>")
        sys.exit(1)
    src = Path(sys.argv[1])
    data = json.loads(src.read_text(encoding="utf-8"))
    payload = normalize(data)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print("Wrote", OUT, "symbols", len(payload["quotes"]))


if __name__ == "__main__":
    main()
