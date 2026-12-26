import unittest

from builder import paper, review

from test_builder_swing_bt import flat_bars, panel

I = 270           # signal bar


def card(status="BUY", stop=97.0, sid="X", d=None, sym="TEST", sector="SEC", cid=None):
    return {"id": cid or "SW-%s-%s-x" % (d, sym), "symbol": sym, "sector": sector, "status": status,
            "strategy": sid, "strategy_version": "v1", "asof": d, "regime": "weak_bull",
            "plan": {"entry": 100.0, "stop": stop, "target_1": 106.0, "target_2": 109.0, "exit_rule": "target_2R"},
            "news": {"available": False}}


class Lifecycle(unittest.TestCase):
    def setUp(self):
        self.bars = flat_bars(300)
        self.d = self.bars[I].d.isoformat()

    def at(self, k, **kw):
        self.bars[k] = self.bars[k]._replace(**kw)

    def sim(self, **kw):
        sig = {"card": card(d=self.d, **kw), "params": {}, "exit_name": "target_2R"}
        return paper.simulate(sig, panel(self.bars), nifty={b.d: 100.0 for b in self.bars})

    def test_target(self):
        self.at(275, h=107.0)
        t = self.sim()
        self.assertEqual((t["status"], t["reason"], t["exit"]), ("closed", "target", 106.0))
        self.assertGreater(t["net_r"], 1.8)
        self.assertLess(t["net_r"], 2.0)                        # costs come off
        self.assertEqual(t["outcome"], "win")
        self.assertNotIn("review", t)
        self.assertEqual(t["original"]["stop"], 97.0)

    def test_stop_loss_gets_review(self):
        self.at(274, l=96.0)
        t = self.sim()
        self.assertEqual((t["status"], t["reason"], t["outcome"]), ("closed", "stop", "loss"))
        self.assertLess(t["net_r"], -1.0)
        self.assertIn(t["review"]["primary"], review.IMPROVE)
        self.assertEqual(t["failure"], t["review"]["primary"])

    def test_missed_gap_below_stop(self):
        self.at(I + 1, o=96.5, l=96.0)
        self.assertEqual(self.sim()["status"], "missed")

    def test_missed_gap_away(self):
        self.at(I + 1, o=103.0, h=104.0)
        t = self.sim()
        self.assertEqual(t["status"], "missed")
        self.assertIn("ATR above", t["note"])

    def test_open_and_pending(self):
        self.assertEqual(self.sim()["status"], "closed")         # 20-session time exit of target_2R
        self.d = self.bars[290].d.isoformat()
        self.assertEqual(self.sim()["status"], "open")
        self.d = self.bars[-1].d.isoformat()
        self.assertEqual(self.sim()["status"], "pending")

    def test_wait_is_not_entered(self):
        self.assertEqual(self.sim(status="WAIT FOR CONFIRMATION")["status"], "not entered")

    def test_record_never_overwrites(self):
        j = paper.load(paper.OUT / "does-not-exist.json")
        doc = {"asof": self.d, "counts": {"BUY": 1}, "cards": [card(d=self.d), card(status="NO TRADE", d=self.d, sym="B")]}
        self.assertEqual(paper.record(j, doc, {}, "t1"), 1)
        doc["cards"][0] = dict(doc["cards"][0], plan={"stop": 1.0})
        self.assertEqual(paper.record(j, doc, {}, "t2"), 0)
        self.assertEqual(next(iter(j["signals"].values()))["card"]["plan"]["stop"], 97.0)
        self.assertEqual(len(j["events"]), 1)


def tr(cid, sym, entry, exit_=None, net=-100.0, sector="S", signal=None, status="closed"):
    t = {"id": cid, "symbol": sym, "sector": sector, "entry_date": entry, "signal_date": signal or entry,
         "status": status, "strategy": "X", "strategy_version": "v1"}
    if status == "closed":
        t.update(exit_date=exit_, net=net, net_r=net / 500, reason="stop")
    return t


SESS = ["2026-01-%02d" % d for d in range(1, 31)]


class Limits(unittest.TestCase):
    def run_limits(self, trades, **risk):
        import datetime as dt
        cfg = dict(paper.signals.RISK, **risk)
        paper.apply_limits(trades, [dt.date.fromisoformat(s) for s in SESS], cfg)
        return [t["status"] for t in trades]

    def test_duplicate_and_max_positions(self):
        ts = [tr("a", "A", SESS[0], status="open", sector="1"), tr("b", "A", SESS[1], SESS[3], sector="2"),
              tr("c", "C", SESS[1], SESS[5], sector="3"), tr("d", "D", SESS[2], SESS[6], sector="4"),
              tr("e", "E", SESS[2], SESS[6], sector="5")]
        self.assertEqual(self.run_limits(ts), ["open", "skipped", "closed", "closed", "skipped"])
        self.assertIn("duplicate", ts[1]["skip_reason"])
        self.assertIn("maximum", ts[4]["skip_reason"])
        self.assertNotIn("net", ts[4])

    def test_sector_limit(self):
        ts = [tr("a", "A", SESS[0], SESS[5], sector="IT"), tr("b", "B", SESS[1], SESS[6], sector="IT")]
        self.assertEqual(self.run_limits(ts), ["closed", "skipped"])

    def test_daily_loss_limit(self):
        ts = [tr("a", "A", SESS[0], SESS[2], net=-1200.0, sector="1"),
              tr("b", "B", SESS[3], SESS[6], sector="2", signal=SESS[2])]
        self.assertEqual(self.run_limits(ts), ["closed", "skipped"])
        self.assertIn("daily loss", ts[1]["skip_reason"])

    def test_pause_after_three_losses(self):
        ts = [tr(c, c.upper(), SESS[k], SESS[k + 1], sector=c) for k, c in ((0, "a"), (2, "b"), (4, "c"))]
        ts += [tr("d", "D", SESS[7], SESS[9], sector="d"), tr("e", "E", SESS[12], SESS[13], sector="e")]
        self.assertEqual(self.run_limits(ts), ["closed"] * 3 + ["skipped", "closed"])
        self.assertIn("paused", ts[3]["skip_reason"])

    def test_summary_separates_missed_and_skipped(self):
        ts = [dict(tr("a", "A", SESS[0], SESS[2], net=-200.0), failure="Unknown", tags=[]),
              tr("b", "B", SESS[0], status="missed"), dict(tr("c", "C", SESS[5]), status="skipped")]
        s = paper.summarize(ts)
        self.assertEqual((s["closed"], s["missed"], s["skipped"]), (1, 1, 1))
        self.assertIn("too few", s["strategy_health"]["X v1"]["verdict"])


def facts(**kw):
    f = {"bad_data_in_trade": False, "adverse_events": [], "regime_entry": "weak_bull", "regime_exit": "weak_bull",
         "market_ok_entry": True, "sector_rs20_entry": 1.0, "rs60_entry": 1.0, "nifty_move_pct": 0.5,
         "breakout_idea": False, "closed_back_below_breakout_level": False, "chase_atr": 0.1, "stretch_atr": 1.0,
         "stop_atr": 2.0, "target_hit_within_10_after_exit": False, "sector_vs_nifty_pct": 0.0,
         "stock_vs_nifty_pct": -1.0, "signal_volume_ratio": 1.2}
    f.update(kw)
    return f


LOSS = {"net_r": -1.05, "gross_r": -1.0, "mfe_r": 0.2, "reason": "stop", "exit": 97.0, "stop": 97.0, "risk": 3.0}


class Review(unittest.TestCase):
    def test_normal_loss_when_nothing_found(self):
        r = review.review(LOSS, facts())
        self.assertEqual(r["primary"], "Normal statistical loss")
        self.assertEqual(r["status"], "hypothesis, not applied")

    def test_rounding_gap_is_not_slippage(self):
        self.assertNotEqual(review.review(dict(LOSS, exit=96.999), facts())["primary"], "Slippage")
        r = review.review(dict(LOSS, exit=96.0, net_r=-1.4), facts())
        self.assertEqual((r["primary"], r["confidence"]), ("Slippage", "high"))

    def test_false_breakout_and_secondary(self):
        r = review.review(LOSS, facts(breakout_idea=True, closed_back_below_breakout_level=True, signal_volume_ratio=0.8))
        self.assertEqual((r["primary"], r["secondary"]), ("False breakout", "Weak volume"))

    def test_big_unexplained_loss_is_unknown(self):
        self.assertEqual(review.review(dict(LOSS, net_r=-2.5, exit=97.0), facts())["primary"], "Unknown")

    def test_patterns_need_base_rate_and_entry_proxy(self):
        rows = [{"primary": "Market-regime mismatch", "matched": ["Market-regime mismatch"], "strategy": "X",
                 "facts": facts(regime_entry="weak_bull")} for _ in range(6)]
        wins = [{"primary": "-", "matched": [], "strategy": "X", "facts": facts()} for _ in range(6)]
        rates = {"X": review.base_rates(rows, wins)}
        self.assertIsNone(rates["X"]["categories"]["False breakout"]["winners_pct"])
        p = review.patterns(rows, rates)
        self.assertEqual(len(p), 1)
        self.assertIsNone(p[0]["hypothesis"])                    # nothing at entry separates them
        self.assertIn("descriptive only", p[0]["status"])
        rows_b = [dict(r, facts=facts(regime_entry="strong_bear")) for r in rows]
        p = review.patterns(rows_b, {"X": review.base_rates(rows_b, wins)})
        self.assertEqual(p[0]["status"], "needs testing")
        self.assertIsNotNone(p[0]["hypothesis"])


if __name__ == "__main__":
    unittest.main()
