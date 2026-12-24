import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import index_signals as I  # noqa: E402
import lunch_gate as G  # noqa: E402
from index_signals import IST  # noqa: E402


def shadow(n, r_of, setup="reversal", start=datetime(2026, 9, 1)):
    out = []
    for i in range(n):
        d = (start + timedelta(days=i)).date().isoformat()
        r = r_of(i)
        out.append({"date": d, "time": "12:15", "index": "NIFTY", "pattern": "Bullish engulfing" if setup == "reversal"
                    else "Flush reversal", "setup": setup, "direction": "long", "entry": 1, "stop_loss": 0,
                    "target": 4, "result": "target" if r > 0 else "stop", "R": r, "exit_time": "12:40"})
    return out


AFTER_CLOSE = datetime(2026, 12, 24, 15, 40, tzinfo=IST)


class GateTest(unittest.TestCase):
    def tearDown(self):
        I.LUNCH_OPEN.clear()

    def test_stays_blocked_until_enough_trades(self):
        j = {"trades": []}
        g = G.update(j, AFTER_CLOSE, [], shadow_fn=lambda s: shadow(10, lambda i: 3.0))
        self.assertEqual(g["setups"]["reversal"]["status"], "blocked")
        self.assertIn("10 of 30", g["setups"]["reversal"]["why"])
        self.assertNotIn("reversal", I.LUNCH_OPEN)

    def test_lifts_when_proven(self):
        j = {"trades": []}
        log = []
        g = G.update(j, AFTER_CLOSE, log, shadow_fn=lambda s: shadow(40, lambda i: 3.0 if i % 2 else -1.0))
        self.assertEqual(g["setups"]["reversal"]["status"], "open")
        self.assertIn("reversal", I.LUNCH_OPEN)
        self.assertEqual(g["setups"]["flush"]["status"], "blocked")
        self.assertTrue(any("LIFTED" in x for x in log))

    def test_losing_shadow_stays_blocked(self):
        g = G.update({"trades": []}, AFTER_CLOSE, [], shadow_fn=lambda s: shadow(40, lambda i: 3.0 if i % 4 == 0 else -1.0))
        self.assertEqual(g["setups"]["reversal"]["status"], "blocked")
        self.assertIn("average", g["setups"]["reversal"]["why"])

    def test_one_good_half_is_not_enough(self):
        g = G.update({"trades": []}, AFTER_CLOSE, [],
                     shadow_fn=lambda s: shadow(40, lambda i: -1.0 if i < 20 else 3.0))
        self.assertEqual(g["setups"]["reversal"]["status"], "blocked")
        self.assertIn("halves", g["setups"]["reversal"]["why"])

    def test_reblocks_when_real_lunch_calls_lose(self):
        j = {"trades": []}
        G.update(j, AFTER_CLOSE, [], shadow_fn=lambda s: shadow(40, lambda i: 3.0 if i % 2 else -1.0))
        opened = j["lunch_gate"]["setups"]["reversal"]["opened"]
        j["trades"] = [{"engine": "index", "status": "closed", "date": opened, "signal_time": f"{opened} 12:{10 + k:02d}",
                        "setup": "Hammer", "R": -1.0, "stage": "stop"} for k in range(20)]
        log = []
        g = G.update(j, AFTER_CLOSE + timedelta(days=1), log, shadow_fn=lambda s: [])
        st = g["setups"]["reversal"]
        self.assertEqual(st["status"], "blocked")
        self.assertEqual(st["count_from"], (AFTER_CLOSE + timedelta(days=1)).date().isoformat())
        self.assertEqual(st["shadow"]["n"], 0)  # old shadow trades no longer count
        self.assertNotIn("reversal", I.LUNCH_OPEN)
        self.assertTrue(any("RESTORED" in x for x in log))

    def test_skips_unfinished_today_and_dedupes(self):
        today = AFTER_CLOSE.date().isoformat()
        t = shadow(1, lambda i: 3.0, start=datetime(2026, 12, 24))
        j = {"trades": []}
        G.update(j, AFTER_CLOSE.replace(hour=13), [], shadow_fn=lambda s: t)
        self.assertEqual(len(j["lunch_gate"]["shadow"]), 0)
        G.update(j, AFTER_CLOSE, [], shadow_fn=lambda s: t)
        G.update(j, AFTER_CLOSE, [], shadow_fn=lambda s: t)
        self.assertEqual([x["date"] for x in j["lunch_gate"]["shadow"]], [today])

    def test_setup_of_and_lunch(self):
        self.assertEqual(I.setup_of("Flush reversal"), "flush")
        self.assertEqual(I.setup_of("Higher-low breakout"), "structure")
        self.assertEqual(I.setup_of("Bullish engulfing"), "reversal")
        self.assertTrue(I.in_lunch("12:00") and I.in_lunch("12:55") and not I.in_lunch("13:00"))


if __name__ == "__main__":
    unittest.main()
