import datetime as dt
import os
import random
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from intraday import catalysts, indicators as ind, patterns, profile, stats  # noqa: E402
from intraday.bars import Bar  # noqa: E402

DAY = dt.date(2026, 3, 2)


def bars_from(ohlc, day=DAY, vol=1000):
    t0 = dt.datetime.combine(day, dt.time(9, 15))
    return [Bar(t0 + dt.timedelta(minutes=5 * k), o, h, l, c, vol) for k, (o, h, l, c) in enumerate(ohlc)]


def flat_then(n_flat, tail, px=100.0):
    """n_flat quiet bars around px, then the given (o, h, l, c) bars."""
    return bars_from([(px, px + 0.2, px - 0.2, px)] * n_flat + tail)


def ctx_for(day, pdh=103.0, pdl=97.0, atr=2.0):
    lv = ind.pivots(pdh, pdl, 100.0)
    return patterns.Ctx(pdh, pdl, 100.0, lv["r1"], lv["s1"], atr, ind.session_vwap(day))


class Stats(unittest.TestCase):
    def test_clustered_mean_by_hand(self):
        r = stats.clustered_mean([[1.0, 3.0], [2.0], [-1.0, 0.0, 1.0]], z=1.0)
        self.assertEqual((r["n"], r["days"]), (6, 3))
        self.assertAlmostEqual(r["mean"], 1.0)
        # cluster sums 4, 2, 0 minus mean * counts 2, 1, 3 -> residuals 2, 1, -3; CR1 se = sqrt(1.5 * 14) / 6
        self.assertAlmostEqual(r["se"], (1.5 * 14) ** 0.5 / 6)
        self.assertAlmostEqual(r["hit"], 4 / 6)

    def test_bonferroni_widens(self):
        self.assertAlmostEqual(stats.z_for(0.90, 1), 1.6449, places=3)
        self.assertGreater(stats.z_for(0.90, 24), 2.8)

    def test_r2_two_perfect_and_residual_corr(self):
        x1 = [float(i) for i in range(20)]
        x2 = [float((i * 7) % 5) for i in range(20)]
        y = [2 * a - 3 * b + 1 for a, b in zip(x1, x2)]
        self.assertAlmostEqual(stats.r2_two(y, x1, x2), 1.0)
        self.assertAlmostEqual(stats.corr(x1, [2 * v for v in x1]), 1.0)


class Patterns(unittest.TestCase):
    def test_orb_long_fires_on_the_first_close_above_the_range(self):
        day = flat_then(5, [(100, 101, 99.9, 100.9), (100.9, 101.2, 100.5, 101.0)] + [(101, 101.2, 100.8, 101)] * 10)
        ev = [e for e in patterns.detect(day, ctx_for(day)) if e.name == "orb"]
        self.assertEqual(ev, [patterns.Event(5, 1, "orb")])

    def test_nothing_before_0930_or_after_1425(self):
        early = bars_from([(100, 100.2, 99.8, 100)] * 3 + [(100, 102, 100, 101.9)] + [(101.9, 102, 101.8, 101.9)] * 5)
        self.assertEqual([e for e in patterns.detect(early, ctx_for(early)) if e.i < 3], [])
        for e in patterns.detect(early, ctx_for(early)):
            m = (early[e.i].t.hour * 60 + early[e.i].t.minute) - 555
            self.assertTrue(15 <= m <= 310)

    def test_false_breakout_reverses_within_three_bars(self):
        day = flat_then(5, [(100, 100.9, 99.9, 100.8), (100.8, 100.9, 99.5, 99.6)] + [(99.6, 99.8, 99.4, 99.6)] * 8)
        ev = patterns.detect(day, ctx_for(day))
        self.assertIn(patterns.Event(5, 1, "orb"), ev)
        self.assertIn(patterns.Event(6, -1, "false_break"), ev)

    def test_inside_bar_breakout(self):
        tail = [(100, 101, 99, 100.5), (100.5, 100.8, 99.5, 100.2), (100.2, 101.5, 100.1, 101.3)] + [(101.3, 101.4, 101.2, 101.3)] * 6
        day = flat_then(6, tail)
        ev = [e for e in patterns.detect(day, ctx_for(day, pdh=110, pdl=90)) if e.name == "inside_bar"]
        self.assertEqual(ev, [patterns.Event(8, 1, "inside_bar")])

    def test_vwap_reclaim_after_six_closes_below(self):
        down = [(100 - k * 0.3, 100.1 - k * 0.3, 99.6 - k * 0.3, 99.7 - k * 0.3) for k in range(10)]
        up = [(97.0, 99.9, 96.9, 99.8), (99.8, 100, 99.7, 99.9)]
        day = bars_from(down + up)
        ev = [e for e in patterns.detect(day, ctx_for(day, pdh=110, pdl=90)) if e.name == "vwap_reclaim"]
        self.assertTrue(ev and ev[0] == patterns.Event(10, 1, "vwap_reclaim"))

    def test_detect_never_uses_later_bars(self):
        rnd = random.Random(3)
        px, ohlc = 100.0, []
        for _ in range(75):
            o = px
            px *= 1 + rnd.gauss(0, 0.003)
            ohlc.append((o, max(o, px) + rnd.random() * 0.2, min(o, px) - rnd.random() * 0.2, px))
        day = bars_from(ohlc)
        full = patterns.detect(day, ctx_for(day))
        self.assertTrue(full)
        for k in (20, 40, 60):
            part = patterns.detect(day[:k + 1], ctx_for(day[:k + 1]))
            self.assertEqual([e for e in full if e.i < k], [e for e in part if e.i < k], k)

    def test_flat_index(self):
        day = bars_from([(1, 1, 1, 1)] * 75)
        self.assertEqual(day[patterns.flat_index(day, dt.time(15, 10))].t.time(), dt.time(15, 10))


class Catalysts(unittest.TestCase):
    def test_reaction_session(self):
        s = [dt.date(2026, 3, 2), dt.date(2026, 3, 3), dt.date(2026, 3, 5)]
        self.assertEqual(catalysts.reaction_session(dt.datetime(2026, 3, 2, 11, 0), s), s[0])
        self.assertEqual(catalysts.reaction_session(dt.datetime(2026, 3, 2, 7, 0), s), s[0])
        self.assertEqual(catalysts.reaction_session(dt.datetime(2026, 3, 2, 19, 20), s), s[1])
        self.assertEqual(catalysts.reaction_session(dt.datetime(2026, 3, 3, 16, 0), s), s[2])
        self.assertEqual(catalysts.reaction_session(dt.datetime(2026, 3, 4, 10, 0), s), s[2])
        self.assertIsNone(catalysts.reaction_session(dt.datetime(2026, 3, 5, 18, 0), s))

    def test_tags(self):
        self.assertEqual(catalysts.tags_for("Outcome of Board Meeting", "financial results for the quarter"), ["results"])
        self.assertIn("order", catalysts.tags_for("Bagging/Receiving of orders/contracts", "received order worth Rs 500 crore"))
        self.assertEqual(catalysts.tags_for("Copy of Newspaper Publication", "financial results"), [])

    def test_fetch_encodes_symbol_and_reads_results_announcements(self):
        class FakeNSE:
            urls = []

            def get(self, url):
                self.urls.append(url)
                if "corporate-announcements" in url and "from_date=01-01-2023" in url:
                    return [{"an_dt": "27-Oct-2023 17:10:00", "desc": "Financial Result Updates", "attchmntText": ""},
                            {"an_dt": "29-Nov-2023 10:00:00", "desc": "Shareholders meeting", "attchmntText": ""}]
                return []
        nse = FakeNSE()
        doc = catalysts.fetch("M&M", nse, today=dt.date(2023, 12, 31))
        self.assertTrue(all("symbol=M%26M&" in u for u in nse.urls), nse.urls[0])
        self.assertEqual(doc["symbol"], "M&M")
        self.assertEqual(doc["results"], ["2023-10-27T17:10"])

    def test_event_sessions_merges_results_and_tags(self):
        s = [dt.date(2026, 3, 2), dt.date(2026, 3, 3)]
        doc = {"results": ["2026-03-02T19:00"], "events": [{"t": "2026-03-03T10:00", "tags": ["deal"]}]}
        self.assertEqual(catalysts.event_sessions(doc, s), {s[1]: {"results", "deal"}})


class Driver(unittest.TestCase):
    def test_classes(self):
        none_i, none_p = {"useful": []}, {"edges": []}
        self.assertEqual(profile.driver({"r2_nifty": 0.6}, none_i, none_p, {})["class"], "Market-driven")
        self.assertEqual(profile.driver({"r2_nifty": 0.2}, {"useful": ["a", "b"]}, {"edges": ["x"]}, {})["class"],
                         "Technical-driven")
        news = {"results_move_ratio": 2.5, "big_days_with_event_pct": 40}
        self.assertEqual(profile.driver({}, none_i, none_p, news)["class"], "News-driven")
        self.assertEqual(profile.driver({"r2_nifty": 0.5, "sector_beyond_nifty_corr": 0.5}, none_i, none_p, {})["class"],
                         "Mixed-driven")
        self.assertTrue(profile.driver({}, none_i, none_p, {})["class"].startswith("Mixed-driven (no single"))


if __name__ == "__main__":
    unittest.main()
