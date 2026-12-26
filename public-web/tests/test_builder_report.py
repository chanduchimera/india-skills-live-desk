import csv
import datetime as dt
import gzip
import json
import tempfile
import unittest
from pathlib import Path

from builder import report


class Report(unittest.TestCase):
    def test_missing_inputs_are_listed_and_nothing_is_invented(self):
        with tempfile.TemporaryDirectory() as tmp:
            doc = report.build(Path(tmp))
        self.assertIn("regime", doc["missing"])
        self.assertIsNone(doc["overview"]["regime"])
        self.assertEqual(doc["signals"]["buy"], 0)
        self.assertEqual(doc["failures"]["validated_improvements"], [])
        self.assertTrue(any(w.startswith("Missing inputs") for w in doc["warnings"]))

    def test_rejection_reasons_are_counted(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            sig = root / "builder" / "signals"
            sig.mkdir(parents=True)
            (sig / "signals_latest.json").write_text(json.dumps({
                "asof": "2026-12-24",
                "counts": {"NO TRADE": 2},
                "cards": [
                    {"status": "NO TRADE", "reasons": ["no validated strategy", "stale data"]},
                    {"status": "NO TRADE", "reasons": ["no validated strategy"]},
                ],
            }), encoding="utf-8")
            doc = report.build(root)
        self.assertEqual(doc["asof"], "2026-12-24")
        self.assertEqual(doc["signals"]["rejection_reasons"][0], {"reason": "no validated strategy", "n": 2})
        self.assertEqual(doc["signals"]["buy"], 0)

    def test_intraday_scan_keeps_stored_prices_only(self):
        cut = report.intraday_scan({
            "asof": "2026-12-24", "data_through": "2026-12-23", "eligible": 1, "excluded_count": 0,
            "rows": [{"rank": 1, "symbol": "ABB", "name": "ABB", "sector_index": "NIFTYINFRA",
                      "score": 80, "bias": "LONG",
                      "m": {"price": 10, "last_move_pct": 1.2, "atr_pct": 2, "rel_volume": 1.1,
                            "rs20": -1, "adv_cr": 50, "last_session": "2026-12-23"},
                      "components": {"liquidity": 40}}],
        })
        self.assertEqual(cut["rows"][0]["price"], 10)
        self.assertNotIn("live", cut["rows"][0])
        self.assertIn("Not a live price", cut["note"])

    def test_candles_keep_the_newest_sessions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with gzip.open(root / "NIFTY50.csv.gz", "wt", encoding="utf-8", newline="") as fh:
                w = csv.DictWriter(fh, fieldnames=["d", "o", "h", "l", "c", "v"])
                w.writeheader()
                for i in range(5):
                    d = dt.date(2026, 1, 1) + dt.timedelta(days=i)
                    w.writerow({"d": d.isoformat(), "o": 100 + i, "h": 101 + i, "l": 99 + i,
                                "c": 100.5 + i, "v": 1})
            doc = report.candles(sessions=2, root=root)
        self.assertEqual([row[0] for row in doc["symbols"]["NIFTY50"]], ["2026-01-04", "2026-01-05"])
        self.assertNotIn("ABB", doc["symbols"])
