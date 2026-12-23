import datetime as dt
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from intraday import backtest as bt, costs, strategies as S  # noqa: E402
from intraday.bars import Bar  # noqa: E402

D0 = dt.date(2026, 3, 2)


def quiet_day(day, px=100.0, n=75):
    t0 = dt.datetime.combine(day, dt.time(9, 15))
    return [Bar(t0 + dt.timedelta(minutes=5 * k), px, px + 0.05, px - 0.05, px, 1000) for k in range(n)]


def day_with(day, tail_from, tail, px=100.0):
    """Quiet bars, then from bar index `tail_from` the given (o, h, l, c) bars, then quiet again at the last close."""
    bars = quiet_day(day, px)
    for k, (o, h, l, c) in enumerate(tail):
        b = bars[tail_from + k]
        bars[tail_from + k] = Bar(b.t, o, h, l, c, 1000)
    last = tail[-1][3] if tail else px
    for k in range(tail_from + len(tail), len(bars)):
        b = bars[k]
        bars[k] = Bar(b.t, last, last + 0.05, last - 0.05, last, 1000)
    return bars


def base_of(test_day):
    d1 = D0 - dt.timedelta(days=1)
    return bt.Base({d1: quiet_day(d1), D0: test_day})


def floor(entry, atr):
    return max(bt.STOP_MIN_ATR * atr, bt.COST_FLOOR * costs.cost_pct(entry, None) / 100 * entry)


ENTRY = 75 + 6   # absolute 5-minute index of the 09:45 bar on the test day


class Engine(unittest.TestCase):
    def sim(self, tail, stop, side=1, exit_name="target_2R", atr=1.0):
        base = base_of(day_with(D0, 6, tail))
        return bt.simulate(base, [bt.Signal(0, ENTRY, stop, atr)], side, exit_name)

    def test_long_target(self):
        tr = self.sim([(100, 100.5, 99.5, 100.2), (100.2, 102.3, 100.1, 102.2)], stop=99.0)
        self.assertEqual(len(tr), 1)
        t = tr[0]
        self.assertEqual((t["reason"], t["exit"], t["entry_t"], t["exit_t"]), ("target", 102.0, "09:45", "09:50"))
        self.assertAlmostEqual(t["gross_r"], 2.0)
        qty = costs.quantity(100)
        self.assertAlmostEqual(t["net"], costs.round_trip("BUY", 100, 102, qty, 5, 5)["net"])

    def test_stop_counts_first_when_a_bar_touches_both(self):
        t = self.sim([(100, 100.5, 99.5, 100.2), (100.2, 102.5, 98.8, 101)], stop=99.0)[0]
        self.assertEqual((t["reason"], t["exit"]), ("stop", 99.0))
        qty = costs.quantity(100)
        self.assertAlmostEqual(t["net"], costs.round_trip("BUY", 100, 99, qty, 5, 7.5)["net"])
        self.assertAlmostEqual(t["mae_r"], 1.0)

    def test_gap_through_stop_fills_at_the_open(self):
        t = self.sim([(100, 100.4, 99.6, 100.1), (98.5, 98.9, 98.2, 98.6)], stop=99.0)[0]
        self.assertEqual((t["reason"], t["exit"]), ("stop", 98.5))

    def test_time_exit_at_1510_open(self):
        t = self.sim([(100, 100.6, 99.6, 100.3)], stop=99.0)[0]
        self.assertEqual((t["reason"], t["exit_t"], t["exit"]), ("time", "15:10", 100.3))

    def test_breakeven_moves_from_the_next_bar(self):
        tail = [(100, 101.2, 99.9, 101.0), (101.0, 101.1, 99.8, 99.9)]
        t = self.sim(tail, stop=99.0, exit_name="target_3R_breakeven")[0]
        self.assertEqual((t["reason"], t["exit"]), ("stop", 100.0))
        # the same first bar alone does not move the stop within itself
        t = self.sim([(100, 101.2, 98.9, 101.0)], stop=99.0, exit_name="target_3R_breakeven")[0]
        self.assertEqual((t["reason"], t["exit"]), ("stop", 99.0))

    def test_close_stop_is_widened_and_wide_stop_skipped(self):
        t = self.sim([(100, 100.2, 99.8, 100)], stop=99.95)[0]
        self.assertAlmostEqual(t["risk"], floor(100, 1.0))
        self.assertEqual(self.sim([(100, 100.2, 99.8, 100)], stop=97.0), [])

    def test_stop_on_the_wrong_side_is_skipped(self):
        self.assertEqual(self.sim([(100, 100.2, 99.8, 100)], stop=100.5), [])

    def test_short_mirror(self):
        t = self.sim([(100, 100.5, 99.5, 99.8), (99.8, 99.9, 97.7, 97.8)], stop=101.0, side=-1)[0]
        self.assertEqual((t["reason"], t["exit"]), ("target", 98.0))
        self.assertAlmostEqual(t["gross_r"], 2.0)

    def test_one_position_and_two_a_day(self):
        base = base_of(quiet_day(D0))
        sig = [bt.Signal(0, ENTRY + k, 99.0, 1.0) for k in (0, 1, 30, 40, 50)]
        tr = bt.simulate(base, sig, 1, "hold_to_close")
        self.assertEqual(len(tr), 1)    # held to the close: nothing else can enter that day
        day = day_with(D0, 7, [(100, 100, 98.5, 99)])                  # first trade stops at 09:50, then 99
        day[37] = Bar(day[37].t, 99, 99, 97.5, 99, 1000)                # second trade stops at 12:20
        sig = [bt.Signal(0, ENTRY, 99.0, 1.0), bt.Signal(0, ENTRY + 1, 99.0, 1.0),
               bt.Signal(0, ENTRY + 30, 98.0, 1.0), bt.Signal(0, ENTRY + 40, 98.0, 1.0)]
        tr = bt.simulate(base_of(day), sig, 1, "target_2R")
        self.assertEqual([(t["entry_t"], t["reason"]) for t in tr], [("09:45", "stop"), ("12:15", "stop")])

    def test_metrics(self):
        tr = [{"day": 0, "date": "2025-01-02", "net": 300.0, "net_pct": 0.3, "net_r": 1.0, "mfe_r": 1, "mae_r": 0, "reason": "target"},
              {"day": 1, "date": "2025-01-03", "net": -100.0, "net_pct": -0.1, "net_r": -0.5, "mfe_r": 0, "mae_r": 1, "reason": "stop"},
              {"day": 2, "date": "2026-01-02", "net": -100.0, "net_pct": -0.1, "net_r": -0.5, "mfe_r": 0, "mae_r": 1, "reason": "stop"}]
        m = bt.metrics(tr)
        self.assertEqual((m["n"], m["max_losing_streak"], m["positive_years"], m["years"]), (3, 2, 1, 2))
        self.assertAlmostEqual(m["profit_factor"], 1.5)
        self.assertAlmostEqual(m["max_drawdown"], 200.0)
        self.assertAlmostEqual(m["expectancy"], 33.33)
        self.assertAlmostEqual(m["win_rate"], 33.3)


def random_sessions(days=22, seed=5):
    rnd = random.Random(seed)
    out, px = {}, 500.0
    d = dt.date(2025, 1, 1)
    while len(out) < days:
        d += dt.timedelta(days=1)
        if d.weekday() >= 5:
            continue
        t0 = dt.datetime.combine(d, dt.time(9, 15))
        bars = []
        px *= 1 + rnd.gauss(0, 0.006)
        for k in range(75):
            o = px
            px *= 1 + rnd.gauss(0, 0.0025)
            bars.append(Bar(t0 + dt.timedelta(minutes=5 * k), o, max(o, px) * (1 + rnd.random() * 0.001),
                            min(o, px) * (1 - rnd.random() * 0.001), px, rnd.randint(500, 3000)))
        out[d] = bars
    return out


class NoLookAhead(unittest.TestCase):
    def test_every_strategy_signals_the_same_without_later_bars(self):
        sess = random_sessions()
        days = sorted(sess)
        events = {d: {"results"} for d in days[::3]}
        full = bt.Base(sess, events)
        cut_day, keep = days[-1], 42
        part_sess = dict(sess)
        part_sess[cut_day] = sess[cut_day][:keep]
        part = bt.Base(part_sess, events)
        cut = full.start[-1] + keep
        fired = 0
        for tf in S.TIMEFRAMES:
            ff, pf = bt.Frame(full, tf), bt.Frame(part, tf)
            for name, (_, fn, grid) in S.STRATEGIES.items():
                for params in grid:
                    for side in S.SIDES:
                        a = [s for s in bt.signals(ff, fn, params, side) if s.entry5 < cut]
                        b = [s for s in bt.signals(pf, fn, params, side) if s.entry5 < cut]
                        self.assertEqual(a, b, (name, params, tf, side))
                        fired += len(a)
        self.assertGreater(fired, 500)

    def test_every_strategy_fires_somewhere(self):
        sess = random_sessions(days=40, seed=11)
        days = sorted(sess)
        base = bt.Base(sess, {d: {"results"} for d in days[::2]})
        frames = {tf: bt.Frame(base, tf) for tf in S.TIMEFRAMES}
        silent = []
        for name, (_, fn, grid) in S.STRATEGIES.items():
            if not any(bt.signals(frames[tf], fn, p, side) for p in grid for tf in S.TIMEFRAMES for side in S.SIDES):
                silent.append(name)
        self.assertEqual(silent, [])

    def test_grid_size(self):
        self.assertEqual(len(S.STRATEGIES), 17)
        self.assertTrue(all(len(g) == 4 for _, _, g in S.STRATEGIES.values()))
        self.assertEqual(sum(1 for _ in S.configs()), 17 * 4 * 3 * 2)


if __name__ == "__main__":
    unittest.main()
