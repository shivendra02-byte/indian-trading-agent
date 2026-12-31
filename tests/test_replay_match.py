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


class LiveReasonTests(IsolatedStateTestCase, unittest.TestCase):
    """31 Dec 2026: why the live scan did not take a backtest signal."""

    def setUp(self):
        super().setUp()
        from backend.db import get_db
        from backend.signals.cash_swing import ensure_scan_tables
        ensure_scan_tables()
        lot = "1 lot risks ₹15,082, more than the per-trade limit (₹10,000)"
        with get_db() as conn:
            conn.execute("INSERT INTO scan_runs (id, segment, signal_date, started_at, status, detail) VALUES "
                         "(7, 'fno_1h', '2026-12-09', 'x', 'ok', ?)", (json.dumps({"signal_bar": "2026-12-09T12:15"}),))
            for sym, setup, direction, why in (
                    ("TCS", None, None, f"long breakout: {lot}; short pullback: 1H EMA20 not below EMA50; trend up"),
                    ("SRF", None, None, "short 10-bar breakdown: volume 0.9x < 1.2x"),
                    ("HAL", None, None, "stale daily bars (last 2026-12-07)"),
                    ("INFY", "breakout", "long", "volume 1.1x < 1.5x"),
                    ("NBCC", "breakout_10", "short", None)):
                conn.execute("INSERT INTO scan_candidates (run_id, segment, signal_date, symbol, setup, direction, valid, "
                             "reject_reason) VALUES (7, 'fno_1h', '2026-12-09', ?, ?, ?, 0, ?)", (sym, setup, direction, why))

    def why(self, sym, setup="breakout", direction="long", ts="2026-12-09T12:15:00"):
        return rm.live_reasons([rep(sym, ts, setup, direction, 1.0)])[0]

    def test_the_setups_own_reason(self):
        self.assertTrue(self.why("TCS").startswith("1 lot risks ₹15,082"))
        self.assertNotIn("EMA20", self.why("TCS"))
        self.assertEqual(self.why("SRF", "breakout_10", "short"), "volume 0.9x < 1.2x")
        self.assertEqual(self.why("INFY"), "volume 1.1x < 1.5x")

    def test_the_other_cases_say_what_is_known(self):
        self.assertEqual(self.why("HAL"), "stale daily bars (last 2026-12-07)")
        self.assertIn("another setup (short breakout_10)", self.why("NBCC", "pullback", "short"))
        self.assertIn("did not see this setup", self.why("SRF"))
        self.assertEqual(self.why("TITAN"), "stock not in that live scan")
        self.assertEqual(self.why("TCS", ts="2026-12-09T13:15:00"), "no completed live scan for this hour")

    def test_the_backtest_report_counts_them(self):
        from unittest import mock as m
        run = {"id": 76, "status": "done", "segment": "stock_futures_proxy", "rule_set": "current", "start_date": "2026-12-01",
               "end_date": "2026-12-14", "trades": [{**rep("TCS", "2026-12-09T12:15:00", "breakout", "long", -1.0),
                                                     "decision": "passed", "shortlisted": True}]}
        with m.patch("backend.backtest.engine.get_run", return_value=run):
            out = rm.backtest_report(76)
        self.assertEqual(out["summary"]["replay_only_by_live_reason"], {"one lot is too big": 1})
        with m.patch("builtins.print") as p:
            rm._print(out, True)
        self.assertIn("1 lot risks", " ".join(str(c.args[0]) for c in p.call_args_list))


if __name__ == "__main__":
    unittest.main()
