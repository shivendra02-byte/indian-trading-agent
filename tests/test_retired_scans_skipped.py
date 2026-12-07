"""Retired scans (4 Dec 2026) are skipped by the scheduler instead of logging "disabled" (7 Dec 2026)."""

import unittest
from datetime import datetime
from unittest import mock

from backend.scheduler import MarketDataScheduler


class RetiredScansSkippedTests(unittest.TestCase):
    def test_nr7_switched_off_is_not_run_or_logged(self):
        sched = MarketDataScheduler()
        with mock.patch("backend.signals.nr7.settings", return_value={"enabled": False}), \
                mock.patch("backend.signals.nr7.run_shortlist") as run:
            sched._nr7("shortlist", datetime(2026, 12, 7, 15, 50))
        run.assert_not_called()
        self.assertNotIn("nr7:shortlist", sched.last_results)

    def test_nr7_switched_on_still_runs(self):
        sched = MarketDataScheduler()
        with mock.patch("backend.signals.nr7.settings", return_value={"enabled": True}), \
                mock.patch("backend.signals.nr7.run_trigger", return_value={"status": "ok"}) as run:
            sched._nr7("trigger", datetime(2026, 12, 7, 11, 17))
        run.assert_called_once()
        self.assertEqual(sched.last_results["nr7:trigger"]["status"], "ok")

    def test_live_config_has_the_three_retired(self):
        from backend.signals import nr7, reversal, vcp
        self.assertFalse(reversal.cash_settings()["enabled"])
        self.assertFalse(vcp.settings()["enabled"])
        self.assertFalse(nr7.settings()["enabled"])


if __name__ == "__main__":
    unittest.main()
