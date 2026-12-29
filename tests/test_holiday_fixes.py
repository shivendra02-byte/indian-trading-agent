"""Fixes asked on 24 Nov 2026 (an NSE holiday, MCX evening only)."""

import unittest
from unittest import mock
from datetime import date, datetime

from tests._support import IsolatedStateTestCase, RetiredDec22On

HOLIDAY = datetime(2026, 11, 24, 10, 30)     # Guru Nanak Jayanti: NSE shut, MCX evening only


class HolidayRunNowTests(RetiredDec22On, IsolatedStateTestCase, unittest.TestCase):
    def test_swing_run_now_on_holiday_reuses_the_last_sessions_scan(self):
        from backend.signals import cash_swing
        cash_swing.ensure_scan_tables()
        run_id = cash_swing._start_run("2026-11-23", datetime(2026, 11, 23, 15, 50))
        cash_swing._finish_run(run_id, "ok", {})
        out = cash_swing.run_scan(now=HOLIDAY, force=True)
        self.assertEqual(out["status"], "skipped")
        self.assertEqual(out["run_id"], run_id)
        self.assertIn("2026-11-23 already ran", out["reason"])

    def test_swing_without_force_still_skips_holidays(self):
        from backend.signals import cash_swing
        out = cash_swing.run_scan(now=HOLIDAY)
        self.assertEqual(out["reason"], "not an NSE trading day")

    def test_futures_run_now_on_holiday_says_when_the_next_scan_is(self):
        from backend.signals.fno import run_hourly_scan
        out = run_hourly_scan("nse", now=HOLIDAY, force=True)
        self.assertEqual(out["status"], "skipped")
        self.assertIn("NSE closed today (Guru Nanak Jayanti)", out["reason"])
        self.assertIn("Wed 25 Nov 10:15", out["reason"])

    def test_mcx_before_the_evening_session_says_when_the_first_bar_closes(self):
        from backend.signals.fno import run_hourly_scan
        out = run_hourly_scan("mcx", now=HOLIDAY, force=True)
        self.assertIn("morning session closed today", out["reason"])
        self.assertIn("first bar closes at 18:00", out["reason"])


class MomentumSideSwitchTests(IsolatedStateTestCase, unittest.TestCase):
    def test_short_switch_overrides_config_and_resets(self):
        from backend.momentum import book
        self.assertFalse(book.settings()["short_enabled"])          # YAML default
        out = book.set_side("short", True)
        self.assertTrue(out["short_enabled"])
        self.assertTrue(book.status()["short_enabled"])
        book.set_side("short", None)
        self.assertFalse(book.settings()["short_enabled"])

    def test_unknown_side_rejected(self):
        from backend.momentum import book
        with self.assertRaises(ValueError):
            book.set_side("both", True)


class SensexFuturesTests(IsolatedStateTestCase, unittest.TestCase):
    def _kite(self, with_bse=True):
        from datetime import date
        from tests.test_marketdata import FakeKite

        class Kite(FakeKite):
            def instruments(self, exchange=None):
                if exchange == "BFO":
                    if not with_bse:
                        raise RuntimeError("BFO dump unavailable")
                    return [{"instrument_token": 801, "exchange": "BFO", "segment": "BFO-FUT",
                             "tradingsymbol": "SENSEX26DECFUT", "name": "SENSEX", "instrument_type": "FUT",
                             "expiry": date(2026, 12, 24), "strike": 0, "lot_size": 20, "tick_size": 0.05},
                            {"instrument_token": 802, "exchange": "BFO", "segment": "BFO-OPT",
                             "tradingsymbol": "SENSEX26DEC80000CE", "name": "SENSEX", "instrument_type": "CE",
                             "expiry": date(2026, 12, 24), "strike": 80000, "lot_size": 20, "tick_size": 0.05}]
                if exchange == "BSE":
                    return [{"instrument_token": 265, "exchange": "BSE", "segment": "INDICES",
                             "tradingsymbol": "SENSEX", "name": "SENSEX", "instrument_type": "EQ", "expiry": "",
                             "strike": 0, "lot_size": 0, "tick_size": 0}]
                return super().instruments(exchange)
        return Kite()

    def test_sensex_future_and_spot_are_kept_and_tradeable_in_my_trades(self):
        from backend import my_trades
        from backend.marketdata.instruments import refresh_instruments, spot_instrument
        summary = refresh_instruments(self._kite())
        self.assertEqual(summary["counts"].get("BFO-FUT"), 1)
        self.assertEqual(summary["counts"].get("BFO-OPT"), 1)        # SENSEX options kept for the intraday spread scan (24 Nov 2026)
        self.assertEqual(spot_instrument("SENSEX")["instrument_token"], 265)
        with mock.patch("backend.marketdata.instruments._today", return_value=date(2026, 11, 24)):   # before the stub's expiry
            rows = my_trades.contracts("SENSEX", "BFO")
        self.assertEqual([r["contract"] for r in rows], ["SENSEX26DECFUT"])
        self.assertEqual(rows[0]["point_value"], 20)

    def test_missing_bse_dump_keeps_the_rest_of_the_master(self):
        from backend.marketdata.instruments import refresh_instruments
        summary = refresh_instruments(self._kite(with_bse=False))
        self.assertGreater(summary["counts"]["NFO-FUT"], 100)
        self.assertNotIn("BFO-FUT", summary["counts"])


BNF_ROWS = [{"contract": "BANKNIFTY26DECFUT", "expiry": "2026-12-29", "lot_size": 30, "instrument_token": 333,
             "active": True, "point_value": 30}]


class TenMinuteKite:
    """Kite stub: BANKNIFTY futures 10-minute bars, 20 Nov and 23 Nov, falling steadily, plus a
    bogus bar stamped 15:35 (after the close)."""
    def __init__(self):
        self.calls = 0

    def historical_data(self, token, start, stop, interval, continuous=False, oi=False):
        from datetime import date, timedelta
        self.calls += 1
        rows = []
        for day in (date(2026, 11, 20), date(2026, 11, 23)):
            t, price = datetime.combine(day, datetime.min.time()).replace(hour=9, minute=15), 64600.0
            while t.hour < 15 or (t.hour == 15 and t.minute <= 35):
                price -= 10
                rows.append({"date": t, "open": price + 10, "high": price + 40, "low": price - 30, "close": price,
                             "volume": 100})
                t += timedelta(minutes=10)
        return [r for r in rows if start <= r["date"] <= stop]


class MyTradesFetchTests(IsolatedStateTestCase, unittest.TestCase):
    def _add(self, **kw):
        from backend import my_trades
        data = {"symbol": "BANKNIFTY", "direction": "short", "lots": 1, "entry_price": 64500,
                "initial_stop": 65000, "entry_time": "2026-11-23T09:40", "interval": "10minute", **kw}
        return my_trades.add_trade(data, BNF_ROWS, client=kw.pop("client", None) or TenMinuteKite())

    def test_adding_a_past_trade_fetches_its_bars_and_follows_it(self):
        t = self._add()
        self.assertIsNotNone(t["last_close"])
        self.assertEqual(t["last_bar_ts"][11:16], "15:25")          # the 15:35 bar is ignored
        self.assertIsNotNone(t["atr"])
        self.assertLess(t["best_close"], 64500)
        self.assertIsNone(t["data_note"])

    def test_not_logged_in_says_so(self):
        from backend import my_trades
        data = {"symbol": "BANKNIFTY", "direction": "short", "lots": 1, "entry_price": 64500,
                "initial_stop": 65000, "entry_time": "2026-11-23T09:40", "interval": "10minute"}
        t = my_trades.add_trade(data, BNF_ROWS)                     # no Kite login in tests
        self.assertIsNone(t["last_close"])
        self.assertEqual(t["data_note"], "Log in to Kite to fetch bars")

    def test_recalculate_fetches_then_follows(self):
        from backend import my_trades
        data = {"symbol": "BANKNIFTY", "direction": "short", "lots": 1, "entry_price": 64500,
                "initial_stop": 65000, "entry_time": "2026-11-23T09:40", "interval": "10minute"}
        t = my_trades.add_trade(data, BNF_ROWS, fetch=False)
        self.assertIsNone(t["last_close"])
        kite = TenMinuteKite()
        out = my_trades.recalculate(client=kite)
        self.assertGreater(kite.calls, 0)
        self.assertEqual(out["fetch_problems"], {})
        self.assertIsNotNone(my_trades.get_trade(t["id"])["last_close"])

    def test_entry_time_must_be_in_a_session(self):
        from backend.my_trades import check_entry_time
        now = datetime(2026, 11, 24, 19, 0)
        with self.assertRaisesRegex(ValueError, "MCX was not trading at 09:26"):
            check_entry_time("MCX", datetime(2026, 11, 24, 9, 26), now)
        check_entry_time("MCX", datetime(2026, 11, 24, 18, 30), now)
        with self.assertRaisesRegex(ValueError, "NSE was closed on Tue 24 Nov"):
            check_entry_time("NFO", datetime(2026, 11, 24, 10, 0), now)
        with self.assertRaisesRegex(ValueError, "in the future"):
            check_entry_time("MCX", datetime(2026, 11, 24, 21, 0), now)
        check_entry_time("BFO", datetime(2026, 11, 23, 15, 30), now)


class TodayPnlTests(IsolatedStateTestCase, unittest.TestCase):
    DAY = "2026-11-25"

    def _journal(self, symbol, decision, status, **kw):
        from backend.journal.store import add_records, list_records, update_record
        add_records([{"segment": "stock_futures", "symbol": symbol, "instrument_token": 1, "exchange": "NFO",
                      "signal_date": self.DAY, "signal_ts": f"{self.DAY}T10:15:00", "setup": "pullback",
                      "direction": "long", "regime": "STRONG_UP", "score": 70, "decision": decision,
                      "entry": 100.0, "stop": 98.0, "target": 104.0, "rr": 2.0, "atr": 1.0,
                      "entry_date": self.DAY, "fill_until": f"{self.DAY}T13:15:00", "time_stop_date": "2026-12-29",
                      "extra": {"value_per_point": 500}}])
        rec = list_records("symbol = ?", (symbol,))[0]
        update_record(rec["id"], {"track_status": status, **kw})

    def test_both_books_realised_and_open(self):
        from backend import my_trades
        from backend.db import get_db
        from backend.pnl_today import today_summary
        rows = [{"contract": "RELIANCE26DECFUT", "expiry": "2026-12-29", "lot_size": 500, "instrument_token": 222,
                 "active": True, "point_value": 500}]
        base = {"symbol": "RELIANCE", "direction": "long", "lots": 1, "entry_price": 100, "initial_stop": 98,
                "entry_time": "2026-11-23T10:05"}
        closed = my_trades.add_trade(base, rows, fetch=False)
        my_trades.close_trade(closed["id"], 103, f"{self.DAY}T11:00")          # +1.5R, +₹1,500
        hit = my_trades.add_trade(base, rows, fetch=False)
        with get_db() as conn:
            conn.execute("UPDATE my_trades SET status = 'stop_hit', hit_time = ?, hit_price = 98, open_r = -1, "
                         "open_pnl = -1000 WHERE id = ?", (f"{self.DAY}T12:15:00", hit["id"]))
        live = my_trades.add_trade(base, rows, fetch=False)
        with get_db() as conn:
            conn.execute("UPDATE my_trades SET last_close = 101, open_r = 0.5, open_pnl = 500 WHERE id = ?", (live["id"],))

        self._journal("TCS", "approved", "closed", exit_ts=f"{self.DAY}T14:15:00", exit_price=104,
                      pnl_r=2.0, pnl_rupees=9_800.0, fill_price=100.0)
        self._journal("INFY", "approved", "open", fill_price=100.0,
                      extra={"value_per_point": 500, "stop_now": {"last_close": 101.0, "at": f"{self.DAY}T14:15:00"}})
        self._journal("WIPRO", "not_selected", "closed", exit_ts=f"{self.DAY}T14:15:00", pnl_r=2.0, pnl_rupees=1.0)

        out = today_summary(datetime.fromisoformat(self.DAY).date())
        self.assertEqual(out["mine"]["realised_pnl"], 500.0)                   # +1,500 closed, −1,000 stop hit
        self.assertEqual(out["mine"]["unrealised_pnl"], 500.0)
        states = {r["state"] for r in out["mine"]["rows"]}
        self.assertEqual(states, {"closed", "awaiting_exit", "open"})
        names = [r["name"] for r in out["system"]["rows"]]
        self.assertNotIn("WIPRO", names)                                       # only approved paper trades
        self.assertEqual(out["system"]["realised_pnl"], 9_800.0)
        infy = next(r for r in out["system"]["rows"] if r["name"] == "INFY")
        self.assertEqual(infy["r"], 0.5)
        self.assertGreater(infy["pnl"], 0)
        self.assertEqual(out["total"]["realised_pnl"], 10_300.0)
        self.assertEqual(out["total"]["ended_today"], 3)

    def test_open_rows_show_the_trailing_stop(self):
        """Asked 11 Dec 2026: Today's P&L shows each open trade's current stop (TSL)."""
        from backend import my_trades
        from backend.db import get_db
        from backend.pnl_today import today_summary
        rows = [{"contract": "RELIANCE26DECFUT", "expiry": "2026-12-29", "lot_size": 500, "instrument_token": 222,
                 "active": True, "point_value": 500}]
        t = my_trades.add_trade({"symbol": "RELIANCE", "direction": "long", "lots": 1, "entry_price": 100,
                                 "initial_stop": 98, "entry_time": "2026-11-23T10:05"}, rows, fetch=False)
        with get_db() as conn:
            conn.execute("UPDATE my_trades SET last_close = 104, open_r = 2, open_pnl = 2000, current_stop = 101, "
                         "stop_stage = 'trailing' WHERE id = ?", (t["id"],))
        self._journal("INFY", "approved", "open", fill_price=100.0,
                      extra={"value_per_point": 500, "stop_now": {"level": 100.0, "state": "breakeven",
                                                                  "last_close": 102.5, "at": f"{self.DAY}T14:15:00"}})
        self._journal("TCS", "approved", "open", fill_price=100.0,
                      extra={"value_per_point": 500, "stop_now": {"last_close": 99.5, "at": f"{self.DAY}T14:15:00"}})
        out = today_summary(datetime.fromisoformat(self.DAY).date())
        mine = next(r for r in out["mine"]["rows"] if r["state"] == "open")
        self.assertEqual((mine["stop"], mine["stop_state"], mine["stop_locked_r"]), (101.0, "trailing", 0.5))
        sysrows = {r["name"]: r for r in out["system"]["rows"]}
        self.assertEqual((sysrows["INFY"]["stop"], sysrows["INFY"]["stop_state"], sysrows["INFY"]["stop_locked_r"]),
                         (100.0, "breakeven", 0.0))
        self.assertEqual((sysrows["TCS"]["stop"], sysrows["TCS"]["stop_state"]), (98.0, "initial"))   # no move yet
        self.assertEqual(sysrows["TCS"]["stop_locked_r"], -1.0)

    def test_alerted_option_spreads_show(self):
        """30 Nov 2026: a rules-only spread alert shows like an approved one; untouched ones don't."""
        import json as _json
        from backend.db import get_db
        from backend.options.spreads import ensure_table
        from backend.pnl_today import today_summary
        ensure_table()
        legs = _json.dumps([{"type": "PE", "strike": 25500, "side": "sell"}, {"type": "PE", "strike": 25300, "side": "buy"}])
        with get_db() as conn:
            for sym, decision, alert in (("NIFTY", "shortlisted", "sent"), ("SENSEX", "shortlisted", "off"),
                                         ("BANKNIFTY", "approved", None)):
                conn.execute("INSERT INTO option_spreads (symbol, signal_date, expiry, strategy, legs, credit, width, "
                             "lot_size, lots, decision, alert, status, last_value) "
                             "VALUES (?, ?, '2026-12-08', 'bull_put', ?, 30, 200, 75, 1, ?, ?, 'open', 20)",
                             (sym, self.DAY, legs, decision, alert))
        rows = {r["name"]: r for r in today_summary(datetime.fromisoformat(self.DAY).date())["system"]["rows"]}
        self.assertEqual(rows["NIFTY bull put"]["alert"], "rules only")
        self.assertEqual(rows["BANKNIFTY bull put"]["alert"], "AI approved")
        self.assertNotIn("SENSEX bull put", rows)

    def test_taken_and_rules_only_trades(self):
        """Asked 24 Nov 2026: Monday's ORB trades were alerted "rules only" (AI error) and taken."""
        from backend.journal.store import list_records, set_user_action
        from backend.pnl_today import today_summary
        self._journal("RELIANCE", "shortlisted", "closed", exit_ts=f"{self.DAY}T15:15:00", exit_price=101.5,
                      pnl_r=0.75, pnl_rupees=3_700.0, fill_price=100.0, qty=5,
                      panel={"alert": "sent", "status": "error"})
        self._journal("LT", "shortlisted", "closed", exit_ts=f"{self.DAY}T15:15:00", exit_price=101.0,
                      pnl_r=0.5, pnl_rupees=2_400.0, fill_price=100.0, qty=5, panel={"alert": "not sent"})
        rel = list_records("symbol = 'RELIANCE'")[0]
        set_user_action(rel["id"], "taken", fill_price=100.5, exit_price=102.5, note="Reached a support")
        out = today_summary(datetime.fromisoformat(self.DAY).date())
        mine = out["mine"]["rows"]
        self.assertEqual([r["name"] for r in mine], ["RELIANCE"])
        self.assertEqual(mine[0]["r"], 1.0)                               # (102.5 - 100.5) / 2
        self.assertEqual(mine[0]["pnl"], 2.0 * 5 * 500)                   # 5 lots x 500 per point
        system = out["system"]["rows"]
        self.assertEqual([r["name"] for r in system], ["RELIANCE"])       # LT was never alerted
        self.assertEqual(system[0]["alert"], "rules only")
        self.assertTrue(system[0]["taken"])
        self.assertEqual(out["total"]["realised_pnl"], 5_000.0)           # counted once, as yours

    def test_taken_without_your_fill_still_counts(self):
        """10 Dec 2026: SWIGGY ORB marked Taken with no fill price showed under the system book only,
        "Your trades" was empty and the total said ₹0."""
        from backend.journal.store import list_records, set_user_action
        from backend.pnl_today import today_summary
        self._journal("SWIGGY", "approved", "closed", exit_ts=f"{self.DAY}T10:25:00", exit_price=98.0,
                      pnl_r=-1.0, pnl_rupees=-5_000.0, fill_price=100.0, qty=5)
        set_user_action(list_records("symbol = 'SWIGGY'")[0]["id"], "taken")
        out = today_summary(datetime.fromisoformat(self.DAY).date())
        mine = out["mine"]["rows"]
        self.assertEqual([r["name"] for r in mine], ["SWIGGY"])
        self.assertEqual(mine[0]["entry"], 100.0)                         # the rules' fill
        self.assertIn("your fill not entered", mine[0]["note"])
        self.assertEqual(mine[0]["r"], -1.0)
        self.assertEqual(out["total"]["realised_r"], -1.0)                # counted once, not zero times

    def _cash(self, segment, **kw):
        from backend.journal.store import add_records, list_records, set_user_action, update_record
        add_records([{"segment": segment, "symbol": "HONASA", "instrument_token": 9, "exchange": "NSE",
                      "signal_date": self.DAY, "signal_ts": f"{self.DAY}T15:30:00", "setup": segment,
                      "direction": "long", "decision": "shortlisted", "entry": 100.0, "stop": 95.0, "target": 112.0,
                      "entry_date": self.DAY, "fill_until": "x", "time_stop_date": "x"}])
        rid = list_records("segment = ?", (segment,))[0]["id"]
        update_record(rid, {"track_status": "open", "fill_price": 100.0, "fill_ts": f"{self.DAY}T09:15:00", "qty": 200,
                            "extra": {"stop_now": {"last_close": 102.0, "at": f"{self.DAY}T10:15:00"}}, **kw})
        set_user_action(rid, "taken")
        return rid

    def test_one_buy_on_two_signals_counts_once(self):
        """24 Dec 2026: HONASA was picked by two strategies, both marked Taken: its P&L was added twice."""
        from backend.journal.store import set_user_action, set_user_qty
        from backend.pnl_today import today_summary
        day = datetime.fromisoformat(self.DAY).date()
        dip, leader = self._cash("winner_dip"), self._cash("sector_leaders")
        out = today_summary(day)
        self.assertEqual((out["mine"]["open"], out["mine"]["unrealised_pnl"], out["total"]["unrealised_pnl"]), (1, 400.0, 400.0))
        dup = {r["id"]: r.get("duplicate_of") for r in out["mine"]["rows"]}
        self.assertEqual(dup, {dip: None, leader: "Dip in a winner"})

        set_user_qty(leader, 50)                     # your shares on one row: that row is the one that counts
        out = today_summary(day)
        self.assertEqual(out["mine"]["unrealised_pnl"], 100.0)
        self.assertEqual({r["id"]: r.get("duplicate_of") for r in out["mine"]["rows"]}, {dip: "Sector leaders", leader: None})

        set_user_qty(dip, 30)                        # shares on both: two real buys
        self.assertEqual(today_summary(day)["mine"]["unrealised_pnl"], 160.0)
        set_user_action(dip, "taken", fill_price=101.0)           # saving your fill keeps your shares
        self.assertEqual(today_summary(day)["mine"]["unrealised_pnl"], 130.0)

    def test_a_later_buy_of_the_same_stock_is_its_own_trade(self):
        from backend.pnl_today import today_summary
        self._cash("winner_dip", track_status="closed", exit_ts=f"{self.DAY}T10:15:00", exit_price=95.0)
        self._cash("sector_leaders", fill_ts=f"{self.DAY}T11:15:00")
        out = today_summary(datetime.fromisoformat(self.DAY).date())
        self.assertEqual((out["mine"]["realised_pnl"], out["mine"]["unrealised_pnl"]), (-1000.0, 400.0))

    def test_quantity_api(self):
        from backend.journal.store import get_record
        from tests._support import csrf_headers, fresh_test_client, login
        with fresh_test_client() as client:
            login(client)
            headers = csrf_headers(client)
            rid = self._cash("winner_dip")
            url = f"/api/journal/{rid}/quantity"
            self.assertEqual(client.put(url, json={"qty": 40}, headers=headers).json(), {"id": rid, "user_qty": 40})
            self.assertEqual(client.put(url, json={"qty": 0}, headers=headers).status_code, 422)
            self.assertEqual(client.put("/api/journal/9999/quantity", json={"qty": 1}, headers=headers).status_code, 404)
            client.put(url, json={"qty": None}, headers=headers)
            self.assertIsNone(get_record(rid)["user_qty"])

    def test_api(self):
        from tests._support import fresh_test_client, login
        with fresh_test_client() as client:
            login(client)
            r = client.get("/api/pnl/today?day=2026-11-25")
            self.assertEqual(r.status_code, 200, r.text)
            self.assertEqual(r.json()["total"]["total_pnl"], 0.0)


class PostmortemSoFarTests(IsolatedStateTestCase, unittest.TestCase):
    def test_mid_week_run_does_not_block_saturdays_report(self):
        from datetime import date
        from backend.db import get_db
        from backend.journal import postmortem
        week = date(2026, 11, 23)
        postmortem.run_weekly_postmortem(week, with_ai=False)
        with get_db() as conn:
            conn.execute("UPDATE weekly_postmortems SET created_at = '2026-11-24 11:50:00'")
        self.assertFalse(postmortem.exists(week))
        with get_db() as conn:
            conn.execute("UPDATE weekly_postmortems SET created_at = '2026-11-28 08:01:00'")
        self.assertTrue(postmortem.exists(week))



class RowOrderTests(unittest.TestCase):
    def test_a_new_price_never_moves_a_row(self):
        from backend import pnl_today
        base = {"book": "system", "segment": "mcx", "r": 0.0, "pnl": 0.0, "live": True}

        def names(first, second):
            rows = [{**base, "id": 1, "name": "GOLDM", "state": "open", "at": first}, {**base, "id": 2, "name": "CRUDEOILM", "state": "open", "at": second},
                    {**base, "id": 3, "name": "ZINCMINI", "state": "closed", "at": "2026-12-29T10:00:00"},
                    {**base, "id": 4, "name": "SILVERM", "state": "closed", "at": "2026-12-29T11:00:00"}]
            order = {"awaiting_exit": 0, "open": 1, "pending": 2, "closed": 3}
            return [r["name"] for r in sorted(rows, key=lambda r: pnl_today._row_order(r, order))]
        self.assertEqual(names("2026-12-29T09:49:01", "2026-12-29T09:49:05"), names("2026-12-29T09:49:09", "2026-12-29T09:49:05"))
        self.assertEqual(names("a", "b"), ["CRUDEOILM", "GOLDM", "ZINCMINI", "SILVERM"])


if __name__ == "__main__":
    unittest.main()


class TodayPnlQuoteFallbackTests(IsolatedStateTestCase, unittest.TestCase):
    """8 Dec 2026: an open My futures trade sat on yesterday's 15:15 close all morning."""

    def setUp(self):
        super().setUp()
        from backend import pnl_today
        pnl_today._QUOTES.clear()
        from backend import my_trades
        from backend.db import get_db
        rows = [{"contract": "BAJAJ-AUTO26DECFUT", "expiry": "2026-12-29", "lot_size": 75, "instrument_token": 333,
                 "active": True, "point_value": 75}]
        base = {"symbol": "BAJAJ-AUTO", "direction": "short", "lots": 1, "entry_price": 9000, "initial_stop": 9068,
                "entry_time": "2026-12-07T10:05"}
        self.trade = my_trades.add_trade(base, rows, fetch=False)
        with get_db() as conn:
            conn.execute("UPDATE my_trades SET last_close = 8800, last_bar_ts = '2026-12-07T15:15:00', open_r = 2.94, "
                         "open_pnl = 15000 WHERE id = ?", (self.trade["id"],))

    def _summary(self, logged_in=True, client=None, market_open=True):
        from backend import pnl_today
        with mock.patch("backend.brokers.kite.get_kite_status", return_value={"connected_today": logged_in}), \
                mock.patch("backend.brokers.kite.get_authenticated_client", return_value=client), \
                mock.patch("backend.marketdata.live._open_exchanges", return_value={"NSE"} if market_open else set()), \
                mock.patch("tradingagents.utils.market_calendar.is_exchange_open", return_value=market_open), \
                mock.patch.object(pnl_today, "date") as fake_date:
            fake_date.today.return_value = datetime(2026, 12, 8).date()
            fake_date.side_effect = lambda *a, **k: datetime(*a, **k).date()
            return pnl_today.today_summary(datetime(2026, 12, 8).date())

    def test_kite_quote_prices_the_open_trade_when_the_feed_is_down(self):
        client = mock.Mock()
        client.ltp.return_value = {"333": {"instrument_token": 333, "last_price": 8900.0}}
        out = self._summary(client=client)
        row = out["mine"]["rows"][0]
        self.assertTrue(row["live"])
        self.assertEqual(row["price"], 8900.0)
        self.assertEqual(row["pnl"], 7500.0)                              # short 1 lot × 75 × 100 points
        self.assertFalse(row["stale"])
        self.assertIsNone(out["notice"])
        self._summary(client=client)                                      # reused within the cache time
        self.assertEqual(client.ltp.call_count, 1)

    def test_not_logged_in_says_why_and_marks_the_old_price(self):
        client = mock.Mock()
        out = self._summary(logged_in=False, client=client)
        row = out["mine"]["rows"][0]
        client.ltp.assert_not_called()
        self.assertTrue(row["stale"])
        self.assertEqual(row["at"], "2026-12-07T15:15:00")
        self.assertIn("Kite is not logged in today", out["notice"])

    def test_closed_market_makes_no_quote_call(self):
        client = mock.Mock()
        out = self._summary(client=client, market_open=False)
        client.ltp.assert_not_called()
        self.assertIsNone(out["notice"])
