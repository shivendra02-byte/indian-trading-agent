"""Strategy trim of 4 Dec 2026 (after the first all-setups backtest): what is live, shadow and
retired; the shadow AI review and the AI approved-vs-rejected comparison; costs in the
all-setups batch; the futures_trimmed experiment. No network."""

import json
import unittest
from datetime import date, datetime
from unittest import mock

from tests._support import LineUpBeforeDec21, BeforeDec8, IsolatedStateTestCase

NOW = datetime(2026, 11, 23, 10, 20)


def reply(decision="approve", conf=80):
    return lambda prompt: (json.dumps({"decision": decision, "confidence": conf, "reasons": ["r"], "risks": []}),
                           "test-model")


class TrimConfigTests(LineUpBeforeDec21, unittest.TestCase):
    def test_live_books_after_the_trim(self):
        from backend.decision.config import get_config, instrument_or_live
        from backend.options import spread_v2
        from backend.signals import nr7
        cfg = get_config()
        g = cfg.global_
        self.assertTrue(g.is_shadow("cash_swing"))
        self.assertFalse(instrument_or_live("vcp").enabled)
        self.assertFalse(instrument_or_live("cash_reversal").enabled)
        self.assertFalse(nr7.settings()["enabled"])
        self.assertTrue(g.is_shadow("nifty_options"))             # kept as shadow (premiums are being recorded)
        v2 = spread_v2.settings()
        self.assertNotIn("1h", v2["variants"])
        self.assertEqual(v2["no_debit"], ["bull_call"])
        for live in ("option_spreads", "mcx", "index_futures", "stock_futures"):
            self.assertTrue(cfg.instrument(live).enabled, live)
            self.assertFalse(g.is_shadow(live), live)
        sr = g.ai_panel.shadow_review
        self.assertTrue(sr.enabled)
        self.assertEqual((sr.max_per_day, sr.include_shadow_strategies), (10, False))

    def test_futures_trimmed_rule_set(self):
        from backend.decision.config import available_rule_sets, get_config, use_config
        from backend.signals.setups import apply_blocked_setups
        with use_config(available_rule_sets()["futures_trimmed"]):
            blocks = get_config().instrument("stock_futures").model_extra["blocked_setups"]
            index_blocks = get_config().instrument("index_futures").model_extra["blocked_setups"]
        cands = [{"setup": "pullback", "direction": "long", "valid": True},
                 {"setup": "pullback", "direction": "short", "valid": True},
                 {"setup": "breakout", "direction": "long", "valid": True},
                 {"setup": "breakout", "direction": "short", "valid": True}]
        apply_blocked_setups(cands, blocks, "MODERATE_UP")
        self.assertEqual([c["valid"] for c in cands], [False, True, True, False])
        down = [{"setup": "pullback", "direction": "short", "valid": True}]
        apply_blocked_setups(down, blocks, "STRONG_DOWN")
        self.assertFalse(down[0]["valid"])
        self.assertEqual(len(index_blocks), 1)                     # index futures unchanged


class ShadowReviewTests(BeforeDec8, IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        p = mock.patch("backend.notifications.telegram.send_html_message", return_value={"ok": True})
        self.send = p.start()
        self.addCleanup(p.stop)

    LATER = ("panel_decision", "panel", "pnl_r", "track_status", "exit_ts")

    def add(self, symbol, score=70, segment="stock_futures", setup="pullback", **kw):
        from backend.journal.store import add_records, list_records, update_record
        later = {k: kw.pop(k) for k in self.LATER if k in kw}
        base = {"segment": segment, "symbol": symbol, "instrument_token": 1, "exchange": "NFO",
                "signal_date": "2026-11-23", "signal_ts": "2026-11-23T09:15:00", "setup": setup,
                "direction": "long", "regime": "STRONG_UP", "score": score, "decision": "shortlisted",
                "entry": 100.0, "stop": 96.0, "target": 108.0, "rr": 2.0, "entry_date": "2026-11-23",
                "fill_until": "2026-11-23T12:15:00", "time_stop_date": "2026-11-25",
                "extra": {"tradingsymbol": f"{symbol}26DECFUT", "lots": 1}}
        add_records([{**base, **kw}])
        if later:
            rid = next(r["id"] for r in list_records() if r["symbol"] == symbol)
            update_record(rid, later)

    def rec(self, symbol):
        from backend.journal.store import list_records
        return next(r for r in list_records() if r["symbol"] == symbol)

    def test_skipped_trade_gets_a_stored_shadow_verdict_only(self):
        from backend.journal.panel import evaluations_today, review_pending
        self.add("TOP", score=82)
        self.add("LOW", score=65)                                  # lower in the same scan → not_sent
        out = review_pending(NOW, llm_call=reply("approve"))
        self.assertEqual(out["approved"], ["TOP"])
        self.assertEqual(out["shadow_reviews"], [{"symbol": "LOW", "approved": True}])
        low = self.rec("LOW")
        self.assertEqual((low["decision"], low["panel_decision"]), ("shortlisted", "not_sent"))   # unchanged
        self.assertEqual(low["panel"]["shadow"]["decision"], "approve")
        self.assertEqual(evaluations_today(NOW.date()), 1)        # outside the live budget
        self.assertEqual(self.send.call_count, 1)                  # only TOP was alerted
        again = review_pending(NOW, llm_call=reply("reject"))
        self.assertNotIn("shadow_reviews", again)                  # reviewed once

    def test_shadow_strategies_and_the_daily_limit(self):
        from backend.journal.panel import shadow_reviews
        self.add("ORB1", setup="orb", panel_decision="not_sent", panel={"skipped": "shadow strategy"})
        for i in range(12):
            self.add(f"S{i}", score=60 + i, signal_ts=f"2026-11-23T{9 + i // 6:02d}:{15 + i % 6:02d}:00",
                     panel_decision="not_sent", panel={"skipped": "budget"})
        out = shadow_reviews(NOW, reply("reject"))
        reviewed = [r["symbol"] for r in out["reviewed"]]
        self.assertEqual(len(reviewed), 10)                        # max_per_day
        self.assertNotIn("ORB1", reviewed)                         # shadow strategy not reviewed
        self.assertEqual(reviewed[0], "S11")                       # best score first
        self.assertEqual(shadow_reviews(NOW, reply())["status"], "skipped")

    def test_ai_comparison_groups(self):
        from backend.journal.panel import ai_comparison
        common = {"track_status": "closed", "exit_ts": "2026-11-24T10:15:00"}
        self.add("A1", decision="approved", panel_decision="approve", pnl_r=2.0, **common)
        self.add("R1", decision="rejected_panel", panel_decision="reject", pnl_r=-1.0, **common)
        self.add("SY", panel_decision="not_sent", pnl_r=1.0,
                 panel={"shadow": {"decision": "approve", "approved": True}}, **common)
        self.add("SN", panel_decision="not_sent", pnl_r=-1.0,
                 panel={"shadow": {"decision": "reject", "approved": False}}, **common)
        self.add("NR", panel_decision="not_sent", pnl_r=0.5, **common)
        self.add("ORB", setup="orb", panel_decision="not_sent", pnl_r=3.0, **common)   # shadow strategy: left out
        out = ai_comparison()
        # after charges (31 Dec 2026): no size is stored here, so the estimated cost, 0.02R a trade, comes off
        self.assertEqual((out["ai_says_yes"]["n"], out["ai_says_yes"]["avg_r"]), (2, 1.48))
        self.assertEqual((out["ai_says_no"]["n"], out["ai_says_no"]["avg_r"]), (2, -1.02))
        self.assertEqual(out["not_reviewed"]["n"], 1)
        self.assertIn("too early", out["verdict"])


class BatchCostTests(unittest.TestCase):
    def test_cost_in_r(self):
        from backend.backtest.batch import cost_r
        # 4 bps a side on a 1,000 stock with a 10-point stop: 2 × 0.0004 × 1000 / 10 = 0.08R
        self.assertEqual(cost_r(1000.0, 990.0, 4.0), 0.08)
        self.assertIsNone(cost_r(1000.0, None, 4.0))
        self.assertIsNone(cost_r(1000.0, 990.0, 0))

    def test_costs_come_off_r_and_spreads_are_left_alone(self):
        from backend.backtest.batch import _trade, apply_costs, stats
        rows = [_trade("orb_proxy", entry=1000.0, stop=990.0, pnl_r=1.0, shortlisted=True),
                _trade("orb_proxy", entry=1000.0, stop=990.0, pnl_r=-1.0, shortlisted=True)]
        note = apply_costs("orb_proxy", rows)
        self.assertIn("4 bps per side", note)
        self.assertEqual([r["pnl_r"] for r in rows], [0.92, -1.08])
        s = stats(rows)
        self.assertEqual((s["avg_r"], s["avg_r_before_costs"]), (-0.08, 0.0))
        apply_costs("orb_proxy", rows)                             # never twice
        self.assertEqual(rows[0]["pnl_r"], 0.92)
        spread = [_trade("option_spreads", entry=30.0, pnl_r=0.5)]
        self.assertIsNone(apply_costs("option_spreads", spread))
        self.assertEqual(spread[0]["pnl_r"], 0.5)

    def test_default_batch_leaves_out_retired_setups(self):
        from backend.backtest import batch
        captured = {}
        with mock.patch.object(batch, "ensure_table"), \
                mock.patch.object(batch.threading, "Thread") as thread, \
                mock.patch.object(batch, "get_db") as db:
            db.return_value.__enter__.return_value.execute.return_value.lastrowid = 1
            batch.start_batch(date(2026, 1, 1), date(2026, 6, 1))
            captured["keys"] = thread.call_args.kwargs["args"][4]
        self.assertNotIn("vcp", captured["keys"])
        self.assertNotIn("nr7_proxy", captured["keys"])
        self.assertNotIn("cash_swing", captured["keys"])   # retired 22 Dec 2026
        self.assertIn("momentum", captured["keys"])


if __name__ == "__main__":
    unittest.main()
