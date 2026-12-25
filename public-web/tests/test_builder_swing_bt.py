import datetime as dt
import random
import unittest

from builder import swing_backtest as B
from builder import swing_strategies as S
from builder.daily import DayBar


def days(n, start=dt.date(2015, 1, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def flat_bars(n=300, px=100.0, rng=1.0):
    return [DayBar(d, px, px + rng, px - rng, px, 1_000_000) for d in days(n)]


def panel(bars, **kw):
    nifty = {b.d: 100.0 for b in bars}
    return B.Panel("TEST", bars, nifty, nifty, "SEC", **kw)


def series(n=600, seed=5, drift=0.0006):
    rnd = random.Random(seed)
    c, out = 100.0, []
    for d in days(n):
        o = c * (1 + rnd.gauss(0, 0.004))
        c = o * (1 + drift + rnd.gauss(0, 0.013))
        out.append(DayBar(d, o, max(o, c) * 1.007, min(o, c) * 0.993, c, rnd.randint(500_000, 3_000_000)))
    return out


class Helpers(unittest.TestCase):
    def test_rolling_extreme_excludes_today(self):
        xs = [1, 5, 2, 8, 3, 4]
        self.assertEqual(B.rolling_extreme(xs, 2), [None, None, 5, 5, 8, 8])
        self.assertEqual(B.rolling_extreme(xs, 3, hi=False), [None, None, None, 1, 2, 2])

    def test_prior_mean(self):
        self.assertEqual(B.prior_mean([1, 2, 3, 4], 2), [None, None, 1.5, 2.5])


class Walk(unittest.TestCase):
    def setUp(self):
        self.bars = flat_bars(300)

    def at(self, k, o, h, l, c):
        self.bars[k] = self.bars[k]._replace(o=o, h=h, l=l, c=c)

    def test_stop_and_target_same_day_is_stop(self):
        self.at(260, 100, 115, 90, 105)
        w = B.walk(panel(self.bars), 260, 95.0, 5.0, "target_2R")
        self.assertEqual((w["reason"], w["exit"], w["j"]), ("stop", 95.0, 260))

    def test_gap_through_stop_fills_at_open(self):
        self.at(261, 92, 93, 90, 91)
        w = B.walk(panel(self.bars), 260, 95.0, 5.0, "target_2R")
        self.assertEqual((w["reason"], w["exit"]), ("stop", 92))

    def test_target_and_gap_above_target(self):
        self.at(262, 104, 111, 103, 110)
        w = B.walk(panel(self.bars), 260, 95.0, 5.0, "target_2R")
        self.assertEqual((w["reason"], w["exit"], w["j"]), ("target", 110.0, 262))
        self.at(262, 112, 113, 111, 112)
        w = B.walk(panel(self.bars), 260, 95.0, 5.0, "target_2R")
        self.assertEqual((w["reason"], w["exit"]), ("target", 112))

    def test_time_exit_at_next_open(self):
        w = B.walk(panel(self.bars), 260, 95.0, 5.0, "time_10")
        self.assertEqual((w["reason"], w["j"]), ("time", 270))

    def test_trailing_stop_acts_next_day(self):
        for k in range(260, 270):
            px = 100 + (k - 259) * 2
            self.at(k, px - 1, px + 1, px - 1.5, px)
        self.at(270, 110, 110.5, 100, 101)
        w = B.walk(panel(self.bars), 260, 95.0, 5.0, "trail_3ATR")
        self.assertEqual(w["reason"], "stop")
        self.assertGreater(w["exit"], 100)          # stop had trailed above entry
        self.assertEqual(w["j"], 270)

    def test_rule_exit(self):
        P = panel(self.bars)
        w = B.walk(P, 260, 95.0, 5.0, "rule", rule=lambda P, j, p: j == 263)
        self.assertEqual((w["reason"], w["j"]), ("rule", 264))

    def test_open_trade_reported(self):
        w = B.walk(panel(self.bars), 295, 95.0, 5.0, "time_20")
        self.assertEqual(w["reason"], "open")


class Simulate(unittest.TestCase):
    def test_costs_and_skips(self):
        bars = flat_bars(300)
        bars[261] = bars[261]._replace(o=100, h=111, l=99.5, c=110)
        P = panel(bars)
        tally = {}
        tr = B.simulate(P, [(259, 95.0)], "target_2R", tally=tally)
        self.assertEqual(len(tr), 1)
        t = tr[0]
        self.assertEqual(t["reason"], "target")
        self.assertAlmostEqual(t["gross_r"], 2.0)
        self.assertLess(t["net_r"], t["gross_r"])
        self.assertLess(t["net_r_3x"], t["net_r_2x"])
        self.assertLess(t["net_r_2x"], t["net_r"])
        # entry gaps below the stop / far above the signal close
        bars[260] = bars[260]._replace(o=94)
        self.assertEqual(B.simulate(panel(bars), [(259, 95.0)], "time_10", tally=tally), [])
        bars[260] = bars[260]._replace(o=104)
        self.assertEqual(B.simulate(panel(bars), [(259, 95.0)], "time_10", tally=tally), [])
        self.assertEqual(tally, {"gap_below_stop": 1, "gapped_away": 1})

    def test_one_position_at_a_time(self):
        P = panel(flat_bars(300))
        tr = B.simulate(P, [(255, 95.0), (257, 95.0), (270, 95.0)], "time_10")
        self.assertEqual([t["date"] for t in tr], [P.d[255].isoformat(), P.d[270].isoformat()])

    def test_corporate_action_drops_trade_and_blocks_signals(self):
        bars = flat_bars(400)
        ca = bars[265].d
        P = panel(bars, events={ca})
        tally = {}
        self.assertEqual(B.simulate(P, [(259, 95.0)], "time_10", tally=tally), [])
        self.assertEqual(tally, {"corporate_action_or_bad_data": 1})
        self.assertTrue(P.blocked[265] and P.blocked[265 + B.CA_BLOCK - 1])
        self.assertFalse(P.blocked[265 + B.CA_BLOCK] or P.blocked[264])

    def test_stop_bounds(self):
        P = panel(flat_bars(300))                     # ATR is 2.0 on these bars
        start, end = P.d[0], P.d[-1]
        near = B.signals(P, lambda P, i, p: P.c[i] - 0.5 if i == 280 else None, {}, start, end)
        self.assertEqual(near, [(280, 98.0)])         # widened to 1 ATR
        far = B.signals(P, lambda P, i, p: P.c[i] - 7.0 if i == 280 else None, {}, start, end)
        self.assertEqual(far, [])                     # beyond 3 ATR: skipped


class NoLookAhead(unittest.TestCase):
    def test_panel_and_signals_ignore_future_bars(self):
        bars = series(600)
        full, cut = panel(bars), panel(bars[:450])
        for attr in ("atr", "rsi2", "rsi14", "vavg20", "value20"):
            self.assertEqual(getattr(full, attr)[:450], getattr(cut, attr))
        for k in (10, 20, 50, 250):
            self.assertEqual(full.hh[k][:450], cut.hh[k])
        self.assertEqual(full.ema[200][:450], cut.ema[200])
        for P in (full, cut):
            P.rank = {k: [70.0] * len(P.c) for k in ("rs60", "ret60", "rs120", "ret120")}
            P.market_ok = [True] * len(P.c)
        start, end = bars[0].d, bars[448].d
        for sid, st in S.STRATEGIES.items():
            for params in st["params"]:
                a = B.signals(full, st["fn"], params, start, end, st.get("max_atr", 3.0))
                b = B.signals(cut, st["fn"], params, start, end, st.get("max_atr", 3.0))
                self.assertEqual(a, b, (sid, params))

    def test_pivot_lows_need_five_later_bars(self):
        bars = series(320)
        k = 310
        bars[k] = bars[k]._replace(l=bars[k].l * 0.8)
        P = panel(bars)
        self.assertNotIn(bars[k].l, P.pivot_lows(k + 4))
        self.assertIn(bars[k].l, P.pivot_lows(k + 5) if k + 5 < len(bars) else [bars[k].l])


class Ranks(unittest.TestCase):
    def test_cross_sectional_rank(self):
        ps = []
        for s in range(25):
            P = panel(series(300, seed=s))
            ps.append(P)
        B.rank_panels(ps)
        i = 280
        vals = sorted((P.rs[60][i], n) for n, P in enumerate(ps))
        self.assertEqual(ps[vals[0][1]].rank["rs60"][i], 0.0)
        self.assertEqual(ps[vals[-1][1]].rank["rs60"][i], 100.0)


class Gates(unittest.TestCase):
    def row(self, **kw):
        base = {"strategy": "x", "kind": "strategy", "exit": "time_10", "n": 200, "expectancy_r": 0.1,
                "profit_factor_r": 1.4, "expectancy_r_2x_slip": 0.05, "positive_years": 7, "years": 9,
                "top_stock_share": 10.0, "top_stock": "A"}
        base.update(kw)
        return base

    def test_screen(self):
        rows = [self.row(), self.row(n=50), self.row(profit_factor_r=1.1), self.row(expectancy_r=0.01),
                {"strategy": "base_random", "kind": "baseline", "exit": "time_10", "n": 500, "expectancy_r": 0.02}]
        S.apply_gates(rows)
        self.assertEqual(rows[0]["screen"], "shortlist")
        self.assertTrue(rows[1]["screen"].startswith("insufficient"))
        self.assertIn("profit factor", rows[2]["screen"])
        self.assertIn("random", rows[3]["screen"])
        self.assertEqual(rows[4]["screen"], "baseline")

    def test_configs_cover_all(self):
        cfg = list(S.configs())
        self.assertEqual(len({c[0] for c in cfg}), len(S.STRATEGIES))
        self.assertTrue(all(c[3] in B.EXITS for c in cfg))


if __name__ == "__main__":
    unittest.main()
