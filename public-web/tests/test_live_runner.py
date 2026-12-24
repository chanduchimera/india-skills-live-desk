import sys
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import live_runner  # noqa: E402
from index_signals import IST  # noqa: E402


def trade(key, status, **kw):
    return {"key": key, "status": status, "signal_time": "2026-12-24 " + key, "index": "NIFTY", **kw}


class MergeTest(unittest.TestCase):
    def test_union_and_closed_wins(self):
        local = {"updated": "2026-12-24 13:05 IST", "trades": [trade("10:00", "open", R=0.4), trade("11:00", "open")]}
        remote = {"updated": "2026-12-24 12:00 IST", "swing": {"x": 1},
                  "trades": [trade("10:00", "closed", R=-1.0), trade("09:45", "closed")]}
        out = live_runner.merge_paper(local, remote)
        by = {t["key"]: t for t in out["trades"]}
        self.assertEqual(sorted(by), ["09:45", "10:00", "11:00"])
        self.assertEqual(by["10:00"]["status"], "closed")
        self.assertEqual(out["updated"], "2026-12-24 13:05 IST")
        self.assertEqual(out["swing"], {"x": 1})

    def test_local_wins_when_both_open(self):
        out = live_runner.merge_paper({"trades": [trade("10:00", "open", R=0.4)]},
                                      {"trades": [trade("10:00", "open", R=0.1)]})
        self.assertEqual(out["trades"][0]["R"], 0.4)

    def test_intraday_merge(self):
        out = live_runner.merge_intraday({"calls": [{"id": "a", "v": 2}]}, {"calls": [{"id": "a", "v": 1}, {"id": "b"}]})
        self.assertEqual({c["id"]: c.get("v") for c in out["calls"]}, {"a": 2, "b": None})


class DueTest(unittest.TestCase):
    def test_after_next_candle(self):
        self.assertEqual(live_runner._due(datetime(2026, 12, 24, 12, 47, 10, tzinfo=IST)).strftime("%H:%M:%S"), "12:50:40")
        self.assertEqual(live_runner._due(datetime(2026, 12, 24, 12, 55, 0, tzinfo=IST)).strftime("%H:%M:%S"), "13:00:40")
        self.assertEqual(live_runner._due(datetime(2026, 12, 24, 12, 58, 0, tzinfo=IST)).strftime("%H:%M:%S"), "13:00:40")


if __name__ == "__main__":
    unittest.main()
