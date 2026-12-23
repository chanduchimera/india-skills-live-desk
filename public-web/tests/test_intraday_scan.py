import datetime as dt
import os
import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from intraday import store, suitability, universe  # noqa: E402
from intraday.bars import Bar  # noqa: E402


def sessions(start, n):
    d, out = start, []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def make_day(day, open_px, drift, vol, rnd, noise=0.002):
    bars, px = [], open_px
    for k in range(75):
        t = dt.datetime.combine(day, dt.time(9, 15)) + dt.timedelta(minutes=5 * k)
        o = px
        px = px * (1 + drift / 75 + rnd.gauss(0, noise))
        bars.append(Bar(t, round(o, 2), round(max(o, px) * 1.001, 2), round(min(o, px) * 0.999, 2), round(px, 2), vol))
    return bars


def write_symbol(root, sym, days, open_px, drift, vol, seed, gap_last=0.0):
    rnd = random.Random(seed)
    by_month = {}
    px = open_px
    for i, d in enumerate(days):
        if i == len(days) - 1 and gap_last:
            px *= 1 + gap_last
        rows = make_day(d, px, drift, vol, rnd)
        px = rows[-1].c
        by_month.setdefault((d.year, d.month), []).extend(rows)
    for (y, m), rows in by_month.items():
        store.write_month(sym, y, m, rows, root)


class Store(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())

    def tearDown(self):
        shutil.rmtree(self.root, ignore_errors=True)

    def test_parse_candles_newest_first_with_duplicates(self):
        rows = [["2026-12-22T09:20:00+05:30", 2, 3, 1, 2.5, 10, 0], ["2026-12-22T09:15:00+05:30", 1, 2, 0.5, 2, 5, 0],
                ["2026-12-22T09:20:00+05:30", 2, 3, 1, 2.6, 11, 0]]
        b = store.parse_candles(rows)
        self.assertEqual([x.t.minute for x in b], [15, 20])
        self.assertEqual(b[1].c, 2.6)

    def test_roundtrip_load_drops_auction_bars_and_after_close(self):
        rows = [Bar(dt.datetime(2026, 9, 1, 15, 10), 10, 11, 9, 10.5, 100),
                Bar(dt.datetime(2026, 9, 1, 15, 15), 10.5, 10.5, 10.5, 10.5, 0),
                Bar(dt.datetime(2026, 9, 1, 15, 35), 10.5, 10.5, 10.5, 10.5, 9)]
        store.write_month("ABC", 2026, 9, rows, self.root)
        self.assertEqual(store.read_month("ABC", 2026, 9, self.root), rows)
        self.assertEqual(len(store.load("ABC", dt.date(2026, 9, 1), dt.date(2026, 9, 30), self.root)), 1)
        self.assertEqual(len(store.load("ABC", dt.date(2026, 9, 1), dt.date(2026, 9, 30), self.root,
                                        drop_untradable=False)), 2)

    def test_listed_isin_kept_while_upstox_has_it(self):
        self.assertEqual(universe.resolve("NSE_EQ|A1", ["NSE_EQ|A8", "NSE_EQ|A1"]), "NSE_EQ|A1")
        self.assertEqual(universe.resolve("NSE_EQ|OLD", ["NSE_EQ|NEW"]), "NSE_EQ|NEW")
        self.assertEqual(universe.resolve("NSE_EQ|A1", None), "NSE_EQ|A1")
        self.assertEqual(len(universe.stocks()), 100)

    def test_listed_isin_kept_while_upstox_has_it(self):
        self.assertEqual(universe.resolve("NSE_EQ|A1", ["NSE_EQ|A8", "NSE_EQ|A1"]), "NSE_EQ|A1")
        self.assertEqual(universe.resolve("NSE_EQ|OLD", ["NSE_EQ|NEW"]), "NSE_EQ|NEW")
        self.assertEqual(universe.resolve("NSE_EQ|A1", None), "NSE_EQ|A1")
        self.assertEqual(len(universe.stocks()), 100)

    def test_months_cross_year(self):
        self.assertEqual(store.months((2025, 11), (2026, 2)), [(2025, 11), (2025, 12), (2026, 1), (2026, 2)])

    def test_quality_counts_missing_only_after_listing_and_skips_special_days(self):
        days = sessions(dt.date(2026, 6, 1), 30)
        write_symbol(self.root, "NIFTY50", days, 20000, 0, 0, 1)
        write_symbol(self.root, "NEWCO", days[10:], 100, 0, 1000, 2)
        q = store.quality("NEWCO", self.root, set(days), set())
        self.assertEqual((q["missing_count"], q["sessions"], q["ok"]), (0, 20, True))
        q = store.quality("NEWCO", self.root, set(days) | {dt.date(2026, 7, 20)}, set())
        self.assertEqual(q["missing_count"], 1)
        q = store.quality("NEWCO", self.root, set(days), {days[12]})
        self.assertEqual(q["sessions"], 19)


class Scan(unittest.TestCase):
    """A fake two-stock universe over 80 sessions: TREND trends up, DEAD barely moves, SHOCK gapped 15 %."""

    @classmethod
    def setUpClass(cls):
        cls.root = Path(tempfile.mkdtemp())
        cls.days = sessions(dt.date(2026, 5, 4), 80)
        write_symbol(cls.root, "NIFTY50", cls.days, 20000, 0.0, 0, 10)
        write_symbol(cls.root, "TREND", cls.days, 1000, 0.006, 20000, 11)
        write_symbol(cls.root, "CHOPPY", cls.days, 1000, 0.0, 20000, 12)
        write_symbol(cls.root, "THIN", cls.days, 1000, 0.003, 50, 13)
        write_symbol(cls.root, "SHOCK", cls.days, 1000, 0.002, 20000, 14, gap_last=0.15)
        cls._stocks = universe.stocks
        universe.stocks = lambda path=None: [
            {"symbol": s, "name": s, "industry": "Test", "isin": "", "key": "", "sector_index": "NIFTY100"}
            for s in ("TREND", "CHOPPY", "THIN", "SHOCK", "MISSING")]

    @classmethod
    def tearDownClass(cls):
        universe.stocks = cls._stocks
        shutil.rmtree(cls.root, ignore_errors=True)

    def run_scan(self, asof):
        return suitability.scan(asof, self.root)

    def test_exclusions_have_reasons(self):
        r = self.run_scan(self.days[-1] + dt.timedelta(days=1))
        ex = {x["symbol"]: x["reasons"] for x in r["excluded"]}
        self.assertIn("THIN", ex)
        self.assertTrue(any("thin" in s for s in ex["THIN"]))
        self.assertTrue(any("event shock" in s for s in ex["SHOCK"]))
        self.assertTrue(any("sessions of history" in s for s in ex["MISSING"]))
        self.assertEqual(r["universe"], 5)

    def test_trending_stock_ranks_first_with_long_bias(self):
        r = self.run_scan(self.days[-1] + dt.timedelta(days=1))
        self.assertEqual(r["top"][0], "TREND")
        top = r["rows"][0]
        self.assertEqual((top["rank"], top["bias"], top["m"]["trend"]), (1, "LONG", "up"))
        self.assertGreater(top["m"]["rs20"], 0)
        for row in r["rows"]:
            self.assertTrue(0 <= row["score"] <= 100)

    def test_no_look_ahead_and_reproducible(self):
        asof = self.days[70]
        a, b = self.run_scan(asof), self.run_scan(asof)
        self.assertEqual(a["data_through"], self.days[69].isoformat())
        strip = lambda r: [(x["symbol"], x["score"], x["m"]) for x in r["rows"]]  # noqa: E731
        self.assertEqual(strip(a), strip(b))
        self.assertNotIn("SHOCK", {x["symbol"] for x in a["excluded"]})


if __name__ == "__main__":
    unittest.main()
