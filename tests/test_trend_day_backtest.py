"""Trend-day futures backtest (16 Dec 2026): detection, trades, costs, point in time, history download."""

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.backtest import trend_day as td
from tests._support import IsolatedStateTestCase
from tradingagents.utils.market_calendar import is_trading_day

TIMES = [f"{(555 + 10 * i) // 60:02d}:{(555 + 10 * i) % 60:02d}" for i in range(37)]   # 09:15 … 15:15


def day_bars(day: str, closes: list[float], width: float = 1.0) -> list[dict]:
    """10-minute bars: each opens at the previous close."""
    out, prev = [], closes[0]
    for t, c in zip(TIMES, closes):
        out.append({"ts": f"{day}T{t}:00", "open": prev, "high": max(prev, c) + width, "low": min(prev, c) - width,
                    "close": c, "volume": 1000})
        prev = c
    return out


def falling(base: float, per_bar: float) -> list[float]:
    """Flat first hour, then a steady move of ``per_bar`` each bar."""
    return [base] * 6 + [base + per_bar * (i + 1) for i in range(31)]


def cfg(**kw) -> dict:
    return {**td.settings(), **kw}


class SignalTests(unittest.TestCase):
    def setUp(self):
        self.bars = day_bars("2026-11-20", falling(1000, -5))
        self.usual = [{t: 10.0 for t in TIMES}] * 14
        self.breadth = {b["ts"]: (10, 90, 100) for b in self.bars}

    def find(self, bars=None, usual=None, breadth=None, prev_close=1000.0, **kw):
        return td.find_signals(bars or self.bars, prev_close, usual or self.usual,
                               self.breadth if breadth is None else breadth, cfg(**kw))

    def test_down_day_signals_short_once_the_range_is_unusual(self):
        got = self.find()
        # first hour low 999; the first close below it is bar 6 (995, range 7), the range filter needs 15
        self.assertEqual(got["control"]["index"], 6)
        self.assertEqual((got["signal"]["index"], got["signal"]["side"]), (8, -1))
        self.assertEqual(got["signal"]["breadth_pct"], 90.0)

    def test_up_day_mirrors(self):
        bars = day_bars("2026-11-20", falling(1000, 5))
        got = self.find(bars, breadth={b["ts"]: (90, 10, 100) for b in bars})
        self.assertEqual((got["signal"]["index"], got["signal"]["side"]), (8, 1))

    def test_each_filter_blocks_and_is_named(self):
        self.assertEqual(self.find(prev_close=800.0)["reason"], td.REASONS[0])        # still above yesterday
        self.assertEqual(self.find(usual=[{t: 500.0 for t in TIMES}] * 14)["reason"], td.REASONS[1])
        self.assertEqual(self.find(breadth={})["reason"], td.REASONS[2])
        self.assertEqual(self.find(breadth={b["ts"]: (50, 50, 100) for b in self.bars})["reason"], td.REASONS[3])
        self.assertIsNone(self.find(usual=self.usual[:3])["signal"])                  # too little history

    def test_no_signal_after_the_cut_off(self):
        bars = day_bars("2026-11-20", [1000.0] * 28 + [1000 - 20 * i for i in range(1, 10)])   # falls from 13:55
        got = self.find(bars)
        self.assertIsNone(got["signal"])
        self.assertIsNone(got["control"])

    def test_later_bars_never_change_the_signal(self):
        changed = [dict(b) for b in self.bars]
        for b in changed[10:]:
            b.update(open=2000, high=2100, low=1900, close=2050)
        self.assertEqual(self.find()["signal"], self.find(changed)["signal"])


class TradeTests(unittest.TestCase):
    def trade(self, closes, side=-1, atr=100.0, **kw):
        return td.make_trade("X", td.INDEX, side, day_bars("2026-11-20", closes, **kw), 8, atr, 2.0, cfg())

    def test_entry_next_open_exit_1515_after_costs(self):
        t = self.trade([1000.0] * 9 + [1000 - i for i in range(1, 29)])
        self.assertEqual((t["entry"], t["stop"]), (1000.0, 1050.0))             # stop 0.5 x ATR 100
        self.assertEqual((t["exit_reason"], t["exit_ts"][11:16]), ("time_stop", "15:05"))   # the bar ending 15:15
        self.assertAlmostEqual(t["pnl_r_gross"], 27 / 50, places=3)
        self.assertAlmostEqual(t["cost_r"], 2 * 2 / 1e4 * 1000 / 50, places=4)
        self.assertAlmostEqual(t["pnl_r"], t["pnl_r_gross"] - t["cost_r"], places=4)

    def test_stop_and_trail(self):
        t = self.trade([1000.0] * 9 + [1030.0, 1060.0] + [900.0] * 26)
        self.assertEqual((t["exit_reason"], t["pnl_r_gross"]), ("stop", -1.0))
        t = self.trade([1000.0] * 9 + [960.0, 920.0, 900.0, 930.0, 960.0] + [960.0] * 23)
        self.assertEqual(t["exit_reason"], "trail_stop")                        # best close 900 + 50
        self.assertAlmostEqual(t["pnl_r_gross"], 1.0, places=3)

    def test_missing_entry_or_exit_bars_give_no_trade(self):
        bars = day_bars("2026-11-20", falling(1000, -5))
        self.assertIsNone(td.make_trade("X", td.INDEX, -1, bars[:9] + bars[11:], 8, 100.0, 2.0, cfg()))
        self.assertIsNone(td.make_trade("X", td.INDEX, -1, bars[:20], 8, 100.0, 2.0, cfg()))


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    """The whole segment on stored synthetic bars: 25 quiet sessions, then one hard fall."""

    FALL = "2026-11-20"

    def setUp(self):
        super().setUp()
        from backend.marketdata import ensure_marketdata_tables
        ensure_marketdata_tables()
        with self.db.get_db() as conn:
            for token, name in ((256265, "NIFTY 50"), (260105, "NIFTY BANK")):
                conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (token, "NSE", "INDICES", name, name, "EQ", None, 0, 0, 0, "2026-11-20"))
        self.sessions = []
        d = date(2026, 11, 20)
        while len(self.sessions) < 340:
            if is_trading_day(d):
                self.sessions.append(d.isoformat())
            d -= timedelta(days=1)
        self.sessions.reverse()
        self.recent = self.sessions[-26:]
        self.store(256265, 20000, -20)
        self.store(260105, 50000, -50)
        # A falls hardest, then B, C, D; the rest fall like NIFTY; Z rises
        self.symbols = []
        for i, (name, move) in enumerate([("A", -4), ("B", -3.5), ("C", -3), ("D", -2.5), ("E", -1), ("F", -1),
                                          ("G", -1), ("H", -1), ("I", -1), ("Z", 2)]):
            self.store(1000 + i, 1000, move)
            self.symbols.append({"symbol": name, "spot_token": 1000 + i})
        patcher = mock.patch.object(td, "settings", lambda s=td.settings: {**s(), "min_breadth_stocks": 5})
        patcher.start()
        self.addCleanup(patcher.stop)

    def store(self, token, base, move):
        from backend.marketdata.candles import save_candles
        wide = base * 0.01
        save_candles(token, "day", [{"date": s, "open": base, "high": base + wide, "low": base - wide, "close": base,
                                     "volume": 10000} for s in self.sessions])
        rows = []
        for s in self.recent:
            closes = falling(base, move) if s == self.FALL else [base] * 37
            rows += [{**b, "date": b["ts"]} for b in day_bars(s, closes, width=base * 0.0002)]
        save_candles(token, "10minute", rows)

    def nifty(self):
        from backend.marketdata.candles import get_candles
        return get_candles(256265, "day", limit=5000)

    def run_it(self):
        from backend.backtest.engine import Funnel
        funnel = Funnel()
        return td.run(date(2026, 11, 2), date(2026, 11, 20), self.symbols, self.nifty(), funnel=funnel), funnel

    def test_shorts_the_index_and_the_three_weakest_stocks(self):
        trades, funnel = self.run_it()
        self.assertEqual({t["signal_ts"][:10] for t in trades}, {self.FALL})
        self.assertTrue(all(t["direction"] == "short" for t in trades))
        by = {}
        for t in trades:
            by.setdefault(t["setup"], []).append(t["symbol"])
        self.assertEqual(sorted(by[td.INDEX]), ["BANKNIFTY", "NIFTY"])
        self.assertEqual(sorted(by[td.STOCK]), ["A", "B", "C"])
        self.assertEqual(by[td.CONTROL], ["NIFTY"])
        self.assertEqual(funnel.counts["trend_days_down"], 1)
        self.assertEqual(funnel.counts["pool_stocks_with_10min_bars"], 10)
        self.assertTrue(all(t["breadth_pct"] == 90.0 for t in trades if t["setup"] != td.CONTROL))

    def test_the_days_own_daily_bar_is_never_used(self):
        before, _ = self.run_it()
        from backend.marketdata.candles import save_candles
        for token in [256265, 260105] + [s["spot_token"] for s in self.symbols]:
            save_candles(token, "day", [{"date": self.FALL, "open": 1, "high": 99999, "low": 1, "close": 5, "volume": 9}])
        after, _ = self.run_it()
        self.assertEqual(before, after)

    def test_full_backtest_summary_and_batch(self):
        from backend.backtest import batch, engine
        with mock.patch.object(engine, "fno_universe", return_value=self.symbols):
            run_id = engine.create_run("trend_day_proxy", "current", date(2026, 11, 2), date(2026, 11, 20),
                                       split_date=date(2026, 11, 10))
            s = engine.run_backtest(run_id, "trend_day_proxy", engine.available_rule_sets()["current"],
                                    date(2026, 11, 2), date(2026, 11, 20), split_date=date(2026, 11, 10))
            self.assertEqual(s["groups"]["shortlisted"]["n"], 5)                # the control stays out
            self.assertEqual(s["groups"]["shadow_setups"]["n"], 1)
            self.assertEqual(s["trend_days"]["All trend days"]["days"], 1)
            self.assertEqual(s["trend_days"]["Before the split"], {"days": 0})
            self.assertEqual(s["trend_days"]["After the split (the test)"]["trades"], 5)
            rows, _ = batch._run_rule("trend_day_proxy", date(2026, 11, 2), date(2026, 11, 20), None, lambda m: None)
        net = [r["pnl_r"] for r in rows]
        self.assertIsNone(batch.apply_costs("trend_day_proxy", rows))           # costs are already off
        self.assertEqual(net, [r["pnl_r"] for r in rows])

    def test_no_intraday_history_says_so(self):
        with self.db.get_db() as conn:
            conn.execute("DELETE FROM candles WHERE interval = '10minute'")
        with self.assertRaisesRegex(RuntimeError, "Download history"):
            self.run_it()


class WiringTests(IsolatedStateTestCase, unittest.TestCase):
    def test_offered_for_backtests_only(self):
        from backend.backtest import batch, engine
        from backend.routers.rule_backtests import RunRequest
        self.assertIn("trend_day_proxy", engine.SEGMENTS)
        self.assertIn("trend_day_proxy", dict(batch.JOBS))
        RunRequest(segment="trend_day_proxy", rule_set="current", start_date="2025-01-01", end_date="2026-12-01")

    def test_history_download_keeps_the_pool_and_fills_forward(self):
        from backend.backtest import data
        from backend.marketdata import ensure_marketdata_tables
        ensure_marketdata_tables()
        calls = []

        class Client:
            def historical_data(self, token, start, stop, interval, **kw):
                calls.append((token, interval, start, stop))
                return []
        stock = {"symbol": "A", "spot_token": 1}
        other = {"symbol": "B", "spot_token": 2}
        inst = {"NIFTY": {"instrument_token": 10}, "BANKNIFTY": {"instrument_token": 11}}
        from backend.marketdata.candles import save_candles
        save_candles(1, "10minute", [{"date": datetime(2026, 12, 14, 15, 15), "open": 1, "high": 1, "low": 1, "close": 1,
                                      "volume": 1}])
        with mock.patch.object(data, "fno_universe", return_value=[stock, other]), \
                mock.patch.object(data, "spot_instrument", side_effect=lambda n: inst.get(n)), \
                mock.patch("backend.signals.orb.liquid_universe", return_value=[stock]), \
                mock.patch.object(data, "REQUEST_GAP_SECONDS", 0), mock.patch.object(data._time, "sleep"), \
                mock.patch("backend.marketdata.candles.REQUEST_GAP_SECONDS", 0):
            data.backfill_for_backtests(Client())
        self.assertEqual({t for t, i, *_ in calls if i == "10minute"}, {1, 10, 11})
        self.assertIn(datetime(2026, 12, 14, 15, 15), [s for t, i, s, _ in calls if t == 1 and i == "10minute"])


if __name__ == "__main__":
    unittest.main()
