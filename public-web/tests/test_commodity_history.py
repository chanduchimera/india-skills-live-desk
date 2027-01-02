import sys
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import swing_signals as S  # noqa: E402


def weekday_bars(closes, start=date(2026, 1, 5)):
    out, d = [], start
    for c in closes:
        while d.weekday() >= 5:
            d += timedelta(days=1)
        out.append((d, float(c), float(c) + 1, float(c) - 1, float(c)))
        d += timedelta(days=1)
    return out


class DayPercent(unittest.TestCase):
    def test_close_to_close(self):
        self.assertEqual(S._day_pct(100, 102), 2.0)
        self.assertEqual(S._day_pct(100, 97.5), -2.5)
        self.assertIsNone(S._day_pct(0, 10))

    def test_long_trade_day_percent_and_exit_cost(self):
        bars = weekday_bars([100, 102, 101, 103])
        trade = {"side": "BUY", "signal_date": str(bars[0][0]), "entry": 100.0, "stop": 90.0,
                 "status": "closed", "exit_date": str(bars[3][0]), "exit": 103.0}
        got = S.trade_day_pcts(trade, bars, 0.05)
        self.assertEqual(got[str(bars[0][0])], 0.0)
        self.assertEqual(got[str(bars[1][0])], 2.0)
        self.assertEqual(got[str(bars[2][0])], round((101 / 102 - 1) * 100, 2))
        self.assertEqual(got[str(bars[3][0])], round((103 / 101 - 1) * 100 - 0.05, 2))

    def test_short_trade_gains_when_price_falls(self):
        bars = weekday_bars([100, 98, 99])
        trade = {"side": "SELL", "signal_date": str(bars[0][0]), "entry": 100.0, "stop": 110.0,
                 "status": "open"}
        got = S.trade_day_pcts(trade, bars, 0.05)
        self.assertEqual(got[str(bars[1][0])], 2.0)
        self.assertEqual(got[str(bars[2][0])], round(-(99 / 98 - 1) * 100, 2))


class HistoryPayload(unittest.TestCase):
    def setUp(self):
        self.gold = weekday_bars([2000 + i for i in range(8)])
        self.ng = weekday_bars([3.0, 3.1, 3.0, 2.9, 3.2, 3.3, 3.1, 3.0])
        self.trade = {
            "symbol": "GOLD", "side": "BUY", "signal_date": str(self.gold[2][0]), "entry": 2002.0,
            "stop": 1990.0, "status": "closed", "exit_date": str(self.gold[5][0]), "exit": 2005.0,
            "reason": "exit average", "days": 3, "ret_pct": 0.1,
        }

    def bars(self, symbol, rng="10y"):
        return self.gold if symbol == "GC=F" else self.ng

    def test_history_has_day_percent_and_trade_day_percent(self):
        with patch.object(S, "fetch_daily", side_effect=self.bars), \
             patch.object(S, "backtest", return_value={"all_trades": [self.trade]}):
            hist = S.commodity_history(sessions=8)
        self.assertTrue(hist["ok"])
        self.assertEqual(len(hist["days"]), 8)
        latest = hist["days"][0]
        self.assertEqual(latest["date"], str(self.gold[-1][0]))
        self.assertEqual(latest["gold_pct"], S._day_pct(self.gold[-2][4], self.gold[-1][4]))
        self.assertEqual(latest["ng_pct"], S._day_pct(self.ng[-2][4], self.ng[-1][4]))
        entry = next(d for d in hist["days"] if d["date"] == self.trade["signal_date"])
        self.assertEqual(entry["gold_trade_pct"], 0.0)
        self.assertEqual(entry["trades"][0]["state"], "entry")
        exit_day = next(d for d in hist["days"] if d["date"] == self.trade["exit_date"])
        self.assertEqual(exit_day["trades"][0]["state"], "exit")
        self.assertIsNotNone(exit_day["gold_trade_pct"])
        self.assertEqual(hist["trades"][0]["symbol"], "GOLD")

    def test_chart_returns_daily_candles_and_the_trade(self):
        with patch.object(S, "fetch_daily", side_effect=self.bars), \
             patch.object(S, "backtest", return_value={"all_trades": [self.trade]}):
            chart = S.commodity_chart("GOLD", signal=self.trade["signal_date"])
        self.assertTrue(chart["ok"])
        self.assertTrue(chart["candles"])
        self.assertEqual(chart["candles"][0]["time"], str(self.gold[0][0]))
        self.assertEqual(chart["focus"], self.trade["signal_date"])
        self.assertEqual(chart["trades"][0]["signal_date"], self.trade["signal_date"])
        missing = S.commodity_chart("SILVER")
        self.assertFalse(missing["ok"])
