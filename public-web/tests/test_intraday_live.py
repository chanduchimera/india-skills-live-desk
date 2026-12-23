import datetime as dt
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from intraday import backtest as bt, journal, learning, levels, monitor, signals, strategies as S  # noqa: E402
from intraday.bars import Bar  # noqa: E402
from tests.test_intraday_backtest import D0, ENTRY, base_of, day_with, quiet_day, random_sessions  # noqa: E402

FIVE = dt.timedelta(minutes=5)


def bars_at(day, rows, start=dt.time(9, 15)):
    t0 = dt.datetime.combine(day, start)
    return [Bar(t0 + FIVE * k, o, h, l, c, 1000) for k, (o, h, l, c) in enumerate(rows)]


class Levels(unittest.TestCase):
    def test_pre_open_matches_manual_pivots(self):
        prev = bars_at(D0, [(100, 110, 95, 100), (100, 105, 90, 100)])
        lv = levels.pre_open(prev)
        # P = (110 + 90 + 100) / 3 = 100; R1 = 2P - L = 110; S1 = 2P - H = 90; R2 = P + (H - L) = 120 ...
        self.assertEqual((lv["pdh"], lv["pdl"], lv["pdc"], lv["pivot"]), (110, 90, 100, 100))
        self.assertEqual((lv["r1"], lv["r2"], lv["r3"], lv["s1"], lv["s2"], lv["s3"]), (110, 120, 130, 90, 80, 70))
        self.assertEqual((lv["bc"], lv["tc"]), (100, 100))

    def test_session_log(self):
        prev = bars_at(D0 - dt.timedelta(days=1), [(100, 101, 99, 100)] * 3)          # PDH 101, PDL 99
        rows = [(100, 100.4, 99.8, 100.2), (100.2, 100.6, 100.0, 100.5), (100.5, 100.7, 100.3, 100.6),
                (100.6, 101.5, 100.5, 101.3), (101.3, 101.4, 101.0, 101.2)]
        today = bars_at(D0, rows)
        res = levels.session(prev, today, now=dt.datetime.combine(D0, dt.time(9, 35)))
        self.assertEqual(res["bars"], 4)                                              # the 09:35 bar is not closed
        self.assertEqual((res["current"]["or15_high"], res["current"]["or15_low"]), (100.7, 99.8))
        self.assertIsNone(res["current"]["or30_high"])
        log = [(e["t"], e["level"], e["reason"]) for e in res["log"] if e["t"] != "pre-open"]
        self.assertIn(("09:30", "or15_high", "15-minute opening range complete"), log)
        self.assertIn(("09:35", "pdh", "close above PDH"), log)
        self.assertIn(("09:35", "or15_high", "close above the 15-minute opening range"), log)
        self.assertIn(("09:35", "day_high", "new high of the day"), log)
        self.assertEqual(res["current"]["day_high"], 101.5)


def find_signal(sess, tf=15):
    """A backtest signal on the last day of `sess`, with its key."""
    base = bt.Base(sess)
    f = bt.Frame(base, tf)
    last = len(base.days) - 1
    for name, (_, fn, grid) in S.STRATEGIES.items():
        for p in grid:
            for side in S.SIDES:
                for s in bt.signals(f, fn, p, side):
                    if f.day[s.i] == last:
                        key = signals.key_of({"strategy": name, "params": p, "timeframe": tf,
                                              "side": "LONG" if side > 0 else "SHORT", "exit": "target_2R"})
                        yield key, s, base


class Signals(unittest.TestCase):
    def test_key_round_trip(self):
        k = signals.key_of({"strategy": "orb", "params": {"b": 2, "a": 1}, "timeframe": 15, "side": "SHORT",
                            "exit": "trail_1.5ATR"})
        self.assertEqual(k, 'orb|{"a": 1, "b": 2}|15|SHORT|trail_1.5ATR')
        self.assertEqual(signals.parse_key(k)["side"], -1)

    def test_live_check_is_the_backtest_signal(self):
        sess = random_sessions(days=40, seed=11)
        days = sorted(sess)
        matched = 0
        for key, s, base in find_signal(sess):
            k = signals.parse_key(key)
            end = base.bars[s.entry5].t
            part = dict(sess)
            part[days[-1]] = [b for b in sess[days[-1]] if b.t + FIVE <= end]
            got = signals.check(bt.Base(part), key, end)
            ref = base.bars[s.entry5 - 1].c
            bv = base.ctx[-1]["bar_value"]
            floor = max(bt.STOP_MIN_ATR * s.atr15, bt.COST_FLOOR * signals.costs.cost_pct(ref, bv) / 100 * ref)
            risk = k["side"] * (ref - s.stop)
            if risk <= 0 or risk > max(bt.STOP_MAX_ATR * s.atr15, floor):
                self.assertIsNone(got, key)
                continue
            self.assertIsNotNone(got, key)
            self.assertAlmostEqual(got["structural_stop"], round(s.stop, 4), msg=key)
            self.assertEqual(got["entry_t"], end.strftime("%Y-%m-%d %H:%M"))
            # ten minutes later the same bar is stale
            self.assertIsNone(signals.check(bt.Base(part), key, end + dt.timedelta(minutes=11)))
            matched += 1
            if matched >= 15:
                break
        self.assertGreaterEqual(matched, 5)

    def test_caps(self):
        c = lambda sym, sec, rank=1.0: {"symbol": sym, "sector": sec, "rank": rank, "id": sym}  # noqa: E731
        up = [0.01 * ((k % 3) - 1) for k in range(60)]
        other = [0.01 * ((k % 5) - 2) for k in range(60)]
        rets = {"A": up, "B": up, "C": other, "D": other[::-1], "E": up[::-1], "F": other}
        ok, rej = signals.apply_caps([c("A", "IT", 3), c("B", "BANK", 2), c("C", "IT", 1)], [], rets)
        self.assertEqual([x["symbol"] for x in ok], ["A", "C"])
        self.assertIn("correlation", rej[0]["rejected"])
        today = [{"symbol": "X", "sector": "IT", "status": "closed"}, {"symbol": "Y", "sector": "IT", "status": "closed"}]
        ok, rej = signals.apply_caps([c("D", "IT")], today, rets)
        self.assertIn("sector limit", rej[0]["rejected"])
        ok, rej = signals.apply_caps([c("D", "FMCG")], [{"symbol": "D", "sector": "FMCG", "status": "open"}], rets)
        self.assertIn("already an open call", rej[0]["rejected"])
        full = [{"symbol": s, "sector": s, "status": "closed"} for s in "PQRST"]
        ok, rej = signals.apply_caps([c("F", "AUTO")], full, rets)
        self.assertIn("daily limit", rej[0]["rejected"])


def call_for(stop=99.0, exit_rule="target_2R", side="LONG", atr=1.0, ref=100.0):
    return {"side": side, "entry_t": "%s 09:45" % D0.isoformat(), "structural_stop": stop, "atr15": atr,
            "bar_value": None, "exit_rule": exit_rule, "ref_price": ref}


class Monitor(unittest.TestCase):
    def same_as_backtest(self, tail, stop, exit_rule="target_2R"):
        day = day_with(D0, 6, tail)
        bt_trade = bt.simulate(base_of(day), [bt.Signal(0, ENTRY, stop, 1.0)], 1, exit_rule)[0]
        st = monitor.track(call_for(stop, exit_rule), day)
        self.assertEqual(st["status"], "closed")
        self.assertEqual((st["reason"], st["exit"], st["exit_t"]), (bt_trade["reason"], round(bt_trade["exit"], 2), bt_trade["exit_t"]))
        self.assertAlmostEqual(st["net"], round(bt_trade["net"], 2))
        self.assertAlmostEqual(st["net_r"], round(bt_trade["net_r"], 3))
        return st

    def test_paper_trade_equals_backtest_trade(self):
        self.same_as_backtest([(100, 100.5, 99.5, 100.2), (100.2, 102.3, 100.1, 102.2)], 99.0)
        st = self.same_as_backtest([(100, 100.5, 99.5, 100.2), (100.2, 100.3, 98.8, 99)], 99.0)
        self.assertEqual(st["failure"], "stopped_mid_move")                          # was +0.5 R first
        st = self.same_as_backtest([(100, 100.1, 99.5, 99.8), (99.8, 99.9, 98.8, 99)], 99.0)
        self.assertEqual(st["failure"], "no_follow_through")
        self.same_as_backtest([(100, 100.6, 99.6, 100.3)], 99.0)                       # time exit
        self.same_as_backtest([(100, 101.2, 99.9, 101.0), (101.0, 101.1, 99.8, 99.9)], 99.0, "target_3R_breakeven")

    def test_states_and_failures(self):
        day = day_with(D0, 6, [(98.5, 98.9, 98.2, 98.6)])
        self.assertEqual(monitor.track(call_for(), day)["status"], "missed")          # opened below the stop
        self.assertEqual(monitor.track(call_for(), day[:6])["status"], "pending")
        st = monitor.track(call_for(), day_with(D0, 6, [(100, 100.5, 99.5, 100.2)])[:10])
        self.assertEqual(st["status"], "open")
        gap = monitor.track(call_for(), day_with(D0, 6, [(100, 100.4, 99.6, 100.1), (98.5, 98.9, 98.2, 98.6)]))
        self.assertEqual(gap["failure"], "gap_through_stop")
        gave = monitor.track(call_for(), day_with(D0, 6, [(100, 101.5, 99.9, 101.4), (101.4, 101.5, 98.5, 98.7)]))
        self.assertEqual(gave["failure"], "gave_back")
        nifty = day_with(D0, 6, [(200, 200, 198, 198.5), (198.5, 198.6, 197, 197.2)], px=200)
        tagged = monitor.track(call_for(), day_with(D0, 6, [(100, 100.5, 99.5, 100.2), (100.2, 100.3, 98.8, 99)]),
                               nifty, {"results"})
        self.assertEqual(set(tagged["tags"]), {"market_against", "event_day"})
        s = monitor.failure_summary([dict(gap, status="closed"), dict(gave), {"status": "missed"}])
        self.assertEqual((s["closed"], s["missed"], s["failures"]), (2, 1, {"gap_through_stop": 1, "gave_back": 1}))


def summary(rows):
    return {"rows": rows}


def vrow(sym, key_desc, lb, verdict="VALIDATED"):
    return {"symbol": sym, "verdict": verdict, "strategy": key_desc, "wf_trades": 80, "wf_expectancy_r": lb + 0.1,
            "wf_ci90_r": [lb, lb + 0.2], "holdout": {"n": 20, "mean_r": 0.1}}


D1 = {"strategy": "orb", "params": {"a": 1}, "timeframe": 15, "side": "LONG", "exit": "target_2R"}
D2 = dict(D1, timeframe=30)


class Learning(unittest.TestCase):
    def test_promote_keep_replace_retire(self):
        st = {"current": {}, "history": []}
        learning.sync(st, summary([vrow("A", D1, 0.05)]), None)
        self.assertEqual((st["current"]["A"]["version"], st["current"]["A"]["status"]), (1, "ACTIVE"))
        learning.sync(st, summary([vrow("A", D1, 0.06)]), None)                     # same setting: no new version
        self.assertEqual(st["current"]["A"]["version"], 1)
        learning.sync(st, summary([vrow("A", D2, 0.04)]), None)                     # weaker challenger kept out
        self.assertEqual(st["current"]["A"]["key"], signals.key_of(D1))
        learning.sync(st, summary([vrow("A", D2, 0.09)]), None)                     # stronger challenger promoted
        self.assertEqual((st["current"]["A"]["version"], st["current"]["A"]["key"]), (2, signals.key_of(D2)))
        learning.sync(st, summary([{"symbol": "A", "verdict": "NO TRADE"}]), None)
        self.assertEqual(st["current"]["A"]["status"], "RETIRED")
        self.assertEqual(learning.active(st), {})
        self.assertEqual([e["action"] for e in st["history"]], ["promote", "keep", "promote", "retire"])

    def test_decay_and_rollback(self):
        st = {"current": {}, "history": []}
        learning.sync(st, summary([vrow("A", D1, 0.05)]), None)
        learning.sync(st, summary([vrow("A", D2, 0.09)]), None)
        cur = st["current"]["A"]
        calls = [{"symbol": "A", "key": cur["key"], "version": 2, "status": "closed", "net_r": -0.4 + 0.1 * (k % 3),
                  "date": "2027-01-%02d" % (k + 1)} for k in range(19)]
        self.assertEqual(learning.decay(st, calls), [])                              # 19 trades: too few to judge
        calls.append(dict(calls[0], date="2027-01-25"))
        self.assertEqual(learning.decay(st, calls), ["A"])
        self.assertEqual(st["current"]["A"]["status"], "DEMOTED")
        learning.sync(st, summary([vrow("A", D2, 0.2)]), None)                      # a demoted setting stays out
        self.assertEqual(st["current"]["A"]["status"], "DEMOTED")
        v = learning.rollback(st, "A")                                               # back to the D1 setting
        self.assertEqual((v["key"], v["version"], v["status"]), (signals.key_of(D1), 3, "ACTIVE"))
        self.assertEqual(learning.rollback(st, "A"), None)                           # D2 was demoted: no way back


class Runner(unittest.TestCase):
    def test_no_active_strategy_books_nothing(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "intraday.json"
            j = journal.run(p, now=dt.datetime(2027, 1, 5, 10, 0), fetch_today=lambda k: [], strategies={})
            self.assertEqual((j["calls"], j["runs"][-1]["active"]), ([], 0))
            self.assertTrue(json.loads(p.read_text(encoding="utf-8"))["updated"].startswith("2027-01-05"))

    def test_books_then_follows_a_call(self):
        sess = random_sessions(days=40, seed=11)
        days = sorted(sess)
        for key, s, base in find_signal(sess):
            end = base.bars[s.entry5].t
            part = {d: b for d, b in sess.items() if d != days[-1]}
            part[days[-1]] = [b for b in sess[days[-1]] if b.t + FIVE <= end]
            if end.time() > dt.time(14, 30) or signals.check(bt.Base(part), key, end) is None:
                continue
            hist = [b for d in days[:-1] for b in sess[d]]
            strat = {"ABB": {"key": key, "version": 1, "source": "own", "validation": {"wf_lb_r": 0.02}}}
            with tempfile.TemporaryDirectory() as d:
                p = Path(d) / "intraday.json"
                run = lambda now: journal.run(p, now=now, fetch_today=lambda k: sess[days[-1]] if k != "NSE_INDEX|Nifty 50" else [],  # noqa: E731
                                              get_history=lambda *a: hist, strategies=strat)
                j = run(end)
                if not j["calls"]:
                    continue                                    # the stock's real event days changed the context
                c = j["calls"][0]
                self.assertEqual((c["symbol"], c["key"], c["status"], c["mode"]), ("ABB", key, "pending", "PAPER"))
                j = run(dt.datetime.combine(days[-1], dt.time(15, 40)))
                self.assertIn(j["calls"][0]["status"], ("closed", "missed"))
                self.assertEqual(len(j["calls"]), 1)
                return
        self.fail("no usable signal found")


if __name__ == "__main__":
    unittest.main()
