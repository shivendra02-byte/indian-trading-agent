"""Research post-mortem as an Excel file (10 Dec 2026)."""

import json
import unittest
import zipfile

from tests._support import IsolatedStateTestCase


class ResearchPostmortemFileTests(IsolatedStateTestCase, unittest.TestCase):
    def test_research_report_to_excel(self):
        from backend.db import get_db
        from backend.journal.postmortem_file import write_research_postmortem
        from backend.research.postmortem import ensure_table, get_report
        ensure_table()
        summary = {"closed_this_week": 2, "strategies": {
            "trend_ewma": {"label": "Trend EWMA", "this_week": {"n": 2, "win_rate": 50.0, "avg_r": 0.4},
                           "since_live_start": {"n": 5, "win_rate": 40.0, "avg_r": 0.1}}}}
        with get_db() as conn:
            conn.execute("INSERT INTO research_postmortems (week_start, week_end, summary, ai_status, ai_model, ai_review) "
                         "VALUES (?,?,?,?,?,?)", ("2026-11-30", "2026-12-06", json.dumps(summary), "ok", "m",
                                                   "Too early to judge trend_ewma"))
        path = write_research_postmortem(get_report("2026-11-30"))
        with zipfile.ZipFile(path) as z:
            self.assertIn("Too early to judge", z.read("xl/worksheets/sheet1.xml").decode())
            strat = z.read("xl/worksheets/sheet2.xml").decode()
            self.assertIn("trend_ewma", strat)
            self.assertIn("since_live_start", strat)


if __name__ == "__main__":
    unittest.main()
