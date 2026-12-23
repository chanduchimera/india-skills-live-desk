import datetime as dt
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from intraday import costs, indicators as ind  # noqa: E402
from intraday.bars import Bar, by_day, resample  # noqa: E402


def day_bars(day, closes, vol=1000.0, step=5):
    """5-minute bars from 09:15 with o = previous close, h/l 0.5 around the body."""
    out, prev = [], closes[0]
    for k, c in enumerate(closes):
        t = dt.datetime.combine(day, dt.time(9, 15)) + dt.timedelta(minutes=step * k)
        out.append(Bar(t, prev, max(prev, c) + 0.5, min(prev, c) - 0.5, c, vol))
        prev = c
    return out


def random_walk(n_days=30, seed=7):
    rnd = random.Random(seed)
    bars, px, day = [], 1000.0, dt.date(2026, 1, 5)
    while n_days:
        if day.weekday() < 5:
            closes = []
            for _ in range(75):
                px *= 1 + rnd.gauss(0, 0.002)
                closes.append(round(px, 2))
            bars += day_bars(day, closes, vol=rnd.randint(500, 5000))
            n_days -= 1
        day += dt.timedelta(days=1)
    return bars


class Costs(unittest.TestCase):
    def test_one_lakh_round_trip_by_hand(self):
        # brokerage 20 + 20, STT 25, exchange 5.94, SEBI 0.20, stamp 3, GST 18 % of 46.14 = 8.3052
        c = costs.charges(100000, 100000)
        self.assertEqual(c["brokerage"], 40.0)
        self.assertEqual(c["stt"], 25.0)
        self.assertEqual(c["stamp"], 3.0)
        self.assertEqual(c["total"], 82.45)

    def test_small_order_brokerage_is_three_bps(self):
        self.assertEqual(costs.charges(10000, 10000)["brokerage"], 6.0)

    def test_short_pays_stt_on_the_entry_sell(self):
        r = costs.round_trip("SELL", 1000, 990, 100)
        self.assertEqual(r["gross"], 1000.0)
        c = costs.charges(99000, 100000)
        self.assertEqual(r["charges"], c["total"])
        self.assertAlmostEqual(r["net"], 1000 - c["total"], places=2)

    def test_slippage_moves_both_fills_against_the_trader(self):
        r = costs.round_trip("BUY", 1000, 1010, 100, 2, 2)
        self.assertAlmostEqual(r["entry_fill"], 1000.2)
        self.assertAlmostEqual(r["exit_fill"], 1009.798)
        self.assertAlmostEqual(r["slippage"], 40.2, places=2)
        s = costs.round_trip("SELL", 1000, 990, 100, 2, 2)
        self.assertAlmostEqual(s["entry_fill"], 999.8)
        self.assertAlmostEqual(s["exit_fill"], 990.198)

    def test_slippage_tiers_open_and_stops(self):
        self.assertEqual(costs.slippage_bps(5e7), 2.0)
        self.assertEqual(costs.slippage_bps(1e7), 3.0)
        self.assertEqual(costs.slippage_bps(None), 5.0)
        self.assertEqual(costs.slippage_bps(5e7, minute=5), 3.0)
        self.assertEqual(costs.slippage_bps(5e7, minute=5, stop=True), 4.5)

    def test_hurdle_for_a_liquid_name_is_about_eight_bps_plus_slippage(self):
        pct = costs.cost_pct(1000, 5e7)
        self.assertGreater(pct, 0.11)
        self.assertLess(pct, 0.14)
        self.assertEqual(costs.quantity(1500), 66)


class Indicators(unittest.TestCase):
    def test_rsi_on_the_stockcharts_closes(self):
        # 14 changes: gains sum 3.34, losses 1.40 -> RSI 70.46; next change -0.28 -> Wilder averages
        # 3.34 * 13 / 196 and (1.40 * 13 / 14 + 0.28) / 14 -> 66.25
        closes = [44.34, 44.09, 44.15, 43.61, 44.33, 44.83, 45.10, 45.42, 45.84, 46.08, 45.89, 46.03, 45.61,
                  46.28, 46.28, 46.00]
        r = ind.rsi(closes, 14)
        self.assertIsNone(r[13])
        self.assertAlmostEqual(r[14], 100 - 100 / (1 + 3.34 / 1.40), places=9)
        ag, al = 3.34 / 14 * 13 / 14, (1.40 / 14 * 13 + 0.28) / 14
        self.assertAlmostEqual(r[15], 100 - 100 / (1 + ag / al), places=9)
        self.assertAlmostEqual(r[15], 66.25, delta=0.01)

    def test_sma_ema_seed(self):
        self.assertEqual(ind.sma([1, 2, 3, 4], 2), [None, 1.5, 2.5, 3.5])
        e = ind.ema([1, 2, 3, 4, 5], 3)
        self.assertEqual(e[:2], [None, None])
        self.assertEqual(e[2], 2.0)
        self.assertAlmostEqual(e[3], 3.0)
        self.assertAlmostEqual(e[4], 4.0)

    def test_atr_on_constant_range(self):
        bars = [Bar(dt.datetime(2026, 1, 5, 9, 15) + dt.timedelta(minutes=5 * i), 100, 101, 99, 100) for i in range(20)]
        a = ind.atr(bars, 14)
        self.assertIsNone(a[12])
        self.assertEqual(a[13], 2.0)
        self.assertEqual(a[19], 2.0)

    def test_adx_high_in_a_steady_trend(self):
        bars = day_bars(dt.date(2026, 1, 5), [100 + i for i in range(60)])
        a, p, m = ind.adx(bars, 14)
        self.assertIsNone(a[26])
        self.assertIsNotNone(a[27])
        self.assertGreater(a[-1], 90)
        self.assertGreater(p[-1], m[-1])

    def test_supertrend_flips_with_the_trend(self):
        bars = day_bars(dt.date(2026, 1, 5), [100 + i for i in range(30)] + [129 - 2 * i for i in range(30)])
        _, d = ind.supertrend(bars, 10, 3)
        self.assertEqual(d[25], 1)
        self.assertEqual(d[-1], -1)

    def test_bollinger_flat_series_has_zero_width(self):
        mid, up, lo, w = ind.bollinger([10.0] * 25, 20)
        self.assertEqual((mid[-1], up[-1], lo[-1], w[-1]), (10.0, 10.0, 10.0, 0.0))

    def test_vwap_resets_each_day_and_skips_zero_volume(self):
        d1 = day_bars(dt.date(2026, 1, 5), [100, 102])
        d2 = day_bars(dt.date(2026, 1, 6), [200])
        v = ind.session_vwap(d1 + d2)
        tp = [(b.h + b.l + b.c) / 3 for b in d1 + d2]
        self.assertAlmostEqual(v[1], (tp[0] + tp[1]) / 2)
        self.assertAlmostEqual(v[2], tp[2])
        self.assertEqual(ind.session_vwap(day_bars(dt.date(2026, 1, 5), [1, 2], vol=0)), [None, None])

    def test_pivots_and_cpr(self):
        p = ind.pivots(110, 90, 100)
        self.assertEqual(p["pivot"], 100)
        self.assertEqual((p["bc"], p["tc"]), (100, 100))
        self.assertEqual((p["r1"], p["s1"], p["r2"], p["s2"], p["r3"], p["s3"]), (110, 90, 120, 80, 130, 70))

    def test_opening_range_is_three_five_minute_bars(self):
        bars = day_bars(dt.date(2026, 1, 5), [100, 101, 99, 120, 80])
        self.assertEqual(ind.opening_range(bars, 15), (101.5, 98.5))
        self.assertIsNone(ind.opening_range(bars[:2], 15))

    def test_relative_volume_needs_history_and_excludes_today(self):
        bars = []
        for k in range(12):
            bars += day_bars(dt.date(2026, 1, 1) + dt.timedelta(days=k), [100, 101], vol=100 if k < 11 else 300)
        rv = ind.relative_volume(bars, days=20, min_days=10)
        self.assertIsNone(rv[2 * 9])
        self.assertEqual(rv[2 * 10], 1.0)
        self.assertEqual(rv[2 * 11], 3.0)

    def test_no_look_ahead(self):
        bars = random_walk(20)
        closes = [b.c for b in bars]
        cut = 900
        full = {
            "rsi": ind.rsi(closes), "ema": ind.ema(closes, 20), "atr": ind.atr(bars), "adx": ind.adx(bars)[0],
            "macd": ind.macd(closes)[2], "bb": ind.bollinger(closes)[3], "st": ind.supertrend(bars)[0],
            "vwap": ind.session_vwap(bars), "rv": ind.relative_volume(bars, 5, 3),
        }
        part = {
            "rsi": ind.rsi(closes[:cut]), "ema": ind.ema(closes[:cut], 20), "atr": ind.atr(bars[:cut]),
            "adx": ind.adx(bars[:cut])[0], "macd": ind.macd(closes[:cut])[2], "bb": ind.bollinger(closes[:cut])[3],
            "st": ind.supertrend(bars[:cut])[0], "vwap": ind.session_vwap(bars[:cut]),
            "rv": ind.relative_volume(bars[:cut], 5, 3),
        }
        for k in full:
            self.assertEqual(full[k][:cut], part[k], k)


class Bars(unittest.TestCase):
    def test_resample_anchors_at_open_and_drops_after_close(self):
        bars = day_bars(dt.date(2026, 1, 5), [100 + i for i in range(75)])
        late = Bar(dt.datetime(2026, 1, 5, 15, 35), 1, 1, 1, 1, 1)
        self.assertEqual(len(by_day(bars + [late])[dt.date(2026, 1, 5)]), 75)
        r15 = resample(bars + [late], 15)
        self.assertEqual(len(r15), 25)
        self.assertEqual(r15[1].t, dt.datetime(2026, 1, 5, 9, 30))
        self.assertEqual((r15[0].o, r15[0].c, r15[0].v), (bars[0].o, bars[2].c, 3000.0))
        self.assertEqual(max(b.h for b in bars[:3]), r15[0].h)
        r30 = resample(bars, 30)
        self.assertEqual((len(r30), r30[-1].t.time()), (13, dt.time(15, 15)))


if __name__ == "__main__":
    unittest.main()
