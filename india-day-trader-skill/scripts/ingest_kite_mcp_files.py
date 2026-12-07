"""Ingest Kite MCP market JSON files into trader-in kite cache.

Usage:
  python scripts/ingest_kite_mcp_files.py --ltp file.json
  python scripts/ingest_kite_mcp_files.py --hist NIFTY file.json
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from phone_desk.kite_feed import ingest_historical_payload, ingest_ltp_payload  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--ltp", type=Path, help="MCP ltp/quote JSON file")
    ap.add_argument("--hist", nargs=2, metavar=("UNDERLYING", "FILE"), action="append", default=[])
    args = ap.parse_args()
    if args.ltp:
        data = json.loads(args.ltp.read_text(encoding="utf-8"))
        out = ingest_ltp_payload(data, source="kite_mcp_ltp")
        print("ltp quotes", len(out.get("quotes") or []))
    for underlying, path in args.hist:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        candles = data.get("data") or data.get("candles") or []
        if isinstance(candles, dict):
            candles = candles.get("candles") or []
        df = ingest_historical_payload(
            underlying, candles, interval="5minute", source="kite_mcp_historical"
        )
        print(underlying, "bars", len(df))


if __name__ == "__main__":
    main()
