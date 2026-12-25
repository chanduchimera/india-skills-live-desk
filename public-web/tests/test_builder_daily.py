import datetime as dt
import tempfile
import unittest
from pathlib import Path

from builder import daily
from builder.daily import DayBar
from intraday import costs


def d(s):
    return dt.date.fromisoformat(s)


class DeliveryCosts(unittest.TestCase):
    def test_one_lakh_round_trip_by_hand(self):
        c = costs.delivery_charges(100_000, 100_000)
        self.assertEqual(c["brokerage"], 0)
        self.assertEqual(c["stt"], 200.0)            # 0.1 % of 2 lakh turnover
        self.assertEqual(c["exchange"], 6.14)        # 0.00307 %
        self.assertEqual(c["sebi"], 0.2)             # Rs 10 a crore
        self.assertEqual(c["stamp"], 15.0)           # 0.015 % of the buy
        self.assertEqual(c["gst"], 1.14)             # 18 % of (6.14 + 0.2)
        self.assertEqual(c["dp"], 15.34)
        self.assertAlmostEqual(c["total"], 237.82, places=2)
        self.assertEqual(c["version"], costs.DELIVERY_RATES["version"])

    def test_no_dp_without_a_sell(self):
        self.assertEqual(costs.delivery_charges(100_000, 0)["dp"], 0)

    def test_round_trip_and_slippage(self):
        r = costs.delivery_round_trip(100.0, 110.0, 1000, 5, 5)
        self.assertEqual(r["gross"], 10_000.0)
        self.assertAlmostEqual(r["entry_fill"], 100.05)
        self.assertAlmostEqual(r["exit_fill"], 109.945)
        self.assertAlmostEqual(r["slippage"], 105.0, places=2)
        self.assertAlmostEqual(r["net"], 10_000 - 105 - r["charges"], places=1)

    def test_daily_slippage_tiers(self):
        self.assertEqual(costs.daily_slippage_bps(5e9), 3.0)
        self.assertEqual(costs.daily_slippage_bps(1e9), 5.0)
        self.assertEqual(costs.daily_slippage_bps(None), 10.0)
        self.assertEqual(costs.daily_slippage_bps(5e9, stop=True), 4.5)
        self.assertEqual(costs.daily_slippage_bps(5e9, mult=2), 6.0)


class DailyStore(unittest.TestCase):
    def test_chunks_cover_range_without_overlap(self):
        ch = daily.chunks(d("2010-01-01"), d("2026-12-24"))
        self.assertEqual(ch[0], (d("2010-01-01"), d("2014-12-31")))
        self.assertEqual(ch[-1][1], d("2026-12-24"))
        for (a, b), (c, _) in zip(ch, ch[1:]):
            self.assertEqual(c, b + dt.timedelta(days=1))

    def test_parse_sorts_and_dedups(self):
        rows = [["2024-01-03T00:00:00+05:30", 2, 3, 1, 2.5, 10, 0], ["2024-01-02T00:00:00+05:30", 1, 2, 1, 1.5, 5, 0],
                ["2024-01-03T00:00:00+05:30", 2, 3, 1, 2.6, 11, 0]]
        b = daily.parse(rows)
        self.assertEqual([x.d for x in b], [d("2024-01-02"), d("2024-01-03")])
        self.assertEqual(b[1].c, 2.6)

    def test_write_load_round_trip(self):
        bars = [DayBar(d("2024-01-02"), 1, 2, 0.5, 1.5, 100), DayBar(d("2024-01-03"), 1.5, 2.5, 1, 2, 200)]
        with tempfile.TemporaryDirectory() as tmp:
            daily.write("X", bars, Path(tmp))
            self.assertEqual(daily.load("X", Path(tmp)), bars)
            self.assertEqual(daily.load("X", Path(tmp), start=d("2024-01-03")), bars[1:])

    def test_weekly(self):
        bars = [DayBar(d("2024-01-01"), 10, 12, 9, 11, 1), DayBar(d("2024-01-05"), 11, 15, 10, 14, 2),
                DayBar(d("2024-01-08"), 14, 14, 13, 13, 3)]
        w = daily.weekly(bars)
        self.assertEqual(w[0], DayBar(d("2024-01-05"), 10, 15, 9, 14, 3))
        self.assertEqual(w[1], bars[2])

    def test_last_complete_day(self):
        self.assertEqual(daily.last_complete_day(dt.datetime(2026, 12, 24, 15, 0)), d("2026-12-23"))
        self.assertEqual(daily.last_complete_day(dt.datetime(2026, 12, 24, 16, 0)), d("2026-12-24"))


class Quality(unittest.TestCase):
    ref = {d("2024-01-01"), d("2024-01-02"), d("2024-01-03"), d("2024-01-04")}

    def test_flags_missing_bad_zero_and_jumps(self):
        bars = [DayBar(d("2024-01-01"), 100, 101, 99, 100, 10), DayBar(d("2024-01-03"), 130, 131, 129, 130, 0),
                DayBar(d("2024-01-04"), 130, 129, 131, 130, 10)]
        q = daily.quality("X", bars, self.ref)
        self.assertEqual(q["missing"], ["2024-01-02"])
        self.assertEqual(q["zero_volume_days"], 1)
        self.assertEqual(q["bad_ohlc"], 1)
        self.assertEqual(q["jumps_over_20pct"], ["2024-01-03"])

    def test_index_volume_ignored(self):
        bars = [DayBar(x, 1, 1, 1, 1, 0) for x in sorted(self.ref)]
        q = daily.quality("NIFTY50", bars, self.ref, index=True)
        self.assertEqual(q["zero_volume_days"], 0)
        self.assertTrue(q["ok"])

    days = [d("2024-01-01") + dt.timedelta(days=i) for i in range(40)]

    def test_adjustment_check_agrees(self):
        bars = [DayBar(x, 100, 100, 100, 100.0, 1) for x in self.days]
        r = daily.adjustment_check(bars, {x: 100.0 for x in self.days})
        self.assertEqual((r["steps"], r["spikes"], r["median_gap_pct"]), ([], 0, 0))

    def test_step_in_the_other_source(self):
        bars = [DayBar(x, 100, 100, 100, 100.0, 1) for x in self.days]
        other = {x: (200.0 if i < 20 else 100.0) for i, x in enumerate(self.days)}   # other source unadjusted
        r = daily.adjustment_check(bars, other)
        self.assertEqual(len(r["steps"]), 1)
        self.assertEqual((r["steps"][0]["day"], r["steps"][0]["factor"], r["steps"][0]["in"]),
                         (self.days[20].isoformat(), 2.0, "other"))
        self.assertEqual(r["upstox_steps"], [])

    def test_step_in_upstox_is_an_event(self):
        bars = [DayBar(x, 1, 1, 1, (100.0 if i < 20 else 40.0), 1) for i, x in enumerate(self.days)]  # demerger
        r = daily.adjustment_check(bars, {x: 40.0 for x in self.days})
        self.assertEqual(r["upstox_steps"], [self.days[20].isoformat()])

    def test_one_day_bad_print_is_a_spike(self):
        bars = [DayBar(x, 1, 1, 1, 100.0, 1) for x in self.days]
        other = {x: (110.0 if i == 10 else 100.0) for i, x in enumerate(self.days)}
        r = daily.adjustment_check(bars, other)
        self.assertEqual((r["steps"], r["spikes"]), ([], 1))

    def test_trim_sparse_drops_pre_listing_rows(self):
        bars = [DayBar(d("2017-12-04"), 1, 1, 1, 1, 0), DayBar(d("2018-01-01"), 1, 1, 1, 1, 0),
                DayBar(d("2020-10-12"), 2, 2, 2, 2, 5), DayBar(d("2020-10-13"), 2, 2, 2, 2, 5)]
        self.assertEqual(daily.trim_sparse(bars), bars[2:])
        self.assertEqual(daily.trim_sparse(bars[2:]), bars[2:])

    def test_reference_days_skip_vendor_special_sessions(self):
        days = [d("2024-01-01"), d("2024-01-02"), d("2024-01-06")]          # 6 Jan: Saturday special session
        bar = lambda x: DayBar(x, 1, 1, 1, 1, 1)
        all_bars = {"NIFTY50": [bar(x) for x in days], "A": [bar(x) for x in days],
                    "B": [bar(x) for x in days[:2]], "C": [bar(x) for x in days[:2]]}
        normal, special = daily.reference_days(all_bars)
        self.assertEqual(normal, set(days[:2]))
        self.assertEqual(special, [days[2]])

    def test_split_events(self):
        noisy = ["2016-01-07", "2016-01-15", "2016-02-05", "2016-03-01"]
        ev, bad = daily.split_events(["2019-12-20"] + noisy, ["2016-02-01", "2025-04-07"])
        self.assertEqual(ev, ["2019-12-20", "2025-04-07"])
        self.assertEqual(bad, [["2016-01-07", "2016-03-01"]])

    def test_adjustment_check_needs_overlap(self):
        self.assertFalse(daily.adjustment_check([DayBar(d("2024-01-01"), 1, 1, 1, 1, 1)], {})["checked"])


if __name__ == "__main__":
    unittest.main()
