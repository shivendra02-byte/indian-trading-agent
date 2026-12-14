"""The research review compares with a multi-year backtest, not the newest short run (14 Dec 2026)."""

import json
import unittest

from tests._support import IsolatedStateTestCase


class BaselineTests(IsolatedStateTestCase, unittest.TestCase):
    def _run(self, params, n):
        from backend.db import get_db
        from backend.research.backtests import ensure_table
        ensure_table()
        with get_db() as conn:
            conn.execute("INSERT INTO research_backtests (strategy, status, params, summary) VALUES "
                         "('tsmom', 'done', ?, ?)", (json.dumps(params), json.dumps({"all": {"n": n}})))

    def test_short_newer_run_is_skipped(self):
        from backend.research.postmortem import _latest_backtest
        self._run({"start_date": "2018-01-01", "end_date": "2026-12-01"}, 586)
        self._run({"start_date": "2026-01-01", "end_date": "2026-12-10", "preset": "improvements"}, 81)
        got = _latest_backtest("tsmom")
        self.assertEqual(got["all"]["n"], 586)
        self.assertEqual(got["years"], 8.9)

    def test_run_without_dates_counts_as_full_history(self):
        from backend.research.postmortem import _latest_backtest
        self._run({"start_date": "2018-01-01", "end_date": "2026-12-01"}, 586)
        self._run({}, 600)
        self.assertEqual(_latest_backtest("tsmom")["all"]["n"], 600)

    def test_falls_back_to_the_longest_run(self):
        from backend.research.postmortem import _latest_backtest
        self._run({"start_date": "2025-01-01", "end_date": "2026-12-01"}, 200)
        self._run({"start_date": "2026-06-01", "end_date": "2026-12-01"}, 50)
        got = _latest_backtest("tsmom")
        self.assertEqual(got["all"]["n"], 200)
        self.assertIn("longest", got["chosen_because"])

    def test_none_without_runs(self):
        from backend.research.postmortem import _latest_backtest
        self.assertIsNone(_latest_backtest("tsmom"))


if __name__ == "__main__":
    unittest.main()
