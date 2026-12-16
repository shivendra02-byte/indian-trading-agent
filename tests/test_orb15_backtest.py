"""Opening range 30 min, 15-minute entries (16 Dec 2026): signals, trades, point in time, wiring, history."""

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.backtest import orb15
from tests._support import IsolatedStateTestCase
from tradingagents.utils.market_calendar import is_trading_day

TIMES = [f"{(555 + 15 * i) // 60:02d}:{(555 + 15 * i) % 60:02d}" for i in range(25)]   # 09:15 … 15:15
DAY = "2026-11-20"


def bars_of(rows, day=DAY):
    """Rows of (open, high, low, close); the last one is repeated flat to the end of the day."""
    rows = list(rows) + [(rows[-1][3],) * 4] * (25 - len(rows))
    return [{"ts": f"{day}T{t}:00", "open": o, "high": h, "low": lo, "close": c, "volume": 1000}
            for t, (o, h, lo, c) in zip(TIMES, rows)]


def mirror(bars):
    """The same day upside down around 1000."""
    return [{**b, "open": 2000 - b["open"], "high": 2000 - b["low"], "low": 2000 - b["high"],
             "close": 2000 - b["close"]} for b in bars]


OPENING = [(1000, 1010, 995, 1002), (1002, 1008, 990, 1005)]        # range 990-1010
BREAK = (1005, 1016, 1004, 1015)
HOLD = (1015, 1018, 1009, 1014)                                      # back to 1010, closes above it


def cfg(**kw):
    return {**orb15.settings(), **kw}


class SignalTests(unittest.TestCase):
    def test_breakout_then_retest_both_sides(self):
        up = bars_of(OPENING + [BREAK, (1015, 1022, 1012, 1020), HOLD])
        for bars, side in ((up, 1), (mirror(up), -1)):
            got = orb15.find_signals(bars, cfg())
            self.assertEqual((got["side"], got["first"], got["retest"], got["after"]), (side, 2, 4, "retest"))

    def test_a_wick_beyond_the_range_is_not_a_breakout(self):
        self.assertIsNone(orb15.find_signals(bars_of(OPENING + [(1005, 1030, 1004, 1010)]), cfg()))

    def test_a_close_back_inside_ends_the_retest(self):
        got = orb15.find_signals(bars_of(OPENING + [BREAK, (1015, 1016, 1003, 1006), BREAK, HOLD]), cfg())
        self.assertEqual((got["first"], got["retest"], got["after"]), (2, None, "failed"))

    def test_no_retest_within_three_bars(self):
        away = (1020, 1025, 1015, 1022)
        got = orb15.find_signals(bars_of(OPENING + [BREAK, away, away, away, HOLD]), cfg())
        self.assertEqual((got["retest"], got["after"]), (None, "ran"))

    def test_cut_off(self):
        flat = (1005, 1008, 1002, 1005)
        # bar 16 is 13:15-13:30, the last one allowed to signal
        self.assertEqual(orb15.find_signals(bars_of(OPENING + [flat] * 14 + [BREAK]), cfg())["first"], 16)
        self.assertIsNone(orb15.find_signals(bars_of(OPENING + [flat] * 15 + [BREAK]), cfg()))
        late = orb15.find_signals(bars_of(OPENING + [flat] * 14 + [BREAK, HOLD]), cfg())
        self.assertIsNone(late["retest"])


class TradeTests(unittest.TestCase):
    def trade(self, rows, atr=100.0, **kw):
        bars = bars_of(rows)
        sig = orb15.find_signals(bars, cfg())
        return orb15.make_trade("X", orb15.FIRST, sig, bars, sig["first"], atr, 4.0, cfg(**kw))

    def test_target_stop_and_costs(self):
        t = self.trade(OPENING + [BREAK, (1015, 1080, 1014, 1075)])
        self.assertEqual((t["entry"], t["stop"], t["target"]), (1015, 990, 1065))
        self.assertEqual((t["exit_reason"], t["pnl_r_gross"]), ("target", 2.0))
        self.assertAlmostEqual(t["cost_r"], 2 * 4 / 1e4 * 1015 / 25, places=4)
        self.assertAlmostEqual(t["pnl_r"], 2.0 - t["cost_r"], places=4)
        self.assertEqual(self.trade(OPENING + [BREAK, (1015, 1016, 985, 986)])["pnl_r_gross"], -1.0)

    def test_wide_range_uses_its_middle(self):
        t = self.trade(OPENING + [BREAK, BREAK], atr=30.0)               # range 20 > 0.6 x 30
        self.assertEqual((t["stop"], t["stop_type"]), (1000, "middle of the range"))

    def test_out_at_1515_and_never_without_that_bar(self):
        bars = bars_of(OPENING + [BREAK, (1015, 1022, 1014, 1020)])
        sig = orb15.find_signals(bars, cfg())
        t = orb15.make_trade("X", orb15.FIRST, sig, bars, 2, 100.0, 4.0, cfg())
        self.assertEqual((t["exit_reason"], t["exit_ts"][11:16]), ("time_stop", "15:00"))
        self.assertIsNone(orb15.make_trade("X", orb15.FIRST, sig, bars[:20], 2, 100.0, 4.0, cfg()))
        self.assertIsNone(orb15.make_trade("X", orb15.FIRST, sig, bars[:3] + bars[4:], 2, 100.0, 4.0, cfg()))


class SummaryTests(unittest.TestCase):
    def test_a_day_counts_once(self):
        base = {"status": "closed", "setup": orb15.FIRST, "direction": "long", "after_breakout": "ran", "regime": None}
        rows = [{**base, "symbol": "A", "signal_ts": "2025-03-03T10:00:00", "pnl_r": 1.0},
                {**base, "symbol": "B", "signal_ts": "2025-03-03T10:00:00", "pnl_r": 0.0},
                {**base, "symbol": "NIFTY", "signal_ts": "2026-03-03T10:00:00", "pnl_r": -1.0}]
        s = orb15.day_summary(rows, "2026-01-01")
        before = s["First breakout, longs, before the split"]
        self.assertEqual((before["days"], before["trades"], before["avg_r_per_trade"]), (1, 2, 0.5))
        self.assertIsNone(before["margin_r"])
        self.assertEqual(s["First breakout, longs, after the split"]["total_r"], -1.0)
        self.assertEqual(s["First breakout, NIFTY and BANKNIFTY only"]["trades"], 1)
        self.assertEqual(s["Retest, shorts, after the split"], {"days": 0})
        self.assertIn("First breakout, longs", orb15.day_summary(rows))


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        self.save = save_candles
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, DAY))
        self.sessions, d = [], date(2026, 11, 20)
        while len(self.sessions) < 340:
            if is_trading_day(d):
                self.sessions.append(d.isoformat())
            d -= timedelta(days=1)
        self.sessions.reverse()
        for token, volume in ((256265, 0), (1, 5000), (2, 9000), (3, 100)):
            save_candles(token, "day", [{"date": s, "open": 1000, "high": 1020, "low": 980, "close": 1000,
                                         "volume": volume} for s in self.sessions])
            rows = bars_of(OPENING + [BREAK, HOLD, (1014, 1030, 1013, 1028)])
            save_candles(token, "15minute", [{**b, "date": b["ts"]} for b in rows])
        self.symbols = [{"symbol": n, "spot_token": t} for n, t in (("A", 1), ("B", 2), ("C", 3))]
        patcher = mock.patch.object(orb15, "settings", lambda s=orb15.settings: {**s(), "stocks": 2})
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_it(self):
        from backend.backtest.engine import Funnel
        from backend.marketdata.candles import get_candles
        funnel = Funnel()
        return orb15.run(date(2026, 11, 2), date(2026, 11, 20), self.symbols,
                         get_candles(256265, "day", limit=5000), funnel=funnel), funnel

    def test_both_versions_on_the_index_and_the_most_liquid_stocks(self):
        trades, funnel = self.run_it()
        for setup, ts in ((orb15.FIRST, "09:45"), (orb15.RETEST, "10:00")):
            mine = [t for t in trades if t["setup"] == setup]
            self.assertEqual(sorted(t["symbol"] for t in mine), ["A", "B", "NIFTY"])
            self.assertEqual({t["signal_ts"][11:16] for t in mine}, {ts})
        self.assertEqual(funnel.counts["breakouts_that_held_a_retest"], 3)
        index, stock = (next(t for t in trades if t["symbol"] == s) for s in ("NIFTY", "A"))
        self.assertAlmostEqual(stock["cost_r"], 2 * index["cost_r"], places=3)

    def test_the_days_own_daily_bar_is_never_used(self):
        before, _ = self.run_it()
        for token in (256265, 1, 2, 3):
            self.save(token, "day", [{"date": DAY, "open": 1, "high": 99999, "low": 1, "close": 5, "volume": 9}])
        self.assertEqual(before, self.run_it()[0])

    def test_full_run_keeps_the_retest_out_of_the_headline(self):
        from backend.backtest import engine
        split = date(2026, 11, 10)
        with mock.patch.object(engine, "fno_universe", return_value=self.symbols):
            run_id = engine.create_run("orb15_proxy", "current", date(2026, 11, 2), date(2026, 11, 20), split_date=split)
            s = engine.run_backtest(run_id, "orb15_proxy", engine.available_rule_sets()["current"],
                                    date(2026, 11, 2), date(2026, 11, 20), split_date=split)
        self.assertEqual(s["groups"]["shortlisted"]["n"], 3)
        self.assertEqual(s["groups"]["shadow_setups"]["n"], 3)
        self.assertEqual(s["orb15_days"]["Retest, longs, after the split"]["trades"], 3)
        self.assertEqual(s["stacked_signals"], 0)

    def test_no_history_says_so(self):
        with self.db.get_db() as conn:
            conn.execute("DELETE FROM candles WHERE interval = '15minute'")
        with self.assertRaisesRegex(RuntimeError, "Download history"):
            self.run_it()

    def test_history_download_fetches_15_minute_bars(self):
        from backend.backtest import data
        calls = []

        class Client:
            def historical_data(self, token, start, stop, interval, **kw):
                calls.append((token, interval))
                return []
        stock, other = {"symbol": "A", "spot_token": 901}, {"symbol": "B", "spot_token": 902}
        inst = {"NIFTY": {"instrument_token": 910}, "BANKNIFTY": {"instrument_token": 911}}
        with mock.patch.dict(data.PROGRESS), mock.patch.object(data, "fno_universe", return_value=[stock, other]), \
                mock.patch.object(data, "spot_instrument", side_effect=inst.get), \
                mock.patch("backend.signals.orb.liquid_universe", return_value=[stock]), \
                mock.patch.object(data, "REQUEST_GAP_SECONDS", 0), mock.patch.object(data._time, "sleep"):
            data.backfill_for_backtests(Client())
        self.assertEqual({t for t, i in calls if i == "15minute"}, {901, 910, 911})


class WiringTests(unittest.TestCase):
    def test_on_the_page_but_not_in_the_all_setups_batch(self):
        from backend.backtest import batch, engine
        from backend.routers.rule_backtests import RunRequest
        self.assertIn("orb15_proxy", engine.SEGMENTS)
        self.assertNotIn("orb15_proxy", dict(batch.JOBS))
        RunRequest(segment="orb15_proxy", rule_set="current", start_date="2025-01-01", end_date="2026-12-15")


if __name__ == "__main__":
    unittest.main()
