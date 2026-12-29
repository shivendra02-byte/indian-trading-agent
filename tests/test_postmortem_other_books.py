"""Option spreads and the momentum book in the weekly post-mortem (15 Dec 2026)."""

import json
import unittest
import zipfile
from datetime import date
from unittest import mock

from tests._support import IsolatedStateTestCase

WEEK = date(2026, 12, 7)


def add_spread(conn, n, exit_date, r, inr, decision="approved", alert=None, strategy="bull_put", status="closed"):
    conn.execute("INSERT INTO option_spreads (symbol, signal_date, expiry, strategy, legs, credit, width, lot_size, lots, "
                 "decision, alert, status, exit_date, exit_reason, pnl_r, pnl_inr) "
                 "VALUES ('NIFTY', ?, '2026-12-22', ?, '[]', 30, 200, 75, 1, ?, ?, ?, ?, 'take_profit', ?, ?)",
                 (f"2026-11-{n:02d}", strategy, decision, alert, status, exit_date, r, inr))


def add_momentum(conn, symbol, entry, exit_ts, r, inr, status="closed"):
    conn.execute("INSERT INTO momentum_positions (symbol, side, entry_ts, entry, stop, initial_stop, status, exit_ts, "
                 "exit_reason, pnl_r, pnl_inr, extra) VALUES (?, 'long', ?, 100, 95, 95, ?, ?, 'ema_reversal', ?, ?, '{}')",
                 (symbol, entry, status, exit_ts, r, inr))


class OtherBooksTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.db import get_db
        from backend.momentum import book
        from backend.options import spreads
        spreads.ensure_table()
        book.ensure_tables()
        with get_db() as conn:
            add_spread(conn, 2, "2026-12-08", 1.0, 3000.0)
            add_spread(conn, 3, "2026-12-09", -1.0, -4000.0, decision="shortlisted", alert="sent")       # rules-only alert
            add_spread(conn, 4, "2026-12-09", 1.0, 2500.0, decision="rejected_panel", strategy="iron_condor")
            add_spread(conn, 5, "2026-11-20", 1.0, 1000.0)                                           # rolling only
            add_spread(conn, 6, "2026-08-20", 1.0, 99999.0)                                          # too old
            add_spread(conn, 9, None, None, None, status="open")
            add_momentum(conn, "HAL", "2026-12-11T10:15:00", "2026-12-11T14:15:00", 2.0, 9000.0)
            add_momentum(conn, "BEL", "2026-12-01T10:15:00", "2026-12-10T14:15:00", -1.0, -5000.0)     # still on trial

    def build(self):
        from backend.journal.postmortem import build_summary, week_bounds
        return build_summary(*week_bounds(WEEK))

    def test_books_and_live_total(self):
        summary, trades = self.build()
        other = summary["other_books"]
        self.assertNotIn("error", other)
        week = {k: (v["n"], v.get("pnl_rupees")) for k, v in other["week"].items()}
        from backend.live_trades import labels
        for key in labels():                              # the live trend books and book strategies: no trades here
            self.assertEqual(week.pop(key), (0, None), key)
        self.assertEqual(week, {"option_spreads": (2, -1000.0), "option_spreads_tracked": (1, 2500.0),
                                "momentum": (1, 9000.0), "momentum_trial": (1, -5000.0), "live_total": (3, 8000.0)})
        self.assertEqual(other["rolling"]["option_spreads"]["pnl_rupees"], 0.0)
        self.assertEqual(other["open_now"]["option_spreads"], 1)
        self.assertIsNone(other["week"]["momentum"]["avg_mfe_r"])
        self.assertFalse(other["rolling"]["live_total"]["evidence"])
        self.assertIn("Option spreads (tracked only): iron condor", other["rolling_by_kind"])
        self.assertEqual((summary["closed"], trades, summary["books"]["paper"]["n"]), (0, [], 0))   # journal untouched

    def test_live_total_adds_the_paper_book(self):
        from backend.journal import other_books
        from backend.journal.postmortem import _stats
        paper = [{"pnl_r": -1.0, "pnl_rupees": -10000.0, "signal_date": "2026-12-08", "exit_ts": "2026-12-08T15:00:00"}]
        span = (WEEK, date(2026, 12, 13))
        out = other_books.summary(span, span, paper, paper, _stats)
        self.assertEqual((out["week"]["live_total"]["n"], out["week"]["live_total"]["pnl_rupees"]), (4, -2000.0))

    def test_momentum_is_a_trial_when_shadow_again(self):
        from backend.journal.other_books import momentum_row
        p = {"symbol": "HAL", "side": "long", "entry_ts": "2026-12-11T10:15:00", "status": "closed"}
        self.assertEqual(momentum_row(p, False)["book"], "momentum")
        self.assertEqual(momentum_row(p, True)["book"], "momentum_trial")

    def test_ai_sees_both_books_even_without_journal_trades(self):
        from backend.journal.postmortem import ai_review
        summary, trades = self.build()
        seen = []
        out = ai_review(summary, trades, lambda prompt: (seen.append(prompt) or "ok", "m"))
        self.assertEqual(out["status"], "ok")
        data = seen[0].split("WEEK SUMMARY (JSON):\n")[1]
        self.assertTrue(data.startswith('{"other_books"'))
        self.assertIn('"momentum"', data)
        self.assertNotIn("ema_reversal", data)          # the trade list stays out of the prompt
        self.assertIn("trades", summary["other_books"])   # ... and in the stored report

    def test_quiet_week_still_skips_the_ai(self):
        from backend.journal.postmortem import ai_review
        quiet = {"other_books": {"week": {"momentum": {"n": 0}}}}
        self.assertIn("no closed trades", ai_review(quiet, [], lambda p: ("x", "m"))["status"])

    def test_a_broken_book_never_stops_the_review(self):
        with mock.patch("backend.journal.other_books.load_rows", side_effect=RuntimeError("boom")):
            summary, _ = self.build()
        self.assertIn("boom", summary["other_books"]["error"])

    def test_excel_has_both_books(self):
        from backend.journal.postmortem import get_postmortem, run_weekly_postmortem
        from backend.journal.postmortem_file import postmortem_sheets, write_postmortem
        run_weekly_postmortem(WEEK, with_ai=False)
        item = get_postmortem(WEEK.isoformat())
        sheets = dict(postmortem_sheets(item))
        total = next(r for r in sheets["Books"] if r[:2] == ["All live strategies together", "this week"])
        self.assertIn(8000.0, total)
        self.assertTrue(any("HAL" in r for r in sheets["Spreads and momentum"]))
        with zipfile.ZipFile(write_postmortem(item)) as z:
            self.assertIn("Momentum book (live)", z.read("xl/worksheets/sheet2.xml").decode())
        old = {**item, "summary": {k: v for k, v in json.loads(json.dumps(item["summary"])).items() if k != "other_books"}}
        postmortem_sheets(old)                           # reports stored before 15 Dec 2026 still export


if __name__ == "__main__":
    unittest.main()
