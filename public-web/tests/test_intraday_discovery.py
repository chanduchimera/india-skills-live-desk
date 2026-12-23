import datetime as dt
import math
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from intraday import discovery as D  # noqa: E402


def trades(pairs):
    return [{"day": d, "net_r": r, "net": r * 100} for d, r in pairs]


class Folds(unittest.TestCase):
    def test_walk_forward_windows(self):
        f = D.folds(dt.date(2022, 1, 3), dt.date(2026, 6, 22))
        self.assertEqual(len(f), 14)
        self.assertEqual(f[0], {"train": [dt.date(2022, 1, 1), dt.date(2023, 1, 1)],
                                "validate": [dt.date(2023, 1, 1), dt.date(2023, 4, 1)]})
        self.assertEqual(f[-1]["validate"], [dt.date(2026, 4, 1), dt.date(2026, 6, 22)])
        for a, b in zip(f, f[1:]):
            self.assertEqual(a["validate"][1], b["validate"][0])          # validation windows tile the period
            self.assertLessEqual(b["train"][1], b["validate"][0])         # train always ends before validate
        self.assertTrue(all(x["validate"][1] <= dt.date(2026, 6, 22) for x in f))

    def test_add_months(self):
        self.assertEqual(D.add_months(dt.date(2025, 11, 20), 3), dt.date(2026, 2, 1))
        self.assertEqual(D.add_months(dt.date(2026, 6, 1), -12), dt.date(2025, 6, 1))


class Windows(unittest.TestCase):
    def test_stats_match_direct_calculation(self):
        rnd = random.Random(4)
        pairs = sorted((rnd.randrange(100), rnd.gauss(0.1, 1)) for _ in range(300))
        t = D.Trades(trades(pairs))
        for a, b in ((0, 100), (10, 40), (55, 56), (90, 95)):
            sub = [r for d, r in pairs if a <= d < b]
            st = t.stats(a, b)
            self.assertEqual(st["n"], len(sub))
            if len(sub) > 1:
                m = sum(sub) / len(sub)
                sd = math.sqrt(sum((x - m) ** 2 for x in sub) / (len(sub) - 1))
                self.assertAlmostEqual(st["mean_r"], m)
                self.assertAlmostEqual(st["sd"], sd)
                pos, neg = sum(x for x in sub if x > 0), -sum(x for x in sub if x <= 0)
                self.assertAlmostEqual(st["pf"], pos / neg)

    def test_select_uses_lower_bound_and_filters(self):
        many = D.Trades(trades([(d, 0.2 + (0.05 if d % 2 else -0.05)) for d in range(60)]))      # steady
        noisy = D.Trades(trades([(d, 0.4 + (2.0 if d % 2 else -2.0)) for d in range(60)]))      # higher mean, noisy
        few = D.Trades(trades([(d, 1.0) for d in range(10)]))                                  # too few
        loser = D.Trades(trades([(d, -0.1) for d in range(60)]))
        k, st = D.select({"many": many, "noisy": noisy, "few": few, "loser": loser}, 0, 60)
        self.assertEqual(k, "many")
        self.assertIsNone(D.select({"loser": loser, "few": few}, 0, 60))
        self.assertIsNone(D.select({"many": many}, 60, 120))       # nothing in the window

    def test_bootstrap_by_day(self):
        pairs = [(d, 0.3 + (0.5 if d % 3 else -0.6)) for d in range(80)]
        lo, hi = D.bootstrap_mean(pairs, reps=1000)
        m = sum(r for _, r in pairs) / len(pairs)
        self.assertLess(lo, m)
        self.assertGreater(hi, m)
        self.assertEqual(D.bootstrap_mean(pairs, reps=1000), (lo, hi))   # seeded

    def test_pool_equals_all_trades_at_once(self):
        rnd = random.Random(9)
        groups = [[rnd.gauss(k * 0.1, 1 + k) for _ in range(20 + 10 * k)] for k in range(4)]
        parts = []
        for g in groups:
            m = sum(g) / len(g)
            parts.append([len(g), m, math.sqrt(sum((x - m) ** 2 for x in g) / (len(g) - 1))])
        n, m, sd = D._pool(parts)
        allx = [x for g in groups for x in g]
        am = sum(allx) / len(allx)
        self.assertEqual(n, len(allx))
        self.assertAlmostEqual(m, am)
        self.assertAlmostEqual(sd, math.sqrt(sum((x - am) ** 2 for x in allx) / (len(allx) - 1)))

    def test_pooled_aligns_folds_by_window(self):
        name = next(iter(D.S.STRATEGIES))
        good = D._key(name, {"a": 1}, 15, 1, "target_2R")
        bad = D._key(name, {"a": 2}, 15, -1, "target_2R")
        wins = [["2023-0%d-01" % m, "2023-0%d-01" % (m + 3)] for m in (1, 4)] + [["2024-01-01", "2024-04-01"]]
        cf = {}
        for i in range(4):
            w = wins[1:] if i == 3 else wins                       # the newest stock misses the first fold
            cf["S%d" % i] = {"folds": w, "configs": {
                good: {"folds": [[100, 0.2, 1.0, 25, 0.15, 1.0] for _ in w], "holdout": [30, 0.2, 1.0]},
                bad: {"folds": [[100, -0.1, 1.0, 25, -0.1, 1.0] for _ in w], "holdout": [30, -0.1, 1.0]}}}
        out = D.pooled("test", list(cf), cf)
        self.assertEqual([r["validate"] for r in out["folds"]], wins)
        self.assertEqual([r["key"] for r in out["folds"]], [good] * 3)
        self.assertEqual(out["folds"][0]["train_n"], 300)            # three stocks in the first window
        self.assertEqual(out["folds"][1]["validate_n"], 100)
        self.assertEqual(out["final_choice"]["key"], good)
        self.assertEqual(out["final_choice"]["holdout_n"], 120)
        self.assertTrue(out["checks"]["holdout_trades"])
        self.assertFalse(out["checks"]["wf_expectancy"])            # three folds: too few to judge
        self.assertEqual(out["verdict"], "NO TRADE")

    def test_drawdown_of_clustered_losses_is_flagged(self):
        rs = [1.0] * 30 + [-1.0] * 30
        dd, dd95 = D.dd_check(rs, reps=300)
        self.assertEqual(dd, 30.0)
        self.assertGreater(dd, dd95)


if __name__ == "__main__":
    unittest.main()
