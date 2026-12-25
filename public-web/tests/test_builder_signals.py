import datetime as dt
import unittest
from unittest import mock

from builder import signals as G
from builder import swing_levels as L
from builder import swing_strategies as S
from builder.daily import DayBar
from intraday import indicators as ind

from test_builder_swing_bt import days, flat_bars, panel, series


class Levels(unittest.TestCase):
    def setUp(self):
        self.bars = series(400)

    def test_cpr_from_last_session(self):
        lv = L.levels(self.bars)
        b = self.bars[-1]
        p = ind.pivots(b.h, b.l, b.c)
        self.assertAlmostEqual(lv["cpr"]["pivot"], round(p["pivot"], 2))
        self.assertLessEqual(lv["cpr"]["bc"], lv["cpr"]["tc"])
        self.assertEqual(lv["asof"], b.d.isoformat())

    def test_no_look_ahead(self):
        i = 300
        self.assertEqual(L.levels(self.bars, i), L.levels(self.bars[: i + 1]))

    def test_reference_stop_bounds_and_targets(self):
        for i in range(250, 400, 7):
            lv = L.levels(self.bars, i)
            ref, atr, c = lv["reference"], lv["atr"], lv["close"]
            risk = c - ref["stop"]
            self.assertGreaterEqual(risk, 0.99 * atr)
            self.assertLessEqual(risk, 3.01 * atr)
            self.assertAlmostEqual(ref["targets"][0]["price"], round(c + 2 * risk, 2), delta=0.05)
            self.assertTrue(all(z["hi"] < c for z in lv["support"]))
            self.assertTrue(all(z["lo"] > c for z in lv["resistance"]))

    def test_previous_week_is_complete_week(self):
        lv = L.levels(self.bars)
        last_week = L.week_key(self.bars[-1].d)
        prev = [b for b in self.bars if L.week_key(b.d) < last_week]
        wk = L.week_key(prev[-1].d)
        rows = [b for b in prev if L.week_key(b.d) == wk]
        self.assertEqual(lv["previous_week"]["high"], round(max(b.h for b in rows), 2))

    def test_zones_merge(self):
        z = L.zones([100, 100.3, 105, 110, 110.2], atr=1.0)
        self.assertEqual([(x["lo"], x["hi"], x["touches"]) for x in z], [(100, 100.3, 2), (105, 105, 1), (110, 110.2, 2)])

    def test_gap_fill_needs_enough_observations(self):
        bars = flat_bars(100)
        for k in range(10, 80, 2):                   # 35 gap-ups of 2 %, every other one fills
            fills = (k // 2) % 2 == 0
            bars[k] = bars[k]._replace(o=102.0, h=103.0, l=99.5 if fills else 101.5, c=100.0)
        g = L.gap_stats(bars, len(bars) - 1)
        self.assertEqual(g["up"]["n"], 35)
        self.assertAlmostEqual(g["up"]["filled_pct"], round(17 / 35 * 100, 1))
        self.assertIsNone(L.gap_stats(bars, 40)["up"]["filled_pct"])        # 16 gaps < 30

    def test_short_history(self):
        self.assertFalse(L.levels(series(50))["ok"])


class Sizing(unittest.TestCase):
    def test_formula(self):
        s = G.size(1000.0, 980.0, capital=100_000, risk_pct=0.5, value20=5e9)
        q0 = 500 // 20
        self.assertEqual(s["binding_limit"], "risk")
        self.assertLess(s["quantity"], q0)                       # costs come out of the risk budget
        self.assertLessEqual(s["estimated_loss_at_stop"], 500.0)
        self.assertEqual(s["price_risk"], s["quantity"] * 20)

    def test_cash_cap(self):
        s = G.size(1000.0, 999.0, capital=100_000, risk_pct=1.0, value20=5e9)
        self.assertEqual((s["binding_limit"], s["quantity"]), ("cash", 100))
        self.assertTrue(s["warnings"])

    def test_liquidity_cap(self):
        s = G.size(100.0, 99.0, capital=10_000_000, risk_pct=1.0, value20=1e6)
        self.assertEqual(s["binding_limit"], "liquidity")
        self.assertEqual(s["quantity"], 100)

    def test_rejects_bad_input(self):
        self.assertFalse(G.size(100.0, 101.0)["ok"])
        self.assertFalse(G.size(100.0, 99.0, capital=0)["ok"])

    def test_budget_too_small(self):
        s = G.size(50_000.0, 40_000.0, capital=100_000, risk_pct=0.5)
        self.assertEqual(s["quantity"], 0)
        self.assertTrue(s["warnings"])


def _lv(close=100.0, res=110.0, asof="2026-12-24"):
    return {"ok": True, "asof": asof, "close": close, "atr": 2.0,
            "reference": {"nearest_resistance": res, "room_to_resistance_r": None}}


def _row(**kw):
    r = {"symbol": "X", "score": 60, "parts": {}, "value20_cr": 300, "lists": [], "corporate_action": [],
         "catalysts": {"available": True, "announcements": []}}
    r.update(kw)
    return r


IDEA = {"state": "candidate", "params": {}, "picked_exit": "rule",
        "test": {"n": 300, "by_regime": {"weak_bull": {"n": 50, "expectancy_r": 0.3},
                                         "sideways": {"n": 40, "expectancy_r": -0.1}}}}
PROF = {"primary_strategy": "15_catalyst", "reason": None}
REG = {"trend": "weak_bull"}


class Cards(unittest.TestCase):
    def mk(self, **kw):
        args = dict(sym="X", name="X Ltd", lv=_lv(), row=_row(), excluded=None, profile=PROF,
                    ideas={"15_catalyst": IDEA}, reg_row=REG, latest="2026-12-24", stop=96.0)
        args.update(kw)
        return G.card(**args)

    def test_no_strategy_is_no_trade(self):
        c = self.mk(profile={"primary_strategy": None, "reason": "no swing strategy passed"}, stop=None)
        self.assertEqual(c["status"], "NO TRADE")
        self.assertIn("no swing strategy passed", c["reasons"])
        self.assertIsNone(c["plan"])

    def test_rejected_strategy_is_no_trade(self):
        c = self.mk(ideas={"15_catalyst": dict(IDEA, state="rejected")})
        self.assertEqual(c["status"], "NO TRADE")

    def test_buy_when_candidate_fires(self):
        c = self.mk()
        self.assertEqual(c["status"], "BUY")
        self.assertEqual(c["plan"]["target_1"], 108.0)
        self.assertTrue(c["paper_only"])
        self.assertIn("not a probability", c["evidence"]["label"])

    def test_watch_when_no_signal(self):
        self.assertEqual(self.mk(stop=None)["status"], "WATCH")

    def test_insufficient_reward(self):
        c = self.mk(lv=_lv(res=105.0))
        self.assertEqual(c["status"], "NO TRADE")
        self.assertTrue(any("reward is insufficient" in r for r in c["reasons"]))

    def test_regime_conflict(self):
        c = self.mk(reg_row={"trend": "sideways"})
        self.assertTrue(any("regime conflicts" in r for r in c["reasons"]))

    def test_stale_data(self):
        c = self.mk(lv=_lv(asof="2026-12-20"))
        self.assertEqual(c["status"], "NO TRADE")
        self.assertFalse(c["data_fresh"])

    def test_risk_news_waits(self):
        row = _row(catalysts={"available": True, "announcements": [{"d": "2026-12-23", "tags": ["regulatory"]}]})
        self.assertEqual(self.mk(row=row)["status"], "WAIT FOR CONFIRMATION")

    def test_avoid_list_and_excluded(self):
        self.assertEqual(self.mk(row=_row(lists=["avoid"]))["status"], "NO TRADE")
        self.assertEqual(self.mk(row=None, excluded="price under Rs 50")["status"], "NO TRADE")

    def test_portfolio_limits(self):
        cards = [dict(self.mk(), symbol=s, sector=sec) for s, sec in
                 (("A", "IT"), ("B", "IT"), ("C", "FIN"), ("D", "AUTO"), ("E", "METAL"))]
        for k, c in enumerate(cards):
            c["reasons"] = []
            c["evidence"] = {"score": 90 - k}
        G.portfolio_filter(cards)
        self.assertEqual([c["status"] for c in cards], ["BUY", "NO TRADE", "BUY", "BUY", "NO TRADE"])

    def test_evidence_skips_missing_parts(self):
        e = G.evidence({"data": 100.0, "validation": 0.0, "regime": None})
        self.assertAlmostEqual(e["score"], round(100 * 0.15 / 0.40, 1))


class Fires(unittest.TestCase):
    def test_strategy_fires_uses_last_bar_only(self):
        bars = series(400)
        P = panel(bars)
        seen = []

        def fn(P_, i, params):
            seen.append(i)
            return P_.c[i] - 2 * P_.atr[i]
        with mock.patch.dict(S.STRATEGIES, {"zz": {"name": "t", "fn": fn}}):
            s = G.strategy_fires(P, "zz", {})
        self.assertEqual(seen, [len(bars) - 1])
        self.assertAlmostEqual(s, P.c[-1] - 2 * P.atr[-1])

    def test_stop_too_wide_is_skipped(self):
        P = panel(series(400))
        with mock.patch.dict(S.STRATEGIES, {"zz": {"name": "t", "fn": lambda P_, i, p: P_.c[i] - 5 * P_.atr[i]}}):
            self.assertIsNone(G.strategy_fires(P, "zz", {}))


if __name__ == "__main__":
    unittest.main()
