import datetime as dt
import math
import random
import unittest
from unittest import mock

from builder import swing_scan as ss
from builder.daily import DayBar


def series(n=400, seed=3, drift=0.0005):
    rnd = random.Random(seed)
    d, c, out = dt.date(2020, 1, 1), 100.0, []
    while len(out) < n:
        d += dt.timedelta(days=1)
        if d.weekday() >= 5:
            continue
        o = c * (1 + rnd.gauss(0, 0.004))
        c = o * (1 + drift + rnd.gauss(0, 0.012))
        out.append(DayBar(d, o, max(o, c) * 1.006, min(o, c) * 0.994, c, rnd.randint(1_000_000, 3_000_000)))
    return out


def row(**kw):
    base = {"close": 110.0, "ema20": 108.0, "ema50": 105.0, "ema200": 100.0, "_atr": 2.0, "_hi20": 111.0,
            "_hi50": 115.0, "bb_width_rank": 20.0, "rsi14": 60.0, "score": 75.0, "trend_points": 4, "rs60": 3.0,
            "rs120": 5.0, "catalysts": {}, "price_volume_event": [], "corporate_action": []}
    base.update(kw)
    return base


class Helpers(unittest.TestCase):
    def test_pct_ranks(self):
        r = ss._pct_ranks({"a": 1, "b": 2, "c": 2, "d": 3, "e": None})
        self.assertEqual(r["a"], 0.0)
        self.assertEqual(r["b"], r["c"])
        self.assertEqual(r["b"], 50.0)
        self.assertEqual(r["d"], 100.0)
        self.assertIsNone(r["e"])
        self.assertEqual(ss._pct_ranks({"x": 5})["x"], 50.0)

    def test_pivots_need_confirmation(self):
        bars = series(60)
        # a spike on the last bar is not a confirmed swing high yet
        last = bars[-1]
        bars[-1] = last._replace(h=last.h * 1.5)
        hi, _ = ss.pivots(bars, len(bars) - 1)
        self.assertNotIn(bars[-1].h, hi)
        spike = bars[-10]
        bars[-10] = spike._replace(h=spike.h * 1.5)
        hi, _ = ss.pivots(bars, len(bars) - 1)
        self.assertIn(bars[-10].h, hi)

    def test_ret(self):
        self.assertAlmostEqual(ss.ret([100, 105, 110], 2, 2), 10.0)
        self.assertIsNone(ss.ret([100, 110], 1, 2))


class Features(unittest.TestCase):
    def test_no_look_ahead(self):
        bars = series(400)
        nifty = {b.d: b.c * 0.9 for b in series(400, seed=9)}
        sector = {b.d: b.c for b in series(400, seed=11)}
        i = 320
        full = ss.features(bars, i, nifty, sector)
        cut = ss.features(bars[: i + 1], i, nifty, sector)
        for k, v in full.items():
            if isinstance(v, float) and math.isnan(v):
                continue
            self.assertEqual(v, cut[k], k)

    def test_values(self):
        bars = series(400, drift=0.002)
        nifty = {b.d: 100.0 for b in bars}          # flat benchmark: relative strength = own return
        f = ss.features(bars, 399, nifty, nifty)
        self.assertAlmostEqual(f["rs60"], f["ret60"], places=6)
        self.assertEqual(f["sector_rs20"], 0.0)
        self.assertGreater(f["ema50"], f["ema200"])
        self.assertTrue(0 <= f["reward_risk"] <= 5)
        self.assertLess(f["support"], f["close"])


class Lists(unittest.TestCase):
    def test_strong_bullish(self):
        self.assertIn("strong_bullish", ss.watchlists(row()))
        self.assertNotIn("strong_bullish", ss.watchlists(row(score=65)))
        self.assertNotIn("strong_bullish", ss.watchlists(row(trend_points=3)))
        self.assertNotIn("strong_bullish", ss.watchlists(row(rs120=-1)))

    def test_breakout(self):
        self.assertIn("breakout", ss.watchlists(row()))                       # 0.5 ATR below the 20-day high
        self.assertNotIn("breakout", ss.watchlists(row(bb_width_rank=50)))     # range not tight
        self.assertNotIn("breakout", ss.watchlists(row(_hi20=120, _hi50=125)))  # too far below
        self.assertNotIn("breakout", ss.watchlists(row(ema50=112)))             # below EMA 50

    def test_pullback(self):
        pb = row(_hi20=116.0, close=109.0, ema20=108.5, rsi14=45)
        self.assertIn("pullback", ss.watchlists(pb))
        self.assertNotIn("pullback", ss.watchlists(dict(pb, _hi20=111.0)))    # pulled back < 2 ATR
        self.assertNotIn("pullback", ss.watchlists(dict(pb, rsi14=60)))
        self.assertNotIn("pullback", ss.watchlists(dict(pb, ema200=112)))     # below EMA 200
        self.assertNotIn("pullback", ss.watchlists(dict(pb, ema20=104, ema50=104.5)))

    def test_event_and_avoid(self):
        self.assertNotIn("event_driven", ss.watchlists(row()))
        self.assertIn("event_driven", ss.watchlists(row(catalysts={"recent_results": ["2026-12-22"]})))
        self.assertIn("event_driven", ss.watchlists(row(price_volume_event=["2026-12-24"])))
        weak = row(close=90, ema20=92, ema50=95, ema200=100, _rs60_bottom=True)
        self.assertIn("avoid", ss.watchlists(weak))
        self.assertNotIn("avoid", ss.watchlists(dict(weak, _rs60_bottom=False)))
        self.assertIn("avoid", ss.watchlists(row(corporate_action=["2026-12-20"])))


class Score(unittest.TestCase):
    def test_weights_and_order(self):
        self.assertAlmostEqual(sum(ss.WEIGHTS.values()), 1.0)
        keys = ("rs20", "rs60", "rs120", "sector_rs20", "sector_rs60", "er60", "bb_width_rank", "dist_hi50_atr",
                "updown_volume", "vol20_60", "reward_risk")
        good = {k: 10.0 for k in keys}
        good.update(symbol="G", trend_points=4, bb_width_rank=5.0)
        bad = {k: -10.0 for k in keys}
        bad.update(symbol="B", trend_points=0, bb_width_rank=95.0)
        rows = [good, bad]
        ss.score(rows)
        self.assertEqual(good["score"], 100.0)
        self.assertEqual(bad["score"], 0.0)
        self.assertEqual(set(good["parts"]), set(ss.WEIGHTS))

    def test_missing_parts_reweight(self):
        a = {"symbol": "A", "trend_points": 4, "er60": None, "rs20": None, "rs60": None, "rs120": None}
        b = {"symbol": "B", "trend_points": 2, "er60": None, "rs20": None, "rs60": None, "rs120": None}
        ss.score([a, b])
        self.assertEqual(a["score"], 100.0)   # only trend quality known
        self.assertEqual(b["score"], 50.0)


class Catalysts(unittest.TestCase):
    def test_session_mapping_and_window(self):
        sess = [dt.date(2026, 12, d) for d in (16, 17, 18, 21, 22, 23, 24)]
        doc = {"fetched": "2026-12-23T20:00", "results": ["2026-09-10T16:00", "2026-12-21T17:10"],
               "events": [{"t": "2026-12-23T10:00", "tags": ["order"], "text": "Order win"},
                          {"t": "2026-12-23T11:00", "tags": [], "text": "routine"},
                          {"t": "2026-12-24T16:00", "tags": ["deal"], "text": "after close on scan day"}]}
        with mock.patch.object(ss.catalysts, "load", return_value=doc):
            info = ss.catalyst_info("X", sess, len(sess) - 1)
        # 17:10 filing on the 21st counts for the 22nd
        self.assertEqual(info["recent_results"], ["2026-12-22"])
        self.assertEqual(info["days_since_results"], 2)
        self.assertEqual([a["text"] for a in info["announcements"]], ["Order win"])
        with mock.patch.object(ss.catalysts, "load", return_value=None):
            self.assertFalse(ss.catalyst_info("X", sess, 6)["available"])


if __name__ == "__main__":
    unittest.main()
