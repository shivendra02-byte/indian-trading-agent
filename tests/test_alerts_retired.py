"""Alerts section retired (11 Dec 2026): RSI divergence, chart patterns (+ their trades), exit
warnings and the ideas tracker no longer run; open chart-pattern trades are closed."""

import unittest
from datetime import datetime
from unittest import mock

from tests._support import IsolatedStateTestCase, RetiredDec22On


class AlertsRetiredTests(RetiredDec22On, IsolatedStateTestCase, unittest.TestCase):
    def test_live_config_switches_all_four_off(self):
        from backend.decision.config import get_config
        from backend.signals import exit_warnings
        g = get_config().global_
        self.assertFalse(g.divergence.enabled)
        self.assertFalse(g.chart_patterns.enabled)
        self.assertFalse(g.chart_patterns.trades.enabled)
        self.assertFalse(g.ideas.enabled)
        self.assertFalse(exit_warnings.settings()["enabled"])

    def test_scheduler_skips_them_without_logging(self):
        from backend.scheduler import MarketDataScheduler
        sched = MarketDataScheduler()
        with mock.patch("backend.signals.divergence.run_scan") as div, \
                mock.patch("backend.signals.chart_patterns.run_scan") as pat, \
                mock.patch("backend.ideas.refresh_ideas") as ideas:
            sched._divergence("nse", datetime(2026, 12, 11, 15, 50))
        div.assert_not_called()
        pat.assert_not_called()
        ideas.assert_not_called()
        self.assertEqual(sched.last_results, {})

    def test_open_pattern_trades_are_closed(self):
        from backend.journal.store import add_records, get_record, list_records, update_record
        from backend.retire import close_retired_journal
        base = dict(instrument_token=1, exchange="NSE", signal_date="2026-12-08", signal_ts="2026-12-08T15:30:00",
                    direction="long", regime="STRONG_UP", score=70, decision="shortlisted", entry=100.0,
                    stop=95.0, target=110.0, rr=2.0, atr=2.0, entry_date="2026-12-09",
                    fill_until="2026-12-09T15:30:00", time_stop_date="2027-01-20",
                    extra={"value_per_point": 1, "stop_now": {"last_close": 102.0}})
        add_records([{**base, "segment": "cash_swing", "symbol": "AAA", "setup": "trendline_bounce"},
                     {**base, "segment": "mcx", "symbol": "GOLDM", "setup": "triangle_breakout"},
                     {**base, "segment": "cash_swing", "symbol": "BBB", "setup": "pullback"}])
        for r in list_records():
            update_record(r["id"], {"track_status": "open", "fill_price": 100.0})
        out = close_retired_journal(datetime(2026, 12, 11, 16, 0))
        self.assertEqual(out["closed"], 2)
        by = {r["symbol"]: get_record(r["id"]) for r in list_records()}
        self.assertEqual((by["AAA"]["track_status"], by["AAA"]["exit_reason"]), ("closed", "retired"))
        self.assertEqual(by["GOLDM"]["track_status"], "closed")
        self.assertEqual(by["BBB"]["track_status"], "open")      # live setup untouched


if __name__ == "__main__":
    unittest.main()
