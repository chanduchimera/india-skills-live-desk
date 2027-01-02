import sys
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import option_test as T  # noqa: E402
from index_signals import IST, Bar  # noqa: E402


def bar(i, o, h, l, c, day=24):
    t = datetime(2026, 12, day, 9, 15, tzinfo=IST) + timedelta(minutes=5 * i)
    return Bar(t, o, h, l, c)


def quiet(n, px=100.0):
    return [bar(i, px, px + 1, px - 1, px + 0.2) for i in range(n)]


class OptionTest(unittest.TestCase):
    def test_no_opposite_candle_makes_no_signal(self):
        bars = quiet(20)
        # displacement with no red candle in the previous 3
        bars.append(bar(20, 100, 112, 99, 111))
        self.assertEqual(T.signals(bars), [])

    def test_long_confirms_two_bars_after_retest(self):
        bars = quiet(20)
        bars.append(bar(20, 101, 102, 98, 99))          # bearish order block
        bars.append(bar(21, 99, 112, 99, 111))          # bullish displacement
        bars.append(bar(22, 110, 111, 108, 109))        # still above the zone
        bars.append(bar(23, 109, 110, 101, 104))        # retest: low reaches zone high 102
        bars.append(bar(24, 104, 106, 103, 105))        # wait bar
        bars.append(bar(25, 105, 112, 104, 111))        # close above retest high 110
        found = T.signals(bars)
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]["direction"], "long")
        self.assertEqual(found[0]["i"], 25)
        self.assertEqual(found[0]["stop"], 98)         # zone low, lower than retest low

    def test_touch_without_confirmation_is_not_a_trade(self):
        bars = quiet(20)
        bars.append(bar(20, 101, 102, 98, 99))
        bars.append(bar(21, 99, 112, 99, 111))
        bars.append(bar(22, 110, 111, 108, 109))
        bars.append(bar(23, 109, 110, 101, 104))
        bars.append(bar(24, 104, 106, 103, 105))
        bars.append(bar(25, 105, 109, 104, 108))        # close stays under retest high
        self.assertEqual(T.signals(bars), [])

    def test_same_bar_stop_and_target_counts_as_stop(self):
        bars = quiet(20)
        bars.append(bar(20, 101, 102, 98, 99))
        bars.append(bar(21, 99, 112, 99, 111))
        bars.append(bar(22, 110, 111, 108, 109))
        bars.append(bar(23, 109, 110, 101, 104))
        bars.append(bar(24, 104, 106, 103, 105))
        bars.append(bar(25, 105, 112, 104, 111))
        # risk is 111 - 98 = 13, target 150; this bar spans both
        bars.append(bar(26, 111, 160, 90, 120))
        sig = T.signals(bars)[0]
        scored = T._score(bars, sig)
        self.assertEqual(scored["result"], "stop")
        self.assertLess(scored["points"], 0)


if __name__ == "__main__":
    unittest.main()
