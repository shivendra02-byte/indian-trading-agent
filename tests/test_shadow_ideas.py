"""Shadow trades sent as labelled ideas (7 Dec 2026): ORB, NIFTY options and cash swing found
trades that day, all in shadow books, and the owner heard about none of them."""

import unittest
from datetime import datetime
from unittest import mock

from tests._support import LineUpBeforeDec21, IsolatedStateTestCase


def rec(**kw):
    base = dict(instrument_token=1, exchange="NFO", signal_date="2026-12-07", signal_ts="2026-12-07T10:15:00",
                direction="short", regime="STRONG_UP", score=70, entry=100.0, stop=101.0, target=98.0,
                entry_date="2026-12-07", fill_until="2026-12-07T11:00:00", time_stop_date="2026-12-07",
                segment="stock_futures", symbol="RELIANCE", setup="trend_pullback", decision="shortlisted")
    return {**base, **kw}


class ShadowIdeaTests(LineUpBeforeDec21, IsolatedStateTestCase, unittest.TestCase):
    NOW = datetime(2026, 12, 7, 10, 20)

    def _sent(self):
        from backend.journal.store import list_records
        return sorted(r["symbol"] for r in list_records() if (r.get("panel") or {}).get("shadow_idea") == "sent")

    def test_best_shadow_trade_per_scan_is_sent_live_trades_are_not(self):
        from backend.journal.panel import shadow_idea_alerts
        from backend.journal.store import add_records
        add_records([rec(symbol="RELIANCE", score=70), rec(symbol="SBIN", score=80),
                     rec(symbol="TCS", setup="pullback", score=90)])          # pullback is a live setup
        with mock.patch("backend.journal.panel._send", return_value="sent") as send:
            out = shadow_idea_alerts(self.NOW)
        self.assertEqual(out["sent"], ["SBIN"])
        self.assertEqual(send.call_count, 1)
        self.assertIn("Shadow idea", send.call_args[0][0])
        self.assertEqual(self._sent(), ["SBIN"])
        with mock.patch("backend.journal.panel._send", return_value="sent") as send:
            self.assertEqual(shadow_idea_alerts(self.NOW)["sent"], [])       # a scan is sent once
        send.assert_not_called()

    def test_daily_cap_expired_entries_and_pause(self):
        from backend.journal.panel import shadow_idea_alerts
        from backend.journal.store import add_records
        add_records([rec(symbol=f"S{i}", signal_ts=f"2026-12-07T{9 + i:02d}:15:00",
                         fill_until="2026-12-07T15:00:00") for i in range(6)]
                    + [rec(symbol="OLD", signal_ts="2026-12-07T08:15:00", fill_until="2026-12-07T09:00:00")])
        with mock.patch("backend.system_state.is_paused", return_value=True), \
                mock.patch("backend.journal.panel._send", return_value="sent") as send:
            self.assertEqual(shadow_idea_alerts(self.NOW)["sent"], [])
        send.assert_not_called()
        with mock.patch("backend.journal.panel._send", return_value="sent"):
            out = shadow_idea_alerts(self.NOW)
        self.assertEqual(len(out["sent"]), 4)                                # max_per_day
        self.assertNotIn("OLD", out["sent"])                                 # entry window over
        self.assertEqual(out.get("skipped"), "daily shadow-idea limit reached")

    def test_the_idea_changes_nothing_else(self):
        from backend.journal.panel import shadow_idea_alerts, was_alerted
        from backend.journal.store import add_records, list_records
        from backend.signals.selection import open_positions
        add_records([rec()])
        with mock.patch("backend.journal.panel._send", return_value="sent"):
            shadow_idea_alerts(self.NOW)
        r = list_records()[0]
        self.assertEqual(r["decision"], "shortlisted")
        self.assertFalse(was_alerted(r))                                     # no stop-move messages, not in Today P&L
        self.assertEqual(open_positions(["stock_futures"], live_only=True), set())

    def test_switch_in_the_live_config(self):
        from backend.decision.config import get_config
        c = get_config().global_.ai_panel.shadow_ideas
        self.assertTrue(c.enabled)
        self.assertEqual((c.max_per_day, c.max_per_scan), (4, 1))


if __name__ == "__main__":
    unittest.main()
