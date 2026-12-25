import datetime as dt
import unittest

from builder import swing_walkforward as W


def tr(d, r, sym="A"):
    return {"exit_date": d, "net_r": r, "symbol": sym, "sector": "S"}


class Windows(unittest.TestCase):
    def test_yearly_windows_do_not_overlap_their_oos(self):
        ws = W.windows(dt.date(2014, 7, 1), dt.date(2016, 3, 31))
        self.assertEqual(len(ws), 2)
        a, b, c, d = ws[0]
        self.assertEqual((a, b, c, d), (dt.date(2011, 7, 1), dt.date(2014, 6, 30), dt.date(2014, 7, 1), dt.date(2015, 6, 30)))
        self.assertEqual(ws[1][3], dt.date(2016, 3, 31))
        for a, b, c, d in ws:
            self.assertLess(b, c)


class Pick(unittest.TestCase):
    def test_highest_expectancy_first_on_tie(self):
        self.assertEqual(W.pick_exit({"x": {"n": 10, "expectancy_r": 0.1}, "y": {"n": 10, "expectancy_r": 0.2}}), "y")
        self.assertEqual(W.pick_exit({"x": {"n": 10, "expectancy_r": 0.2}, "y": {"n": 10, "expectancy_r": 0.2}}), "x")
        self.assertEqual(W.pick_exit({"x": {"n": 0}, "y": {"n": 5, "expectancy_r": -0.1}}), "y")
        self.assertIsNone(W.pick_exit({"x": {"n": 0}}))


class Measures(unittest.TestCase):
    def test_drawdown_and_month_share(self):
        ts = [tr("2024-01-05", 2), tr("2024-02-05", -3), tr("2024-03-05", 1), tr("2024-04-05", 4)]
        d = W.drawdown_r(ts)
        self.assertEqual((d["total_r"], d["max_drawdown_r"], d["recovery_factor"]), (4, 3, 1.33))
        self.assertEqual(W.top_month_share(ts), 100.0)
        self.assertIsNone(W.top_month_share([tr("2024-01-05", -1)]))

    def test_levels_label_small_samples(self):
        ts = [tr("2024-01-05", 1, "A")] * 31 + [tr("2024-01-05", -1, "B")] * 3
        lv = W.levels(ts)
        self.assertEqual(lv["stock"]["A"]["evidence"], "enough to report")
        self.assertTrue(lv["stock"]["B"]["evidence"].startswith("insufficient"))


class Gates(unittest.TestCase):
    def good(self, **kw):
        t = {"n": 200, "expectancy_r": 0.2, "profit_factor_r": 1.5, "expectancy_r_2x_slip": 0.1, "recovery_factor": 2,
             "max_drawdown_r": 10, "total_r": 40, "top_stock_share": 10, "top_stock": "A", "top_month_share": 10}
        t.update(kw)
        return t

    def wf(self, signs):
        return [{"counts": True, "oos": {"n": 20, "expectancy_r": s}} for s in signs] + \
               [{"counts": False, "oos": {"n": 20, "expectancy_r": -1}}]

    def test_pass_and_fail_reasons(self):
        pert = [{"n": 50, "expectancy_r": 0.1}] * 4
        self.assertEqual(W.apply_gates(self.good(), self.wf([1, 1, -1]), pert, 0.05), [])
        why = W.apply_gates(self.good(profit_factor_r=1.2, n=80), self.wf([1, -1]), pert, 0.3)
        self.assertTrue(any("profit factor" in w for w in why))
        self.assertTrue(any("test trades" in w for w in why))
        self.assertTrue(any("walk-forward" in w for w in why))
        self.assertTrue(any("random" in w for w in why))
        why = W.apply_gates(self.good(), self.wf([1]), [{"n": 50, "expectancy_r": -0.1}] * 2 + pert[:2], None)
        self.assertTrue(any("nearby settings" in w for w in why))

    def test_pre_2020_windows_ignored(self):
        self.assertEqual(W.apply_gates(self.good(), self.wf([1, 1]), [], None), [])


class Profiles(unittest.TestCase):
    class P:
        def __init__(self, sym):
            self.sym, self.sector_name = sym, "S"
            self.d = [dt.date(2020, 1, 1), dt.date(2026, 12, 24)]

    def test_no_candidate_means_no_trade(self):
        ideas = {"x": {"state": "rejected", "levels": {"stock": {}}}}
        p = W.stock_profiles([self.P("A")], ideas)[0]
        self.assertEqual(p["status"], "NO TRADE")
        self.assertIsNone(p["primary_strategy"])

    def test_candidate_pooled_unless_stock_evidence_against(self):
        ideas = {"x": {"state": "candidate", "levels": {"stock": {"B": {"n": 40, "expectancy_r": -0.2}}}}}
        a, b = W.stock_profiles([self.P("A"), self.P("B")], ideas)
        self.assertEqual(a["primary_strategy"], "x")
        self.assertIsNone(b["primary_strategy"])


if __name__ == "__main__":
    unittest.main()
