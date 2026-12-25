import datetime as dt
import math
import random
import tempfile
import unittest
from pathlib import Path

from builder import daily, regime
from builder.daily import DayBar


def feat(**kw):
    base = {"close": 110, "sma50": 105, "sma200": 100, "slope50": 2.0, "adx": 30, "breadth50": 70,
            "atr_pct_rank": 50, "vix_rank": 50, "gap_days10": 0, "er20": 0.5}
    base.update(kw)
    return base


class Classify(unittest.TestCase):
    def test_trend_labels(self):
        self.assertEqual(regime.classify(feat())["trend"], "strong_bull")
        self.assertEqual(regime.classify(feat(breadth50=55))["trend"], "weak_bull")
        self.assertEqual(regime.classify(feat(breadth50=None))["trend"], "weak_bull")
        self.assertEqual(regime.classify(feat(adx=15, slope50=0.5))["trend"], "sideways")
        self.assertEqual(regime.classify(feat(adx=15, slope50=2.0))["trend"], "weak_bull")
        bear = feat(close=90, sma50=95, sma200=100, slope50=-2.0, breadth50=30)
        self.assertEqual(regime.classify(bear)["trend"], "strong_bear")
        self.assertEqual(regime.classify(dict(bear, adx=22))["trend"], "weak_bear")
        # 2 of 3 votes decide the side: above SMA 200 but below a falling SMA 50 -> bear side
        self.assertEqual(regime.classify(feat(close=101, sma50=105, slope50=-1.5))["trend"], "weak_bear")

    def test_volatility_and_flags(self):
        self.assertEqual(regime.classify(feat(atr_pct_rank=10, vix_rank=20))["volatility"], "low")
        self.assertEqual(regime.classify(feat(atr_pct_rank=90, vix_rank=None))["volatility"], "high")
        self.assertEqual(regime.classify(feat(atr_pct_rank=None, vix_rank=None))["volatility"], None)
        self.assertTrue(regime.classify(feat(gap_days10=5))["gap_driven"])
        self.assertTrue(regime.classify(feat(er20=0.1))["choppy"])
        self.assertFalse(regime.classify(feat(er20=0.1, atr_pct_rank=10, vix_rank=10))["choppy"])

    def test_missing_inputs_give_no_label(self):
        self.assertIsNone(regime.classify(feat(sma200=None))["trend"])


class Helpers(unittest.TestCase):
    def test_pct_rank_and_trailing(self):
        self.assertEqual(regime.pct_rank([1, 2, 3, 4], 3), 75.0)
        out = regime.trailing_pct(list(range(10)), n=5, min_n=3)
        self.assertEqual(out[:2], [None, None])
        self.assertEqual(out[9], 100.0)

    def test_efficiency(self):
        self.assertEqual(regime.efficiency([1, 2, 3], n=2)[2], 1.0)
        self.assertEqual(regime.efficiency([1, 2, 1], n=2)[2], 0.0)

    def test_breadth_and_advance_decline(self):
        days = [dt.date(2024, 1, d) for d in range(1, 4)]
        up = [DayBar(d, 1, 1, 1, float(i + 1), 1) for i, d in enumerate(days)]
        down = [DayBar(d, 1, 1, 1, float(3 - i), 1) for i, d in enumerate(days)]
        stocks = {"S%d" % i: (up if i < 15 else down) for i in range(20)}
        pct, adv = regime.breadth(stocks, days, n=2)
        self.assertIsNone(pct[days[0]])
        self.assertEqual(pct[days[2]], 75.0)
        self.assertEqual(adv[days[2]], (15, 5))
        _, adv2 = regime.breadth(stocks, days, n=2, exclude={"S0": {days[2]}})
        self.assertEqual(adv2[days[2]], (14, 5))

    def test_dispersion(self):
        days = [dt.date(2024, 1, 1) + dt.timedelta(days=i) for i in range(3)]
        sec = {"A%d" % k: [DayBar(d, 1, 1, 1, 100.0 * (1 + 0.1 * k * i), 1) for i, d in enumerate(days)]
               for k in range(8)}
        disp = regime.dispersion(sec, days, n=1)
        self.assertIsNone(disp[days[0]])
        self.assertGreater(disp[days[1]], 0)

    def test_lookup_returns_label_known_on_or_before(self):
        lk = regime.Lookup([{"d": "2024-01-02", "trend": "a"}, {"d": "2024-01-04", "trend": "b"}])
        self.assertIsNone(lk.at(dt.date(2024, 1, 1)))
        self.assertEqual(lk.at(dt.date(2024, 1, 3))["trend"], "a")
        self.assertEqual(lk.at(dt.date(2024, 1, 4))["trend"], "b")


class NoLookAhead(unittest.TestCase):
    def test_labels_do_not_change_when_later_data_is_removed(self):
        rnd = random.Random(7)
        days, d, c = [], dt.date(2015, 1, 1), 100.0
        bars, vix = [], []
        while len(bars) < 420:
            if d.weekday() < 5:
                o = c * (1 + rnd.gauss(0, 0.004))
                c = o * (1 + rnd.gauss(0.0004, 0.01))
                bars.append(DayBar(d, o, max(o, c) * 1.004, min(o, c) * 0.996, c, 0))
                vix.append(DayBar(d, 15, 15, 15, 15 + 5 * math.sin(len(bars) / 30), 0))
            d += dt.timedelta(days=1)
        with tempfile.TemporaryDirectory() as a, tempfile.TemporaryDirectory() as b:
            daily.write("NIFTY50", bars, Path(a))
            daily.write("INDIAVIX", vix, Path(a))
            cut = 350
            daily.write("NIFTY50", bars[:cut], Path(b))
            daily.write("INDIAVIX", vix[:cut], Path(b))
            full, part = regime.build(Path(a)), regime.build(Path(b))
        self.assertEqual(full[:cut], part)
        self.assertTrue(any(r["trend"] for r in part))


if __name__ == "__main__":
    unittest.main()
