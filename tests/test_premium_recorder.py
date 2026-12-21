"""Real option premium recording (4 Dec 2026): which strikes are recorded, the daily download
with a fake Kite client, catch-up days, and pricing an index trade on the recorded option."""

import unittest
from datetime import date, datetime, timedelta

from tests._support import IsolatedStateTestCase

DAY = date(2026, 12, 3)            # a Thursday, NSE open
EXPIRIES = ("2026-12-08", "2026-12-15", "2026-12-22")


def bars_5m(day, start_price, step=2.0, n=75):
    t = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15)
    out = []
    for i in range(n):
        p = start_price + step * i
        out.append({"date": t + timedelta(minutes=5 * i), "open": p, "high": p + 1, "low": p - 1, "close": p,
                    "volume": 100, "oi": 1000})
    return out


class FakeKite:
    def __init__(self):
        self.calls = []

    def historical_data(self, token, start, end, interval, continuous=False, oi=False):
        self.calls.append((token, start, end, interval))
        return bars_5m(start.date(), 100.0 + token % 100, step=1.0)


class PremiumRecorderTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        rows = [(256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-12-03")]
        token = 1000
        for exp in EXPIRIES:
            for strike in range(23500, 24501, 50):
                for kind in ("CE", "PE"):
                    token += 1
                    rows.append((token, "NFO", "NFO-OPT", f"NIFTY{exp}{strike}{kind}", "NIFTY", kind, exp, float(strike),
                                 65, 0.05, "2026-12-03"))
        with self.db.get_db() as conn:
            conn.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)
        # NIFTY 5-minute bars: 23,950 → 24,098 during the day
        save_candles(256265, "5minute", bars_5m(DAY, 23950.0))

    def test_record_day_also_stores_the_index_future(self):
        # 21 Dec 2026: the active NIFTY future's 5-minute bars (VWAP + volume for the v2 books)
        from backend.options.premium_recorder import (futures_bars, futures_recorded_days, record_day, settings,
                                                      status)
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (9001, "NFO", "NFO-FUT", "NIFTY26DECFUT", "NIFTY", "FUT", "2026-12-29", 0, 65, 0.05,
                          "2026-12-03"))
        cfg = {**settings(), "strikes_each_side": 1, "expiries": 1, "symbols": ["NIFTY"]}
        kite = FakeKite()
        out = record_day(kite, DAY, cfg, now=datetime(2026, 12, 3, 16, 0), sleep=lambda s: None)
        self.assertEqual(out["futures"][0]["status"], "ok")
        self.assertEqual(kite.calls[0][0], 9001)
        self.assertIn(DAY.isoformat(), futures_recorded_days("NIFTY"))
        self.assertEqual(len(futures_bars("NIFTY", DAY.isoformat())), 75)
        self.assertEqual(status()["futures_days"], 1)
        again = record_day(kite, DAY, cfg, now=datetime(2026, 12, 3, 16, 5), sleep=lambda s: None)
        self.assertNotIn("futures", again)

    def test_strike_band(self):
        from backend.options.premium_recorder import strike_band
        self.assertEqual(strike_band(23960, 24040, 50, 2), [23850.0, 23900.0, 23950.0, 24000.0, 24050.0, 24100.0, 24150.0])

    def test_plan_covers_the_day_range_for_the_two_nearest_expiries(self):
        from backend.options.premium_recorder import plan_day, settings
        cfg = {**settings(), "strikes_each_side": 2, "expiries": 2}
        plan = plan_day("NIFTY", DAY, cfg)
        self.assertEqual(plan["status"], "ok")
        self.assertEqual([e["expiry"] for e in plan["expiries"]], ["2026-12-08", "2026-12-15"])
        self.assertEqual(plan["strikes"], [23800.0, 24200.0])
        self.assertEqual(len(plan["expiries"][0]["contracts"]), 9 * 2)     # 9 strikes x CE/PE

    def test_record_day_stores_bars_and_contracts_and_is_not_redone(self):
        from backend.marketdata.candles import count_stored
        from backend.options.premium_recorder import record_day, recorded_days, settings, status
        cfg = {**settings(), "strikes_each_side": 1, "expiries": 1, "symbols": ["NIFTY"]}
        kite = FakeKite()
        out = record_day(kite, DAY, cfg, now=datetime(2026, 12, 3, 16, 0), sleep=lambda s: None)
        res = out["results"][0]
        self.assertEqual((res["status"], res["expiry"]), ("ok", "2026-12-08"))
        self.assertEqual(res["contracts"], 7 * 2)                    # 23,850 … 24,150
        self.assertEqual(len(kite.calls), 14)
        self.assertEqual(kite.calls[0][3], "5minute")
        self.assertEqual(count_stored(kite.calls[0][0], "5minute"), 75)
        self.assertIn(DAY.isoformat(), recorded_days("NIFTY"))
        again = record_day(kite, DAY, cfg, now=datetime(2026, 12, 3, 16, 5), sleep=lambda s: None)
        self.assertEqual(again["results"][0]["status"], "already recorded")
        self.assertEqual(len(kite.calls), 14)
        st = status()
        self.assertEqual((st["days_recorded"], st["bars"]), (1, 14 * 75))

    def test_due_days_today_after_the_close_and_missed_days(self):
        from backend.options.premium_recorder import due_days, settings
        cfg = {**settings(), "catchup_days": 2, "symbols": ["NIFTY"]}
        self.assertEqual(due_days(datetime(2026, 12, 3, 12, 0), cfg), [date(2026, 12, 1), date(2026, 12, 2)])
        self.assertEqual(due_days(datetime(2026, 12, 3, 16, 0), cfg),
                         [date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)])

    def test_trade_is_priced_on_the_recorded_atm_option(self):
        from backend.options.premium_recorder import premium_result, record_day, settings
        cfg = {**settings(), "strikes_each_side": 1, "expiries": 1, "symbols": ["NIFTY"]}
        record_day(FakeKite(), DAY, cfg, now=datetime(2026, 12, 3, 16, 0), sleep=lambda s: None)
        # long at 24,000 (ATM 24,000 CE), stop 23,980: 20 points of index risk → 1R = 0.5 x 20 = 10 premium points
        res = premium_result("NIFTY", "long", 24000.0, 23980.0, "2026-12-03T10:00:00", "2026-12-03T10:50:00",
                             {"assumed_delta": 0.5, "lot_size": 65})
        self.assertIsNotNone(res)
        self.assertIn("24000CE", res["option"])
        self.assertAlmostEqual(res["premium_exit"] - res["premium_entry"], 10.0)    # fake bars rise 1 point per bar
        self.assertEqual(res["premium_r"], 1.0)
        self.assertEqual(res["premium_inr_per_lot"], 650)
        self.assertIsNone(premium_result("NIFTY", "long", 26000.0, 25980.0, "2026-12-03T10:00:00",
                                         "2026-12-03T10:50:00", {"assumed_delta": 0.5}))


class PremiumSchedulerTests(IsolatedStateTestCase, unittest.TestCase):
    def test_runs_after_the_close_once_and_not_in_the_morning(self):
        from unittest import mock
        from backend.scheduler import MarketDataScheduler
        sched = MarketDataScheduler()
        with mock.patch("backend.brokers.kite.get_kite_status", return_value={"connected_today": True}), \
                mock.patch("backend.options.premium_recorder.run", return_value={"status": "ok", "complete": True}) as run:
            self.assertEqual(sched._premium_recording(datetime(2026, 12, 3, 9, 30)), [])      # trading day, before 15:45
            self.assertEqual(sched._premium_recording(datetime(2026, 12, 3, 16, 0)), ["options:premiums"])
            self.assertEqual(sched._premium_recording(datetime(2026, 12, 3, 17, 0)), [])      # done for today
            self.assertEqual(run.call_count, 1)


class PremiumSummaryTests(unittest.TestCase):
    def test_index_r_next_to_premium_r(self):
        from backend.backtest.engine import premium_summary
        closed = [{"setup": "opt_orb", "direction": "long", "pnl_r": 2.0, "premium_r": 1.2, "premium_inr_per_lot": 500,
                   "premium_move_pct": 20.0},
                  {"setup": "opt_orb", "direction": "long", "pnl_r": -1.0, "premium_r": -1.4,
                   "premium_inr_per_lot": -600, "premium_move_pct": -25.0},
                  {"setup": "opt_orb", "direction": "short", "pnl_r": 1.0}]
        s = premium_summary(closed)
        self.assertEqual((s["closed_trades"], s["with_premiums"]), (3, 2))
        self.assertEqual(s["all"]["index_avg_r"], 0.5)
        self.assertEqual(s["all"]["premium_avg_r"], -0.1)
        self.assertEqual(s["all"]["premium_inr_per_lot"], -100)
        self.assertEqual(list(s["by_setup"]), ["opt_orb long"])

    def test_nifty_options_batch_headline_is_not_empty(self):
        from backend.backtest.engine import _nifty_option_setups
        # 21 Dec 2026: the two old books + the eight v2 pullback books (opt_orb dropped)
        self.assertEqual(len(_nifty_option_setups()), 10)


if __name__ == "__main__":
    unittest.main()
