import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import signal_calls as S  # noqa: E402


class ParseCalls(unittest.TestCase):
    def test_stock_option_cmp_and_sl(self):
        got = S.parse_message("1.Polycab 7500 ce CMP-178 SL -130")
        self.assertEqual(got["kind"], "call")
        self.assertEqual(got["symbol"], "POLYCAB")
        self.assertEqual(got["strike"], 7500)
        self.assertEqual(got["side"], "CE")
        self.assertEqual(got["cmp"], 178)
        self.assertEqual(got["sl"], 130)
        self.assertEqual(got["targets"], [])

    def test_nifty_add_with_several_targets(self):
        got = S.parse_message("2.Add Nifty 25200 ce CMP-23.54 sl 10 and tgts 33/38/45+++")
        self.assertEqual((got["symbol"], got["strike"], got["side"]), ("NIFTY", 25200, "CE"))
        self.assertEqual(got["action"], "add")
        self.assertEqual(got["cmp"], 23.54)
        self.assertEqual(got["sl"], 10)
        self.assertEqual(got["targets"], [33.0, 38.0, 45.0])

    def test_nifty_put_cmp_range(self):
        got = S.parse_message("3.Nifty 25350Pe@cmp 45/46 and sl 12 target 120 ++")
        self.assertEqual((got["symbol"], got["strike"], got["side"]), ("NIFTY", 25350, "PE"))
        self.assertEqual(got["cmp_low"], 45)
        self.assertEqual(got["cmp_high"], 46)
        self.assertEqual(got["cmp"], 46)
        self.assertEqual(got["sl"], 12)
        self.assertEqual(got["targets"], [120.0])

    def test_banknifty_and_sensex(self):
        bn = S.parse_message("Bank Nifty 52000 PE CMP 210 SL 160 tgt 280")
        sx = S.parse_message("Sensex 78000 CE cmp 95 sl 70")
        self.assertEqual(bn["symbol"], "BANKNIFTY")
        self.assertEqual(sx["symbol"], "SENSEX")


class PaperReplies(unittest.TestCase):
    def setUp(self):
        S.reset()

    def test_scenario_books_three_paper_calls_and_applies_replies(self):
        text = "\n".join([
            "1.Polycab 7500 ce CMP-178 SL -130",
            "2.Add Nifty 25200 ce CMP-23.54 sl 10 and tgts 33/38/45+++",
            "3.Nifty 25350Pe@cmp 45/46 and sl 12 target 120 ++",
            "trail sl to 18 Nifty 25200 ce",
            "target 1 hit Nifty 25200 ce",
            "exit Nifty 25350 pe",
            "wait Polycab 7500 ce",
        ])
        out = S.run(text, paper=True)
        self.assertTrue(all(r.get("ok") for r in out["results"]), out["results"])
        by = {c["contract"]: c for c in out["calls"]}
        self.assertEqual(by["NIFTY 25200 CE"]["sl"], 18)
        self.assertEqual(by["NIFTY 25200 CE"]["targets"], [38.0, 45.0])
        self.assertEqual(by["NIFTY 25200 CE"]["status"], "open")
        self.assertEqual(by["NIFTY 25350 PE"]["status"], "closed")
        self.assertEqual(by["POLYCAB 7500 CE"]["status"], "waiting")
        self.assertFalse(out["live_orders"])

    def test_bare_exit_is_rejected_when_several_calls_are_open(self):
        S.run("Nifty 25200 ce CMP 20 sl 10\nNifty 25350 pe CMP 40 sl 12", paper=True)
        got = S.run("exit", paper=True)["results"][0]
        self.assertFalse(got["ok"])
        self.assertEqual(len(S.snapshot()["open"]), 2)
