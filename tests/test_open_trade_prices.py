"""Open trades keep getting prices after their contract rolls, and a missing feed is reported
(17 Dec 2026: CRUDEOILM December shorts had no bar after 14 Dec and never reached their exit)."""

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from tests._support import LineUpBeforeDec21, IsolatedStateTestCase

DEC, JAN = 1001, 1002
NOW = datetime(2026, 12, 17, 12, 5)
SYNCED = datetime(2026, 12, 17, 12, 0)


def bars(first: datetime, last: datetime, price=5000.0):
    from backend.scheduler import bar_ends
    out, d = [], first.date()
    while d <= last.date():
        t = datetime.combine(d, datetime.min.time()).replace(hour=9)
        for _ in bar_ends("MCX", "60minute", d):
            if first <= t <= last:
                out.append({"date": t, "open": price, "high": price + 5, "low": price - 5, "close": price,
                            "volume": 10, "oi": 1})
            t += timedelta(hours=1)
        d += timedelta(days=1)
    return out


class Kite:
    def __init__(self):
        self.asked = []

    def historical_data(self, token, start, stop, interval, continuous=False, oi=False):
        self.asked.append((token, interval))
        return bars(start, stop)


def record(**over):
    row = {"segment": "mcx", "symbol": "CRUDEOILM", "instrument_token": DEC, "exchange": "MCX",
           "signal_date": "2026-12-11", "signal_ts": "2026-12-11T20:00:00", "setup": "breakout", "direction": "short",
           "decision": "approved", "entry": 5000.0, "stop": 5100.0, "target": 4700.0, "atr": 40.0,
           "entry_date": "2026-12-11", "fill_until": "2026-12-11T23:00:00", "time_stop_date": "2026-12-15",
           "extra": {"tradingsymbol": "CRUDEOILM26DECFUT", "expiry": "2026-12-18", "value_per_point": 10, "lots": 1}}
    extra = {**row["extra"], **over.pop("extra", {})}
    return {**row, **over, "extra": extra}


class Base(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.marketdata import candles, jobs
        from backend.marketdata.store import ensure_marketdata_tables
        ensure_marketdata_tables()
        self.jobs = jobs
        jan = {"instrument_token": JAN}
        for p in (mock.patch.object(jobs, "active_future",
                                    side_effect=lambda n, segment=None, today=None: jan if n == "CRUDEOILM" else None),
                  mock.patch.object(jobs, "spot_instrument", return_value=None),
                  mock.patch.object(jobs, "fno_universe", return_value=[]),
                  mock.patch.object(jobs, "_min_daily_bars", return_value=0),
                  mock.patch.object(candles, "REQUEST_GAP_SECONDS", 0)):
            p.start()
            self.addCleanup(p.stop)

    def add(self, *rows):
        from backend.journal.store import add_records
        add_records(list(rows))

    def store(self, last, token=DEC):
        from backend.marketdata.candles import completed, save_candles
        rows = bars(datetime(2026, 12, 10, 9), last)
        save_candles(token, "60minute", completed(rows, "60minute", "MCX", NOW))

    def planned(self, day=date(2026, 12, 17)):
        return [(p["token"], p["interval"], p["exchange"]) for p in self.jobs.build_sync_plan(day)]


class SyncPlanTests(Base):
    def test_rolled_contract_stays_until_expiry(self):
        self.assertNotIn((DEC, "60minute", "MCX"), self.planned())
        self.add(record())
        self.assertEqual(self.planned().count((DEC, "60minute", "MCX")), 1)
        self.assertEqual(self.planned(date(2026, 12, 18)).count((DEC, "60minute", "MCX")), 1)
        self.assertNotIn((DEC, "60minute", "MCX"), self.planned(date(2026, 12, 19)))

    def test_shadow_yes_closed_and_cash_no_active_once(self):
        from backend.journal.store import list_records, update_record
        self.add(record(symbol="A", instrument_token=1, decision="soft_rejected"),
                 record(symbol="B", instrument_token=2),
                 record(symbol="C", instrument_token=3, segment="cash_swing", exchange="NSE"),
                 record(symbol="D", instrument_token=JAN),
                 record(symbol="E", instrument_token=5, segment="stock_futures", exchange="NFO",
                        extra={"bar_interval": "10minute", "expiry": "2026-12-29"}))
        update_record(next(r["id"] for r in list_records() if r["symbol"] == "B"), {"track_status": "closed"})
        plan = self.planned()
        self.assertIn((1, "60minute", "MCX"), plan)
        self.assertIn((5, "10minute", "NSE"), plan)
        self.assertEqual(plan.count((JAN, "60minute", "MCX")), 1)
        self.assertFalse({2, 3} & {t for t, _, _ in plan})

    def test_momentum_position_contract(self):
        from backend.db import get_db
        from backend.momentum.book import ensure_tables
        ensure_tables()
        with get_db() as conn:
            conn.execute("INSERT INTO momentum_positions (symbol, side, tradingsymbol, token, entry_ts, status) "
                         "VALUES ('TCS', 'long', 'TCS26DECFUT', 77, '2026-12-14T10:15:00', 'open')")
        self.assertIn((77, "60minute", "NSE"), self.planned())

    def test_sync_fills_the_gap_and_the_tracker_closes_the_trade(self):
        from backend.journal import tracker
        from backend.journal.store import list_records
        self.add(record())
        self.store(datetime(2026, 12, 14, 23))

        class Today(date):
            @classmethod
            def today(cls):
                return cls(2026, 12, 17)
        # 21 Dec 2026: the sync plan also reads the clock (contract expiry), so pin it like the tracker's
        with mock.patch.object(tracker, "date", Today), mock.patch.object(self.jobs, "_now", return_value=NOW):
            tracker.track_open_records()
            self.assertEqual(list_records()[0]["track_status"], "open")      # the bug: stuck without prices
            result = self.jobs.candle_sync(Kite(), intervals=("60minute",), exchanges=("MCX",), now=NOW)
            self.assertEqual(result["errors"], [])
            tracker.track_open_records()
        rec = list_records()[0]
        self.assertEqual(rec["track_status"], "closed")
        self.assertEqual(rec["exit_ts"][:10], "2026-12-15")


class WarningTests(Base):
    def warn(self, synced=SYNCED, status="sent"):
        from backend.journal import panel
        from backend.marketdata.open_trades import warn_missing_prices
        with mock.patch.object(panel, "_send", return_value=status) as send:
            warn_missing_prices("MCX", "60minute", synced)
        return [c[0][0] for c in send.call_args_list]

    def test_once_a_day_per_contract(self):
        self.add(record(), record(signal_ts="2026-12-11T13:00:00"))
        self.store(datetime(2026, 12, 14, 23))
        sent = self.warn()
        self.assertEqual(len(sent), 1)
        self.assertIn("CRUDEOILM26DECFUT", sent[0])
        self.assertIn("14 Dec 23:00", sent[0])
        self.assertEqual(self.warn(SYNCED + timedelta(hours=1)), [])
        self.assertEqual(len(self.warn(datetime(2026, 12, 18, 11))), 1)

    def test_failed_send_is_retried(self):
        self.add(record())
        self.store(datetime(2026, 12, 14, 23))
        self.assertEqual(len(self.warn(status="failed: timeout")), 1)
        self.assertEqual(len(self.warn()), 1)

    def test_one_missing_bar_is_tolerated_two_are_not(self):
        self.add(record())
        self.store(datetime(2026, 12, 17, 10))           # the 11:00 bar is missing
        self.assertEqual(self.warn(), [])
        self.assertEqual(len(self.warn(SYNCED + timedelta(hours=1))), 1)

    def test_night_is_not_a_gap(self):
        self.add(record())
        self.store(datetime(2026, 12, 16, 23))
        self.assertEqual(self.warn(datetime(2026, 12, 17, 10)), [])

    def test_only_trades_you_were_told_about(self):
        from backend.journal.store import list_records, set_user_action
        self.add(record(decision="soft_rejected"))
        self.store(datetime(2026, 12, 14, 23))
        self.assertEqual(self.warn(), [])
        rid = list_records()[0]["id"]
        set_user_action(rid, "taken", fill_price=5000)
        self.assertEqual(len(self.warn()), 1)

    def test_your_own_exit_or_skip_ends_it(self):
        from backend.journal.store import list_records, set_user_action
        self.add(record())
        self.store(datetime(2026, 12, 14, 23))
        rid = list_records()[0]["id"]
        set_user_action(rid, "taken", fill_price=5000, exit_price=4950)
        self.assertEqual(self.warn(), [])
        set_user_action(rid, "skipped")
        self.assertEqual(self.warn(), [])

    def test_expired_contract_says_so_once(self):
        self.add(record())
        self.store(datetime(2026, 12, 14, 23))
        sent = self.warn(datetime(2026, 12, 21, 12))
        self.assertIn("expired on 18 Dec", sent[0])
        self.assertEqual(self.warn(datetime(2026, 12, 22, 12)), [])

    def test_my_futures_trade(self):
        from backend.db import get_db
        from backend.my_trades import ensure_table
        ensure_table()
        with get_db() as conn:
            conn.execute(
                "INSERT INTO my_trades (symbol, exchange, contract, instrument_token, expiry, direction, lots, "
                "entry_price, entry_time, initial_stop, interval, atr_period, breakeven_at_r, breakeven_lock_r, "
                "trail_start_r, trail_atr) VALUES ('GOLDM', 'MCX', 'GOLDM27JANFUT', 9, '2027-01-05', 'long', 1, "
                "100, '2026-12-16T12:00:00', 90, '60minute', 14, 1, 0, 1, 2)")
        self.assertIn("No price has been stored yet", self.warn()[0])

    def test_scheduler_runs_it_after_the_sync(self):
        from backend import scheduler as sched
        s = sched.MarketDataScheduler()
        with mock.patch("backend.marketdata.open_trades.warn_missing_prices",
                        return_value={"status": "ok", "warned": {"X": "sent"}}) as w:
            s._missing_prices("MCX", "60minute", SYNCED, NOW)
        w.assert_called_once_with("MCX", "60minute", SYNCED)
        self.assertEqual(s.last_results["missing_prices:MCX:60minute"]["warned"], {"X": "sent"})


if __name__ == "__main__":
    unittest.main()
