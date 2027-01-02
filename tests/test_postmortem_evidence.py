"""Post-mortem evidence rules (asked 5 Dec 2026): separate days, hidden ratios, rolling 8 weeks,
funnel stages (does the AI add value?), live vs backtest range, no_follow_through tag, regime
for books that don't record one."""

import unittest
from datetime import date, timedelta
from unittest import mock

from tests._support import BeforeDec8, IsolatedStateTestCase


def _row(pnl, day, **kw):
    return {"pnl_r": pnl, "mfe_r": max(pnl, 0.2), "mae_r": 0.3, "signal_date": day, "exit_ts": f"{day}T15:05:00",
            "segment": "stock_futures", "setup": "pullback", "direction": "long", "decision": "shortlisted",
            "panel": {"alert": "sent"}, **kw}


def _days(n, start=date(2026, 9, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


class EvidenceStatsTests(unittest.TestCase):
    def test_clustered_trades_are_not_evidence_and_ratios_are_hidden(self):
        from backend.journal.postmortem import _stats
        rows = [_row(1.0 if i % 2 else -0.5, d) for i, d in enumerate(_days(2) * 15)]   # 30 trades, 2 days
        s = _stats(rows)
        self.assertEqual((s["n"], s["days"], s["evidence"]), (30, 2, False))
        self.assertTrue(s["ratios_hidden"])
        self.assertIsNone(s["sharpe_annual"])
        self.assertIsNone(s["sortino_trade"])
        self.assertIsNotNone(s["avg_r"])

    def test_spread_out_trades_are_evidence_with_ratios(self):
        from backend.journal.postmortem import _stats
        rows = [_row(1.0 if i % 2 else -0.5, d) for i, d in enumerate(_days(15) * 2)]   # 30 trades, 15 days
        s = _stats(rows)
        self.assertEqual((s["n"], s["days"], s["evidence"]), (30, 15, True))
        self.assertNotIn("ratios_hidden", s)
        self.assertIsNotNone(s["sharpe_trade"])
        self.assertIsNotNone(s["sd_r"])

    def test_empty_group(self):
        from backend.journal.postmortem import _stats
        self.assertEqual(_stats([])["n"], 0)


class StageAndTagTests(unittest.TestCase):
    def test_stages(self):
        from backend.journal.postmortem import _stage
        self.assertEqual(_stage({"decision": "approved"}), "ai_approved")
        self.assertEqual(_stage({"decision": "rejected_panel"}), "ai_rejected")
        self.assertEqual(_stage({"decision": "shortlisted", "panel_decision": "not_sent"}), "not_sent")
        self.assertEqual(_stage({"decision": "shortlisted", "panel_decision": "error"}), "ai_error")
        self.assertEqual(_stage({"decision": "shortlisted"}), "shortlisted")
        # 2 Jan 2027: rules-only sweeps were called AI-approved
        rules = [{"stage": "ai_panel", "decision": "not_applicable", "reason": "rules-only book"}]
        self.assertEqual(_stage({"decision": "approved", "panel_decision": "rules"}), "rules_approved")
        self.assertEqual(_stage({"decision": "shortlisted", "panel_decision": "not_sent", "stages": rules}), "rules_not_sent")
        self.assertEqual(_stage({"decision": "approved", "panel_decision": "approve"}), "ai_approved")
        from backend.journal.postmortem import _book
        self.assertEqual(_book({"segment": "stock_futures", "setup": "sweep_range", "signal_date": "2026-12-28",
                                "decision": "shortlisted", "panel": {"alert": "sent"}}), "paper")
        self.assertEqual(_stage({"decision": "below_score"}), "below_score")
        self.assertEqual(_stage({"decision": "not_selected"}), "not_selected")

    def test_time_exit_loss_is_no_follow_through_not_bad_entry(self):
        from backend.journal.postmortem import tag_trade
        rec = {"direction": "long", "pnl_r": -0.06, "mfe_r": 0.47, "exit_reason": "time_stop", "target": 108.0,
               "extra": {}}
        self.assertEqual(tag_trade(rec, [], []), ["no_follow_through"])
        self.assertEqual(tag_trade({**rec, "pnl_r": -1.0, "exit_reason": "stop"}, [], []), ["bad_entry"])


class LiveVsBacktestTests(BeforeDec8, IsolatedStateTestCase, unittest.TestCase):
    def expectation(self, **kw):
        return {"stock_futures": {"run_id": 47, "same_rules_as_live": True,
                                  "shortlisted": {"n": 148, "win_rate": 45.0, "avg_r": 0.0, "sd_r": 1.2, **kw}}}

    def test_too_few_live_trades(self):
        from backend.journal.postmortem import live_vs_backtest
        out = live_vs_backtest([_row(1.0, "2026-12-01")] * 3, self.expectation())
        self.assertEqual(out["stock_futures"]["verdict"], "too_few")

    def test_inside_and_below(self):
        from backend.journal.postmortem import live_vs_backtest
        days = _days(20)
        ok = [_row(1.5 if i % 2 else -1.0, d) for i, d in enumerate(days)]        # 50% wins, +0.25R
        got = live_vs_backtest(ok, self.expectation())["stock_futures"]
        self.assertEqual(got["verdict"], "inside", got)
        self.assertEqual(len(got["win_rate_range"]), 2)
        bad = [_row(-1.0 if i % 10 else 1.0, d) for i, d in enumerate(days)]      # 10% wins
        self.assertEqual(live_vs_backtest(bad, self.expectation())["stock_futures"]["verdict"], "below")

    def test_shadow_strategy_rows_are_not_the_live_book(self):
        from backend.journal.postmortem import live_vs_backtest
        rows = [_row(1.0, d, setup="orb") for d in _days(20)]
        self.assertEqual(live_vs_backtest(rows, self.expectation())["stock_futures"]["verdict"], "too_few")

    def test_old_backtest_without_spread_has_no_r_range(self):
        from backend.journal.postmortem import live_vs_backtest
        rows = [_row(1.5 if i % 2 else -1.0, d) for i, d in enumerate(_days(20))]
        got = live_vs_backtest(rows, self.expectation(sd_r=None))["stock_futures"]
        self.assertNotIn("avg_r_range", got)
        self.assertEqual(got["verdict"], "inside")


class RollingSummaryTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.journal.store import add_records, list_records, update_record
        base = dict(instrument_token=1, exchange="NFO", direction="long", regime=None, score=70, entry=100.0,
                    stop=96.0, target=108.0, fill_until="2026-11-23T12:15:00", time_stop_date="2026-11-26",
                    segment="stock_futures", setup="pullback")
        rows = [
            ("AAA", "2026-11-23", "approved", None, "mcx"),
            ("BBB", "2026-11-24", "rejected_panel", None, "stock_futures"),
            ("CCC", "2026-11-25", "shortlisted", "not_sent", "stock_futures"),
            ("DDD", "2026-10-12", "approved", None, "stock_futures"),       # 7 weeks back: rolling only
            ("EEE", "2026-09-07", "approved", None, "stock_futures"),       # older than 8 weeks
        ]
        add_records([{**base, "symbol": s, "signal_date": d, "entry_date": d, "signal_ts": f"{d}T10:15:00",
                      "decision": dec, "segment": seg} for s, d, dec, _, seg in rows])
        for r in list_records():
            update_record(r["id"], {"track_status": "closed", "fill_ts": r["signal_ts"],
                                    "exit_ts": r["signal_ts"].replace("10:15", "14:15"), "exit_reason": "stop",
                                    "pnl_r": -1.0, "mfe_r": 0.1, "mae_r": 1.0, "pnl_rupees": -5000})
        panel = {s: p for s, _, _, p, _ in rows if p}
        for r in list_records():
            if r["symbol"] in panel:
                update_record(r["id"], {"panel_decision": panel[r["symbol"]]})

    def test_rolling_window_stages_and_regime(self):
        from backend.journal.postmortem import get_postmortem, run_weekly_postmortem
        with mock.patch("backend.signals.market_context.nifty_regime_on", return_value="SIDEWAYS"):
            run_weekly_postmortem(date(2026, 11, 28), with_ai=False, tagger=lambda r: ["bad_entry"])
        pm = get_postmortem("2026-11-23")
        s = pm["summary"]
        self.assertEqual(s["closed"], 3)
        self.assertEqual(s["rolling"]["closed"], 4)                # DDD in, EEE out
        self.assertEqual(s["rolling"]["from"], "2026-10-05")
        self.assertEqual(set(s["by_stage"]), {"ai_approved", "ai_rejected", "not_sent"})
        self.assertEqual(s["rolling"]["ai_value"]["rejected_or_not_sent"]["n"], 2)
        self.assertFalse(s["rolling"]["ai_value"]["evidence"])
        self.assertEqual(s["by_setup_basis"], "paper")
        # NSE records without a regime get NIFTY's; MCX ones don't
        self.assertEqual(s["by_regime"]["SIDEWAYS"]["n"], 2)
        self.assertEqual(s["by_regime"]["n/a"]["n"], 1)
        stages = {t["symbol"]: t["stage"] for t in pm["trades"]}
        self.assertEqual(stages["CCC"], "not_sent")
        # 2 Jan 2027: shortlisted but never sent to the owner is not a live trade
        books = {t["symbol"]: t["book"] for t in pm["trades"]}
        self.assertEqual((books["AAA"], books["CCC"]), ("paper", "not_alerted"))
        for part in (s["books"], s["rolling"]["books"]):
            self.assertEqual(part["not_alerted"]["n"], 1)
        self.assertEqual((s["books"]["paper"]["n"], s["rolling"]["books"]["paper"]["n"]), (1, 2))
        self.assertEqual(s["other_books"]["week"]["live_total"]["n"], 1)


class MarketContextTests(IsolatedStateTestCase, unittest.TestCase):
    def test_no_nifty_instrument_gives_none(self):
        from backend.signals.market_context import clear_cache, nifty_regime_on
        clear_cache()
        self.assertIsNone(nifty_regime_on(date(2026, 12, 3)))


if __name__ == "__main__":
    unittest.main()
