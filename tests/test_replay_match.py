"""Replay vs journal matching report and the replay's volume ratio (21 Dec 2026)."""
import json
import unittest
from unittest import mock

from backend import mcx_replay, replay_match as rm
from tests._support import IsolatedStateTestCase


def rep(sym, ts, setup, direction, pnl, taken=True, entry=100.0, vol=2.1):
    return {"symbol": sym, "signal_ts": ts, "setup": setup, "direction": direction, "entry": entry, "stop": 98.0,
            "target": 104.0, "score": 70, "taken": taken, "pnl_r": pnl, "vol_ratio": vol, "result": "x"}


def jou(i, sym, ts, setup, direction, pnl, decision="approved"):
    return {"id": i, "symbol": sym, "signal_ts": ts, "setup": setup, "direction": direction, "decision": decision,
            "taken": decision in rm.TAKEN_DECISIONS, "score": 70, "entry": 100.0, "stop": 98.0, "target": 104.0,
            "pnl_r": pnl, "rule_version": "v1-abc", "vol_ratio": None}


class MatchTests(unittest.TestCase):
    def test_four_groups(self):
        out = rm.match(
            [rep("GOLDM", "2026-12-10T10:00", "breakout", "long", 1.0),
             rep("SILVERM", "2026-12-10T11:00", "breakout", "short", -1.0),          # setup name differs
             rep("ZINCMINI", "2026-12-11T12:00", "pullback", "long", 2.0)],          # replay only
            [jou(1, "GOLDM", "2026-12-10T10:00:00", "breakout", "long", 1.05),
             jou(2, "SILVERM", "2026-12-10T11:00:00", "breakout_10", "short", -1.0),
             jou(3, "CRUDEOILM", "2026-12-12T09:00:00", "mcx_trend", "short", 0.5)])   # journal only
        s = out["summary"]
        self.assertEqual((s["matched"], s["setup_differs"], s["replay_only"], s["journal_only"]), (1, 1, 1, 1))
        m = out["matched"][0]
        self.assertTrue(m["same_outcome"])
        self.assertEqual(m["entry_diff_pct"], 0.0)
        self.assertEqual(m["vol_ratio"], 2.1)
        self.assertEqual(out["setup_differs"][0]["replay_setup"], "breakout")
        self.assertEqual(s["replay_only_r"], 2.0)
        self.assertEqual(s["journal_only_by_rule_version"], {"v1-abc": 1})

    def test_different_outcome_is_flagged(self):
        out = rm.match([rep("GOLDM", "2026-12-10T10:00", "breakout", "long", -1.0)],
                       [jou(1, "GOLDM", "2026-12-10T10:00:00", "breakout", "long", 2.0)])
        self.assertFalse(out["matched"][0]["same_outcome"])
        self.assertEqual(out["matched"][0]["r_diff"], -3.0)


class JournalAndSourcesTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.journal import store
        store.ensure_journal_table()
        from backend.db import get_db
        with get_db() as conn:
            for i, (decision, day) in enumerate((("approved", "2026-12-10"), ("soft_rejected", "2026-12-10"),
                                                 ("not_selected", "2026-12-11"), ("approved", "2026-11-01"))):
                conn.execute(
                    "INSERT INTO trade_journal (segment, symbol, instrument_token, exchange, signal_date, signal_ts, "
                    "setup, direction, decision, entry, stop, target, entry_date, fill_until, time_stop_date, extra, "
                    "pnl_r) VALUES ('mcx', 'GOLDM', 1, 'MCX', ?, ?, 'breakout', 'long', ?, 100, 98, 104, ?, ?, ?, ?, 1.0)",
                    (day, f"{day}T1{i}:00:00", decision, day, day, day, json.dumps({"vol_ratio": 2.4})))

    def test_only_valid_records_in_the_window(self):
        rows = rm.journal_records("mcx", "2026-12-01", "2026-12-31")
        self.assertEqual([r["decision"] for r in rows], ["approved", "not_selected"])
        self.assertEqual(rows[0]["vol_ratio"], 2.4)
        self.assertTrue(rows[0]["taken"])
        self.assertFalse(rows[1]["taken"])

    def test_mcx_report_uses_the_live_rules(self):
        from datetime import date
        signals = [{**rep("GOLDM", "2026-12-10T10:00", "breakout", "long", 1.0), "rule_set": "new"},
                   {**rep("GOLDM", "2026-11-01T10:00", "breakout", "long", 1.0), "rule_set": "new"}]
        with mock.patch.object(mcx_replay, "replay", return_value={"signals": signals, "notes": []}) as r:
            out = rm.mcx_report(date(2026, 12, 1), date(2026, 12, 31))
        self.assertEqual(r.call_args.kwargs["rule_sets"], ("new",))
        self.assertEqual(out["summary"]["matched"], 1)
        self.assertEqual(out["summary"]["journal_only"], 1)

    def test_backtest_report_maps_the_futures_segment(self):
        from backend.backtest import engine
        run = {"status": "done", "segment": "stock_futures_proxy", "rule_set": "current",
               "start_date": "2026-12-01", "end_date": "2026-12-31",
               "trades": [{**rep("RELIANCE", "2026-12-10T10:15", "breakout", "long", 1.0), "decision": "passed",
                           "shortlisted": True}]}
        with mock.patch.object(engine, "get_run", return_value=run):
            out = rm.backtest_report(5)
        self.assertEqual(out["segment"], "stock_futures")
        self.assertEqual(out["summary"]["replay_only"], 1)
        self.assertTrue(out["notes"])
        with mock.patch.object(engine, "get_run", return_value={**run, "status": "running"}):
            with self.assertRaises(ValueError):
                rm.backtest_report(5)


class VolumeBandTests(unittest.TestCase):
    def test_bands(self):
        self.assertEqual([mcx_replay.volume_band(v) for v in (None, 1.2, 1.5, 1.99, 2.0, 2.9, 3.0, 7)],
                         ["vol n/a", "vol <1.5x", "vol 1.5-2x", "vol 1.5-2x", "vol 2-3x", "vol 2-3x",
                          "vol >=3x", "vol >=3x"])

    def test_summary_groups_closed_trades_by_setup_and_band(self):
        res = {"rule_sets": ["new"], "signals": [
            {"rule_set": "new", "setup": "breakout", "taken": True, "pnl_r": 1.0, "vol_ratio": 1.6,
             "symbol": "GOLDM", "session": "day", "regime": "x", "exit_reason": "target", "signal_ts": "2026-12-10T10:00"},
            {"rule_set": "new", "setup": "breakout", "taken": True, "pnl_r": -1.0, "vol_ratio": 2.5,
             "symbol": "GOLDM", "session": "day", "regime": "x", "exit_reason": "stop", "signal_ts": "2026-12-10T11:00"}]}
        by = mcx_replay.summary(res)["new"]["by_volume"]
        self.assertEqual(by["breakout vol 1.5-2x"]["total_r"], 1.0)
        self.assertEqual(by["breakout vol 2-3x"]["total_r"], -1.0)


if __name__ == "__main__":
    unittest.main()
