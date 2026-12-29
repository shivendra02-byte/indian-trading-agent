"""29 Dec 2026: Today's P&L shows what moved today next to the result since entry."""

from __future__ import annotations

import unittest
from datetime import date

from tests._support import IsolatedStateTestCase

DAY, BEFORE = "2026-12-30", "2026-12-29"


def candle(token, ts, close, interval="60minute"):
    from backend.db import get_db
    from backend.marketdata.store import ensure_marketdata_tables
    ensure_marketdata_tables()
    with get_db() as conn:
        conn.execute("INSERT INTO candles (instrument_token, interval, ts, open, high, low, close) VALUES (?,?,?,?,?,?,?)",
                     (token, interval, ts, close, close, close, close))


def journal(symbol, token, status, signal="2026-12-28", direction="long", **kw):
    from backend.journal.store import add_records, list_records, update_record
    stop, target = (98.0, 104.0) if direction == "long" else (102.0, 96.0)
    add_records([{"segment": "stock_futures", "symbol": symbol, "instrument_token": token, "exchange": "NFO", "signal_date": signal,
                  "signal_ts": f"{signal}T10:15:00", "setup": "sweep_range", "direction": direction, "regime": "SIDEWAYS", "score": 70,
                  "decision": "approved", "entry": 100.0, "stop": stop, "target": target, "rr": 2.0, "atr": 1.0, "entry_date": signal,
                  "fill_until": f"{signal}T13:15:00", "time_stop_date": "2027-01-25", "extra": {"value_per_point": 500}}])
    rec = list_records("symbol = ?", (symbol,))[0]
    update_record(rec["id"], {"track_status": status, "fill_price": 100.0, "fill_ts": f"{signal}T11:15:00", "qty": 2, **kw})
    return rec["id"]


def at_price(last, day=DAY):
    return {"value_per_point": 500, "stop_now": {"last_close": last, "at": f"{day}T14:15:00"}}


class TodaysChangeTests(IsolatedStateTestCase, unittest.TestCase):
    def rows(self):
        from backend.pnl_today import today_summary
        out = today_summary(date.fromisoformat(DAY))
        return out, {r["name"]: r for r in out["system"]["rows"]}

    def test_a_profit_that_shrank_today_is_a_loss_for_today(self):
        for ts, close in ((f"{BEFORE}T14:15:00", 104.0), (f"{BEFORE}T15:15:00", 105.0), (f"{DAY}T14:15:00", 103.0)):
            candle(1, ts, close)
        journal("AAA", 1, "open", extra=at_price(103.0))
        out, rows = self.rows()
        self.assertEqual(rows["AAA"]["pnl"] > 0, True)
        self.assertEqual(rows["AAA"]["day_pnl"], round(rows["AAA"]["pnl"] / 3 * -2, 2))        # +3 points since entry, -2 today
        self.assertEqual((out["total"]["day_pnl"], out["total"]["day_missing"]), (rows["AAA"]["day_pnl"], 0))
        self.assertNotIn("_day", rows["AAA"])

    def test_short_closed_today_and_charges(self):
        candle(2, f"{BEFORE}T15:15:00", 99.0)
        journal("BBB", 2, "closed", direction="short", exit_ts=f"{DAY}T10:15:00", exit_price=96.0, pnl_r=1.9, pnl_rupees=3800.0)
        _, rows = self.rows()
        self.assertEqual(rows["BBB"]["day_pnl"], 2800.0)      # 3 points x 2 x 500, less the 200 of charges

    def test_opened_today_counts_from_the_entry(self):
        journal("CCC", 3, "open", signal=DAY, extra=at_price(101.0))
        _, rows = self.rows()
        self.assertEqual(rows["CCC"]["day_pnl"], rows["CCC"]["pnl"])

    def test_never_guessed(self):
        candle(4, f"{BEFORE}T15:15:00", 101.0)
        journal("OLD", 4, "open", extra=at_price(101.0, BEFORE))        # last price is yesterday's
        candle(5, f"{BEFORE}T15:15:00", 101.0)
        journal("NOBAR", 5, "open", extra=at_price(101.0))              # tracked today, but no bar from today
        candle(6, "2026-12-23T15:15:00", 101.0)
        candle(6, f"{DAY}T14:15:00", 103.0)
        journal("GAP", 6, "open", extra=at_price(103.0))                # no close for the last session
        out, rows = self.rows()
        self.assertEqual([rows[k]["day_pnl"] for k in ("OLD", "NOBAR", "GAP")], [None] * 3)
        self.assertEqual((out["total"]["day_pnl"], out["total"]["day_missing"]), (None, 3))

    def test_a_taken_trade_uses_your_quantity_and_counts_once(self):
        from backend.journal.store import update_record
        candle(1, f"{BEFORE}T15:15:00", 105.0)
        candle(1, f"{DAY}T14:15:00", 103.0)
        rid = journal("AAA", 1, "open", extra=at_price(103.0))
        update_record(rid, {"user_action": "taken", "user_fill_price": 101.0, "user_qty": 1})
        out, _ = self.rows()
        self.assertEqual((out["mine"]["rows"][0]["pnl"], out["mine"]["day_pnl"], out["total"]["day_pnl"]), (1000.0, -1000.0, -1000.0))

    def test_my_futures_trade(self):
        from backend import my_trades
        from backend.db import get_db
        t = my_trades.add_trade({"symbol": "RELIANCE", "direction": "short", "lots": 1, "entry_price": 100, "initial_stop": 102,
                                 "entry_time": "2026-12-28T10:05"},
                                [{"contract": "RELIANCE27JANFUT", "expiry": "2027-01-28", "lot_size": 500, "instrument_token": 7,
                                  "active": True, "point_value": 500}], fetch=False)
        candle(7, f"{BEFORE}T15:15:00", 97.0)
        candle(7, f"{DAY}T14:15:00", 98.0)
        with get_db() as conn:
            conn.execute("UPDATE my_trades SET last_close = 98, last_bar_ts = ?, open_r = 1, open_pnl = 1000 WHERE id = ?", (f"{DAY}T14:15:00", t["id"]))
        out, _ = self.rows()
        self.assertEqual(out["mine"]["day_pnl"], -500.0)

    def test_trend_book_in_rupees_at_one_percent(self):
        from backend.db import get_db
        from backend.research.journal import sync
        candle(8, f"{BEFORE}T00:00:00", 103.0, "day")
        candle(8, f"{DAY}T14:00:00", 104.0)
        with get_db() as conn:
            conn.execute("INSERT INTO mcx_contracts VALUES (8, 'GOLDM', 'GOLDM27JANFUT', '2027-01-05', '2026-12-01')")
        sync("trend_ewma", [{"symbol": "GOLDM", "direction": "long", "entry_date": "2026-12-14", "entry_price": 100.0, "stop": 95.0,
                             "status": "open", "pnl_r": 0.75, "extra": {"last_close": 104.0, "last_date": DAY, "contract": "GOLDM27JANFUT"}}], "2026-11-27")
        _, rows = self.rows()
        self.assertEqual((rows["GOLDM"]["pnl"], rows["GOLDM"]["day_pnl"]), (7500.0, 2000.0))      # 1 of 5 points x 10,000

    def test_option_positions_use_yesterdays_option_file(self):
        from backend.books import journal as books
        from backend.db import get_db
        from backend.options import store
        store.ensure_option_tables()
        legs = [{"side": "short", "type": "CE", "strike": 26000.0, "expiry": "2027-01-05", "price": 150.0},
                {"side": "long", "type": "CE", "strike": 26500.0, "expiry": "2027-01-05", "price": 50.0}]
        with get_db() as conn:
            for strike, price in ((26000, 140.0), (26500, 45.0)):
                conn.execute("INSERT INTO option_eod (trade_date, exchange, symbol, expiry, strike, opt_type, close, oi, volume) "
                             "VALUES (?, 'NSE', 'NIFTY', '2027-01-05', ?, 'CE', ?, 1000, 1000)", (BEFORE, strike, price))
        books.ensure_tables()
        plan = {"legs": legs, "expiry": "2027-01-05", "base": 100.0, "target": 25.0, "stop_at_loss": 25.0, "last_day": "2027-01-04",
                "credit": True, "lots": 2, "lot_size": 65}
        books._add("iron_butterfly", "NIFTY", "neutral", "2026-12-28", "SIDEWAYS", plan,
                   {"status": "open", "entry_date": "2026-12-28", "entry_price": 100.0, "qty": 130, "pnl_r": 0.1, "pnl_rupees": 1000,
                    "extra": {"last_day": DAY, "gross_points": 12.0}})
        _, rows = self.rows()
        self.assertEqual(rows["NIFTY"]["day_pnl"], 910.0)       # 12 points up now against 5 at yesterday's close


if __name__ == "__main__":
    unittest.main()
