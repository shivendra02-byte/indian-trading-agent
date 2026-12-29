"""System performance card on the Today page (17 Dec 2026)."""

import unittest
from datetime import date
from unittest import mock

from backend import system_performance as sp
from tests._support import IsolatedStateTestCase


def journal(symbol, day, pnl, r, *, segment="mcx", alert="sent", decision="shortlisted", status="closed"):
    return {"segment": segment, "symbol": symbol, "setup": "breakout", "direction": "short", "exit_ts": f"{day}T15:00:00",
            "exit_reason": "stop", "pnl_r": r, "pnl_rupees": pnl, "track_status": status, "decision": decision,
            "panel": {"alert": alert}}


def other(book, day, pnl, status="closed"):
    return {"book": book, "segment": book, "symbol": "NIFTY", "setup": "bull_put", "direction": "", "exit_ts": day,
            "exit_reason": "take_profit", "pnl_r": .5, "pnl_rupees": pnl, "status": status}


class PerformanceTests(IsolatedStateTestCase, unittest.TestCase):
    JOURNAL = [journal("GOLDM", "2026-12-01", 10_000, 1), journal("SILVERM", "2026-12-02", -25_000, -1),
               journal("CRUDEOILM", "2026-12-02", 5_000, .5), journal("ZINCMINI", "2026-12-03", 99_000, 9, alert=None),
               journal("GOLDM", "2026-12-09", None, None, status="open")]
    OTHER = [other("option_spreads", "2026-12-04", 4_000), other("option_spreads_tracked", "2026-12-04", 70_000),
             other("momentum_trial", "2026-12-04", 70_000), other("momentum", "2026-12-14", -1_000),
             other("momentum", None, None, "open")]

    def run_it(self, **kw):
        with mock.patch("backend.journal.store.list_records", return_value=self.JOURNAL), \
                mock.patch("backend.journal.other_books.load_rows", return_value=self.OTHER):
            return sp.performance(**kw)

    def test_only_trades_you_were_told_about(self):
        out = self.run_it()
        self.assertEqual([(b["label"], b["trades"], b["pnl"], b["open"]) for b in out["books"]],
                         [("All live strategies", 5, -7_000, 2), ("Option spreads", 1, 4_000, 0), ("Momentum", 1, -1_000, 1),
                          ("MCX", 3, -10_000, 1)])
        self.assertEqual(out["latest"][0]["exit"], "2026-12-14")

    def test_running_total_and_largest_drop(self):
        b = self.run_it()["books"][0]
        self.assertEqual([(p["date"], p["total"]) for p in b["curve"]],
                         [("2026-11-30", 0), ("2026-12-01", 10_000), ("2026-12-02", -10_000), ("2026-12-04", -6_000),
                          ("2026-12-14", -7_000)])
        self.assertEqual((b["max_drawdown"], b["profit_factor"], b["win_rate"], b["enough"]), (20_000, .73, 60.0, False))
        self.assertEqual(b["months"], [{"month": "2026-12", "trades": 5, "pnl": -7_000}])

    def test_cumulative_wins_and_losses(self):
        b = self.run_it()["books"][0]
        self.assertEqual([(p["won"], p["lost"], p["wins"], p["losses"]) for p in b["curve"]],
                         [(0, 0, 0, 0), (10_000, 0, 1, 0), (15_000, 25_000, 2, 1), (19_000, 25_000, 3, 1), (19_000, 26_000, 3, 2)])
        self.assertTrue(all(p["won"] - p["lost"] == p["total"] for p in b["curve"]))
        self.assertEqual((b["wins"], b["losses"], b["won"], b["lost"]), (3, 2, 19_000, 26_000))

    def test_period_and_empty(self):
        out = self.run_it(days=14, today=date(2026, 12, 17))
        self.assertEqual((out["books"][0]["trades"], out["books"][0]["pnl"]), (2, 3_000))
        with mock.patch("backend.journal.other_books.load_rows", return_value=[]):
            empty = sp.performance()["books"][0]
        self.assertEqual((empty["trades"], empty["curve"], empty["win_rate"]), (0, [], None))

    def test_reads_the_real_tables(self):
        self.assertEqual(sp.load()[0], [])


if __name__ == "__main__":
    unittest.main()
