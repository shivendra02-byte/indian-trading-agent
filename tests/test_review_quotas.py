"""Per-book AI review shares, top-of-scan selection and shadow strategies (agreed 23 Nov 2026)."""

import json
import unittest
from datetime import datetime
from unittest import mock

from tests._support import BeforeDec8, IsolatedStateTestCase


def approve(prompt):
    return json.dumps({"decision": "approve", "confidence": 80, "reasons": ["ok"], "risks": []}), "m"


class QuotaTests(BeforeDec8, IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.sent = []
        p = mock.patch("backend.notifications.telegram.send_html_message",
                       side_effect=lambda text, reply_markup=None: self.sent.append(text) or {"ok": True})
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch("backend.journal.panel.limit_block", return_value=None)
        p2.start()
        self.addCleanup(p2.stop)
        # cash swing is shadow since 4 Dec 2026; these tests keep checking the cash book's live quota
        from backend.decision.config import GlobalCfg
        real = GlobalCfg.is_shadow
        p3 = mock.patch.object(GlobalCfg, "is_shadow",
                               lambda self, seg, setup=None: seg != "cash_swing" and real(self, seg, setup))
        p3.start()
        self.addCleanup(p3.stop)

    def add(self, symbol, ts, score=70, segment="stock_futures", setup="pullback"):
        from backend.journal.store import add_records
        add_records([{"segment": segment, "symbol": symbol, "instrument_token": 1, "exchange": "NFO",
                      "signal_date": ts[:10], "signal_ts": ts, "setup": setup, "direction": "long",
                      "regime": "STRONG_UP", "score": score, "decision": "shortlisted", "entry": 100.0,
                      "stop": 96.0, "target": 108.0, "rr": 2.0, "entry_date": ts[:10],
                      "fill_until": "2026-11-23T23:00:00", "time_stop_date": "2026-11-25",
                      "extra": {"tradingsymbol": symbol}, "stages": []}])

    def rec(self, symbol):
        from backend.journal.store import list_records
        return next(r for r in list_records() if r["symbol"] == symbol)

    def test_config_values(self):
        from backend.decision.config import get_config
        g = get_config().global_
        self.assertEqual(g.ai_panel.reviews_per_day, {"futures": 3, "mcx": 2, "cash": 2, "option_spreads": 2})
        self.assertEqual(g.ai_panel.top_per_scan_books, {"mcx": 2, "cash": 2})
        self.assertEqual((g.ai_panel.reserved_after["futures"].after, g.ai_panel.reserved_after["futures"].reviews),
                         ("13:15", 1))
        self.assertEqual(g.limits.max_ai_evaluations_day, 9)
        self.assertEqual(sorted(g.shadow_strategies),
                         ["cash_reversal", "cash_swing", "cup_handle", "nifty_options", "nr7", "orb",
                          "reversal", "rsi14_fade", "rsi2_fade", "trend_pullback", "trendline_bounce",
                          "trendline_break", "triangle_breakout", "vcp", "wolfe"])

    def test_only_top_score_of_a_scan_is_reviewed(self):
        from backend.journal.panel import review_pending
        self.add("LOW", "2026-11-23T09:15:00", score=65)
        self.add("TOP", "2026-11-23T09:15:00", score=82)
        self.add("IDX", "2026-11-23T09:15:00", score=70, segment="index_futures")   # same futures book
        self.add("GOLDM", "2026-11-23T09:15:00", score=60, segment="mcx")            # other book
        out = review_pending(datetime(2026, 11, 23, 10, 20), llm_call=approve)
        self.assertEqual(sorted(out["approved"]), ["GOLDM", "TOP"])
        self.assertIn("lower score than TOP", self.rec("LOW")["panel"]["skipped"])
        self.assertEqual(self.rec("IDX")["panel_decision"], "not_sent")
        self.assertEqual(self.rec("LOW")["decision"], "shortlisted")      # still tracked
        self.assertEqual(len(self.sent), 2)                                # no alert for the skipped ones

    def test_third_futures_review_kept_for_afternoon(self):
        from backend.journal.panel import review_pending
        for i, hh in enumerate(("09", "10", "11")):
            self.add(f"M{i}", f"2026-11-23T{hh}:15:00")
        out = review_pending(datetime(2026, 11, 23, 12, 20), llm_call=approve)
        self.assertEqual(out["approved"], ["M0", "M1"])
        self.assertIn("kept for later", self.rec("M2")["panel"]["skipped"])
        self.add("PM", "2026-11-23T13:15:00")
        out = review_pending(datetime(2026, 11, 23, 14, 20), llm_call=approve)
        self.assertEqual(out["approved"], ["PM"])
        self.add("PM2", "2026-11-23T14:15:00")
        out = review_pending(datetime(2026, 11, 23, 15, 20), llm_call=approve)
        self.assertEqual(out["approved"], [])
        self.assertIn("futures AI reviews used (3/day)", self.rec("PM2")["panel"]["skipped"])

    def test_books_have_own_shares(self):
        from backend.journal.panel import review_pending, usage_today
        self.add("G1", "2026-11-23T17:00:00", segment="mcx")
        self.add("G2", "2026-11-23T18:00:00", segment="mcx")
        self.add("G3", "2026-11-23T19:00:00", segment="mcx")
        self.add("C1", "2026-11-23", segment="cash_swing")
        out = review_pending(datetime(2026, 11, 23, 19, 5), llm_call=approve)
        self.assertEqual(sorted(out["approved"]), ["C1", "G1", "G2"])            # MCX share 2 since 25 Nov 2026
        self.assertIn("mcx AI reviews used (2/day)", self.rec("G3")["panel"]["skipped"])
        u = usage_today(datetime(2026, 11, 23).date())
        self.assertEqual((u["ai_books"]["mcx"]["used"], u["ai_books"]["cash"]["used"]), (2, 1))

    def test_mcx_sends_two_per_scan(self):
        """25 Nov 2026: gold and silver signalled on the same bar; only silver was reviewed."""
        from backend.journal.panel import review_pending
        self.add("SILVERM", "2026-11-23T11:00:00", score=89, segment="mcx")
        self.add("GOLDM", "2026-11-23T11:00:00", score=84, segment="mcx")
        self.add("CRUDEOILM", "2026-11-23T11:00:00", score=70, segment="mcx")
        self.add("AAA", "2026-11-23T11:00:00", score=80)
        self.add("BBB", "2026-11-23T11:00:00", score=75)            # futures keep 1 per scan
        out = review_pending(datetime(2026, 11, 23, 11, 5), llm_call=approve)
        self.assertEqual(sorted(out["approved"]), ["AAA", "GOLDM", "SILVERM"])
        self.assertIn("lower score than SILVERM", self.rec("CRUDEOILM")["panel"]["skipped"])
        self.assertIn("lower score than AAA", self.rec("BBB")["panel"]["skipped"])

    def test_cash_sends_two_per_scan(self):
        """3 Dec 2026: the second cash swing pick of a scan was never reviewed."""
        from backend.journal.panel import review_pending
        self.add("MAHABANK", "2026-11-23", score=82, segment="cash_swing")
        self.add("RADICO", "2026-11-23", score=78, segment="cash_swing")
        self.add("THIRD", "2026-11-23", score=70, segment="cash_swing")
        out = review_pending(datetime(2026, 11, 23, 15, 50), llm_call=approve)
        self.assertEqual(sorted(out["approved"]), ["MAHABANK", "RADICO"])
        self.assertIn("lower score than", self.rec("THIRD")["panel"]["skipped"])

    def test_shadow_strategies_not_reviewed_or_alerted(self):
        from backend.journal.panel import review_pending
        self.add("CUP", "2026-11-23", segment="cup_handle")
        self.add("WOLF", "2026-11-23", segment="wolfe", score=90)
        self.add("ORB1", "2026-11-23T09:45:00", setup="orb", score=95)
        out = review_pending(datetime(2026, 11, 23, 16, 0), llm_call=approve)
        self.assertEqual(out["approved"], [])
        for s in ("CUP", "WOLF", "ORB1"):
            self.assertEqual(self.rec(s)["panel"]["skipped"], "shadow strategy: tracked, not reviewed")
        self.assertEqual(self.sent, [])

    def test_momentum_is_live_at_half_risk(self):
        # 10 Dec 2026: the momentum book left shadow (Telegram on) at 0.5% risk per trade
        from unittest import mock
        from backend.momentum.book import _alert, settings
        with mock.patch("backend.notifications.telegram.send_message") as send:
            self.assertEqual(_alert("hello"), "sent")
        send.assert_called_once_with("hello")
        self.assertEqual(settings()["risk_per_trade_pct"], 0.5)

    def test_reserve_cannot_exceed_share(self):
        from pydantic import ValidationError
        from backend.decision.config import AiPanelCfg
        with self.assertRaises(ValidationError):
            AiPanelCfg(reviews_per_day={"futures": 1}, reserved_after={"futures": {"after": "13:15", "reviews": 2}})


if __name__ == "__main__":
    unittest.main()
