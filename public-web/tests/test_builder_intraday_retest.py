import datetime as dt
import unittest

from builder import intraday_retest as R
from intraday import backtest as bt
from intraday.bars import Bar

D0 = dt.date(2026, 3, 2)


def quiet_day(day, px=100.0, n=75):
    t0 = dt.datetime.combine(day, dt.time(9, 15))
    return [Bar(t0 + dt.timedelta(minutes=5 * k), px, px + 0.05, px - 0.05, px, 1000) for k in range(n)]


class Regime(unittest.TestCase):
    rows = [{"d": "2026-03-01", "trend": "weak_bull"}, {"d": "2026-03-02", "trend": "strong_bear"}]

    def test_uses_the_previous_session_only(self):
        row = R.regime_before(self.rows, D0)
        self.assertEqual(row["trend"], "weak_bull")

    def test_trend_and_range_rules(self):
        bull = {"trend": "weak_bull"}
        self.assertTrue(R.regime_allows(bull, 1, "trend"))
        self.assertFalse(R.regime_allows(bull, -1, "trend"))
        self.assertFalse(R.regime_allows({"trend": "sideways"}, 1, "trend"))
        self.assertTrue(R.regime_allows({"trend": "sideways"}, -1, "range"))
        self.assertFalse(R.regime_allows({"trend": "weak_bear"}, 1, "range"))
        self.assertFalse(R.regime_allows(None, 1, "trend"))


class Sector(unittest.TestCase):
    def test_confirms_only_with_bars_closed_by_the_signal(self):
        bars = quiet_day(D0, 100.0)
        bars[5] = bars[5]._replace(c=101.0)          # the 09:40 bar, closed at 09:45
        self.assertTrue(R.sector_confirms(bars, 30, 1))
        self.assertFalse(R.sector_confirms(bars, 30, -1))
        later = list(bars)
        later[6] = later[6]._replace(c=90.0)         # 09:45 bar, not yet closed at 09:45
        self.assertTrue(R.sector_confirms(later, 30, 1))

    def test_missing_bars_do_not_confirm(self):
        self.assertFalse(R.sector_confirms(None, 30, 1))
        self.assertFalse(R.sector_confirms([], 30, 1))


class Stops(unittest.TestCase):
    def test_wider_floor_raises_risk_and_defaults_are_unchanged(self):
        d1 = D0 - dt.timedelta(days=1)
        base = bt.Base({d1: quiet_day(d1), D0: quiet_day(D0)})
        entry_i = 75 + 6
        sig = [bt.Signal(0, entry_i, 99.9, 1.0)]
        normal = bt.simulate(base, sig, 1, "hold_to_close")[0]
        wide = bt.simulate(base, sig, 1, "hold_to_close", stop_min_atr=1.0, stop_max_atr=3.0)[0]
        self.assertGreater(wide["risk"], normal["risk"])
        again = bt.simulate(base, sig, 1, "hold_to_close")[0]
        self.assertEqual(again["risk"], normal["risk"])

    def test_double_slippage_lowers_net(self):
        d1 = D0 - dt.timedelta(days=1)
        base = bt.Base({d1: quiet_day(d1), D0: quiet_day(D0)})
        sig = [bt.Signal(0, 81, 99.0, 1.0)]
        a = bt.simulate(base, sig, 1, "hold_to_close")[0]
        b = bt.simulate(base, sig, 1, "hold_to_close", slip_mult=2.0)[0]
        self.assertLess(b["net"], a["net"])


class Gates(unittest.TestCase):
    def test_a_losing_book_fails(self):
        research = {"n": 80, "expectancy_r": -0.1, "ci90_r": [-0.2, 0.0], "profit_factor": 0.8}
        hold = {"n": 20, "expectancy_r": 0.1, "profit_factor": 1.2}
        slip = {"n": 80, "expectancy_r": -0.2}
        failed = R.judge(research, hold, slip)
        self.assertIn("research expectancy", failed)
        self.assertIn("2x slippage", failed)

    def test_too_few_trades_fail_before_the_other_checks(self):
        failed = R.judge({"n": 10}, {"n": 4}, {"n": 0})
        self.assertEqual(failed, ["research trades", "2x slippage", "hold-out trades"])
