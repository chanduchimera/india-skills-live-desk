import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import index_signals as I  # noqa: E402
from index_signals import IST  # noqa: E402


def bars(path):
    t = datetime(2026, 12, 24, 10, 0, tzinfo=IST)
    out = []
    for k, (lo, hi) in enumerate(path):
        out.append(I.Bar(t + timedelta(minutes=5 * k), (lo + hi) / 2, hi, lo, (lo + hi) / 2))
    return out


CALL = {"direction": "long", "entry": 100.0, "stop_loss": 90.0, "target": 130.0, "risk_points": 10.0}
# up 1.2R, back to entry, then on to target
PATH = [(100, 112), (99.5, 105), (104, 131)]


class OutcomeTest(unittest.TestCase):
    def test_v1_trade_moves_stop_at_1R(self):
        res = I._outcome(dict(CALL, breakeven_r=1.0), bars(PATH))
        self.assertEqual(res["result"], "breakeven")
        self.assertEqual(res["R"], 0.0)

    def test_v2_trade_keeps_initial_stop_until_1_5R(self):
        res = I._outcome(dict(CALL, breakeven_r=1.5), bars(PATH))
        self.assertEqual(res["result"], "target")
        self.assertEqual(res["R"], I.RR)

    def test_default_is_current_rule(self):
        self.assertEqual(I.BREAKEVEN_AT_R, 1.5)
        res = I._outcome(dict(CALL), bars([(100, 116), (99.5, 105)]))
        self.assertEqual(res["result"], "breakeven")


if __name__ == "__main__":
    unittest.main()
