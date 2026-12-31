"""Old candles after a split or bonus (31 Dec 2026, from TECHM's 1:1 bonus)."""

import unittest
from datetime import datetime, timedelta
from unittest import mock

from backend.marketdata import splits
from tests._support import IsolatedStateTestCase

HOURS = ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]
DAYS = ["2026-11-23", "2026-11-24", "2026-11-25", "2026-11-26", "2026-11-27", "2026-11-30", "2026-12-01"]
EX = "2026-11-30"
NOW = datetime(2026, 11, 30, 11, 20)


def bars(level, interval="60minute", days=DAYS):
    """``level(day)`` = that day's price; every bar opens and closes near it."""
    out = []
    for d in days:
        for h in (HOURS if interval != "day" else ["00:00"]):
            p = level(d)
            out.append({"date": datetime.fromisoformat(f"{d}T{h}:00"), "open": p, "high": p * 1.01, "low": p * .99, "close": p, "volume": 1000})
    return out


def raw(d):                      # as the sync stored it: old price before the event, new price from it on
    return 1800.0 if d < EX else 900.0


def adjusted(_):
    return 900.0


class Kite:
    def __init__(self, level):
        self.level, self.calls = level, 0

    def historical_data(self, token, start, stop, interval, continuous=False, oi=False):
        self.calls += 1
        return [b for b in bars(self.level, interval) if start <= b["date"] <= stop]


class Base(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.marketdata.candles import save_candles
        splits.ensure_tables()
        with self.db.get_db() as conn:
            conn.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                (1, "NSE", "NSE", "TECHM", "TECH MAHINDRA", "EQ", None, 0, 1, .05, "2026-11-30"),
                (9, "NFO", "NFO-FUT", "TECHM26DECFUT", "TECHM", "FUT", "2026-12-29", 0, 600, .05, "2026-11-30")])
        self.save = lambda tok, iv, level, until=NOW: save_candles(tok, iv, [b for b in bars(level, iv) if b["date"] < until])
        self.save(1, "60minute", raw)
        self.save(1, "day", raw, datetime(2026, 11, 28))          # today's daily bar isn't in yet
        self.save(9, "60minute", raw)

    def closes(self, token, interval):
        from backend.marketdata.candles import get_candles
        return {round(b["close"]) for b in get_candles(token, interval)}

    def check(self, kite, now=NOW):
        return splits.check(kite, [("TECHM", 1)], now, sleep=lambda s: None)


class SplitTests(Base):
    def test_every_stored_series_comes_back_at_the_new_price(self):
        got = self.check(Kite(adjusted))
        self.assertEqual(got["adjusted"], ["TECHM 2026-11-30 x0.5"])
        for token, interval in ((1, "60minute"), (1, "day"), (9, "60minute")):
            self.assertEqual(self.closes(token, interval), {900}, (token, interval))
        self.assertEqual(splits.adjusted_days("TECHM"), [(EX, 0.5)])
        kite = Kite(adjusted)
        self.check(kite)
        self.assertEqual(kite.calls, 0)                                   # nothing left to do

    def test_kite_not_adjusted_yet_is_tried_again_and_the_stock_waits(self):
        late = Kite(raw)
        self.assertEqual(self.check(late)["checking"], ["TECHM"])
        self.assertIn("waiting for adjusted prices", splits.waiting("TECHM"))
        self.assertEqual(self.closes(1, "60minute"), {1800, 900})
        self.assertEqual(self.check(Kite(adjusted), NOW + timedelta(hours=1))["adjusted"], ["TECHM 2026-11-30 x0.5"])
        self.assertIsNone(splits.waiting("TECHM"))

    def test_a_real_crash_is_kept(self):
        crash = lambda d: 300.0 if d < EX else 231.0                      # -23%, like PATANJALI: no usual ratio
        with self.db.get_db() as conn:
            conn.execute("DELETE FROM candles")
        self.save(1, "60minute", crash)
        self.check(Kite(crash))
        self.assertIsNone(splits.waiting("TECHM"))                        # scanned as before
        got = self.check(Kite(crash), NOW + timedelta(days=11))
        self.assertEqual((got["real"], self.closes(1, "60minute"), splits.adjusted_days("TECHM")), (1, {300, 231}, []))

    def test_last_old_bar_already_stored_at_the_new_price(self):
        with self.db.get_db() as conn:                                    # the sync asks for the last bar again
            conn.execute("UPDATE candles SET open = 900, high = 909, low = 891, close = 900 WHERE instrument_token = 1 AND "
                         "((interval = '60minute' AND ts = '2026-11-27T15:15:00') OR (interval = 'day' AND ts LIKE '2026-11-27%'))")
        self.check(Kite(adjusted))
        self.assertEqual(splits.adjusted_days("TECHM"), [(EX, 0.5)])
        self.assertEqual(self.closes(9, "60minute"), {900})

    def test_a_short_download_never_replaces_the_stored_bars(self):
        kite = Kite(adjusted)
        kite.historical_data = lambda *a, **k: bars(adjusted)[-3:]
        self.check(kite)
        self.assertEqual(self.closes(1, "60minute"), {1800, 900})

    def test_two_events_are_measured_apart(self):
        two = lambda d: 3600.0 if d < "2026-11-25" else raw(d)
        with self.db.get_db() as conn:
            conn.execute("DELETE FROM candles")
        self.save(1, "60minute", two)
        self.check(Kite(adjusted))
        self.assertEqual(splits.adjusted_days("TECHM"), [("2026-11-25", 0.5), (EX, 0.5)])
        self.assertEqual((splits.factor("TECHM", "2026-11-24T10:15"), splits.factor("TECHM", "2026-11-26"), splits.factor("TECHM", EX)),
                         (.25, .5, 1))


class UseTests(Base):
    def test_the_sync_runs_it_and_a_failure_never_fails_the_sync(self):
        from backend.marketdata import jobs
        plan = [{"label": "TECHM", "token": 1, "interval": "60minute", "exchange": "NSE", "lookback_days": 5, "continuous": False, "oi": False}]
        with mock.patch.object(jobs, "build_sync_plan", return_value=plan), mock.patch("backend.marketdata.candles._time.sleep"), \
                mock.patch.object(splits._time, "sleep"):
            with mock.patch.object(splits, "check", side_effect=ValueError("x")):
                got = jobs.candle_sync(Kite(adjusted), now=NOW)
            self.assertEqual((got["status"], got["splits"]), ("ok", {"error": "ValueError"}))
            with mock.patch.object(splits, "check", return_value={"adjusted": ["TECHM"], "checking": [], "left": 0}) as check:
                got = jobs.candle_sync(Kite(adjusted), now=NOW)
        self.assertEqual((check.call_args[0][1], got["splits"]["adjusted"]), ([("TECHM", 1)], ["TECHM"]))

    def test_an_open_trade_keeps_its_price_level(self):
        from backend.journal import tracker
        self.check(Kite(adjusted))
        rec = {"id": 1, "segment": "stock_futures", "exchange": "NFO", "symbol": "TECHM", "instrument_token": 9, "direction": "long",
               "entry": 1800.0, "stop": 1700.0, "target": 2000.0, "atr": 20.0, "signal_ts": "2026-11-26T10:15:00",
               "fill_until": "2026-11-26T13:15:00", "time_stop_date": "2026-12-10", "extra": {"exit_rule": {"mode": "breakeven_trail", "trail_atr": 1.5}}, "setup": "sweep_range"}
        with mock.patch("backend.journal.panel.stop_move_alert") as alert:
            got = tracker.track_record(rec)
        self.assertEqual((got["track_status"], got["fill_price"]), ("open", 1800.0))     # was: stopped out at 900
        self.assertEqual((got["extra"]["stop_now"]["level"], got["extra"]["stop_now"]["last_close"]), (850, 900))
        alert.assert_not_called()


if __name__ == "__main__":
    unittest.main()
