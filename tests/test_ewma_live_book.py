"""EWMA 20/250 as a live paper book (17 Dec 2026): Today's P&L and the weekly review."""

import unittest
from datetime import date

from backend.research import config as rcfg
from tests._support import IsolatedStateTestCase

TODAY = date(2026, 12, 18)


def trade(symbol, entry_date, status="open", r=0.5, exit_date=None, direction="long", stop_now=95.0):
    return {"symbol": symbol, "direction": direction, "entry_date": entry_date, "entry_price": 100.0,
            "stop": 90.0 if direction == "long" else 110.0, "status": status, "pnl_r": r, "pnl_rupees": 250000.0,
            "exit_date": exit_date, "exit_price": 105.0 if exit_date else None,
            "exit_reason": "trailing_stop" if exit_date else None, "lots": 0,
            "extra": {} if exit_date else {"stop_now": stop_now, "last_close": 105.0, "last_date": "2026-12-18"}}


class LiveBookTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.research import journal
        journal.sync("trend_ewma", [
            trade("GOLDM", "2026-12-01"),                                                  # held when it went live
            trade("SILVERM", "2026-12-18", stop_now=90.0, r=-0.1),
            trade("CRUDEOILM", "2026-12-02", "closed", -1.0, "2026-12-18"),
            trade("NIFTY", "2026-12-02", "closed", 2.0, "2026-12-16"),                     # ended before it was live
        ], "2026-11-27")
        journal.sync("tsmom", [trade("GOLDM", "2026-12-18")], "2026-11-27")   # research only (tsmom_metals is live since 21 Dec)
        self.addCleanup(rcfg.set_override, None)

    def rows(self):
        from backend.pnl_today import system_rows
        return {r["name"]: r for r in system_rows(TODAY)}

    def test_todays_pnl_at_one_percent_risk(self):
        rows = self.rows()
        self.assertEqual(sorted(rows), ["CRUDEOILM", "GOLDM", "SILVERM"])               # no NIFTY, no momentum book
        gold = rows["GOLDM"]
        self.assertEqual((gold["r"], gold["pnl"], gold["state"]), (0.5, 5000.0, "open"))   # not the one-lot 2.5 lakh
        self.assertEqual((gold["stop"], gold["stop_state"], gold["stop_locked_r"]), (95.0, "trailing", -0.5))
        self.assertEqual(rows["SILVERM"]["stop_state"], "initial")
        self.assertEqual((rows["CRUDEOILM"]["state"], rows["CRUDEOILM"]["pnl"]), ("closed", -10000.0))

    def test_open_trades_show_the_live_price(self):
        """29 Dec 2026: GOLDM and SILVERM sat on the last bar's price while MCX was open."""
        from unittest import mock
        from backend import pnl_today
        from backend.marketdata.live import wanted_contracts
        from backend.marketdata.store import ensure_marketdata_tables
        from backend.db import get_db
        from backend.research import journal
        ensure_marketdata_tables()
        t = trade("GOLDM", "2026-12-18", direction="short", r=-0.5, stop_now=110.0)
        t["extra"]["contract"] = "GOLDM27JANFUT"
        journal.sync("trend_ewma", [t], "2026-11-27")
        with get_db() as conn:
            conn.execute("INSERT INTO instruments (instrument_token, tradingsymbol, name, exchange, segment, refreshed_on) "
                         "VALUES (777, 'GOLDM27JANFUT', 'GOLDM', 'MCX', 'MCX-FUT', '2026-12-18')")
        self.assertEqual(wanted_contracts(), {777: "MCX"})
        with mock.patch.object(pnl_today, "_live", return_value=(102.0, "2026-12-18T10:01:00")), \
                mock.patch.object(pnl_today, "date") as day:
            day.today.return_value = TODAY
            gold = self.rows()["GOLDM"]
        self.assertEqual((gold["live"], gold["price"], gold["r"], gold["pnl"]), (True, 102.0, -0.2, -2000.0))   # 3 points better, 1R = 10

    def test_totals_include_it(self):
        from backend.pnl_today import today_summary
        s = today_summary(TODAY)["system"]
        self.assertEqual((s["realised_pnl"], s["unrealised_pnl"], s["open"]), (-10000.0, 4000.0, 2))

    def test_weekly_live_total(self):
        from backend.journal.postmortem import build_summary, week_bounds
        other = build_summary(*week_bounds(TODAY))[0]["other_books"]
        self.assertNotIn("error", other)
        self.assertEqual((other["week"]["trend_ewma"]["n"], other["week"]["trend_ewma"]["pnl_rupees"]), (1, -10000.0))
        self.assertEqual(other["week"]["live_total"]["pnl_rupees"], -10000.0)
        self.assertEqual(other["open_now"]["trend_ewma"], 2)
        self.assertIn("EWMA 20/250 trend (live): long", other["rolling_by_kind"])

    def test_alerts_say_live(self):
        from backend.research.alerts import _head
        self.assertIn("live paper book", _head(rcfg.strategy("trend_ewma")["label"]))
        self.assertIn("research book", _head(rcfg.strategy("tsmom")["label"]))

    def test_switch_off(self):
        cfg = rcfg.load()
        cfg["strategies"]["trend_ewma"]["live"]["enabled"] = False
        rcfg.set_override(cfg)
        self.assertEqual(self.rows(), {})


if __name__ == "__main__":
    unittest.main()
