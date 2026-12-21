"""More trades, all tracked (asked 7 Dec 2026): MCX add-on after breakeven, near misses, and your
own trades compared with what the scans saw."""

import unittest
from datetime import date, datetime
from unittest import mock

from tests import test_signals, test_two_stage_and_cup
from tests._support import LineUpBeforeDec21, IsolatedStateTestCase


def rec(**kw):
    base = dict(instrument_token=1, exchange="MCX", signal_date="2026-12-07", signal_ts="2026-12-07T10:00:00",
                direction="short", regime="HIGH_VOL", score=70, entry=100.0, stop=104.0, target=92.0,
                entry_date="2026-12-07", fill_until="2026-12-07T12:00:00", time_stop_date="2026-12-09",
                segment="mcx", symbol="SILVERM", setup="breakout", decision="approved")
    return {**base, **kw}


def bar(ts, o, h, low, c):
    return {"ts": ts, "open": o, "high": h, "low": low, "close": c, "volume": 1}


class RiskFreeTimeTests(unittest.TestCase):
    def test_risk_free_ts_marks_the_bar_that_moved_the_stop_to_breakeven(self):
        from backend.journal.simulate import simulate
        bars = [bar("2026-12-07T10:00:00", 100, 100.5, 99.5, 100),       # fills at 100, risk 4
                bar("2026-12-07T11:00:00", 100, 100.5, 97, 97),          # 0.75R, stop stays
                bar("2026-12-07T12:00:00", 97, 97, 95.5, 95.8),          # 1.05R in favour, close beyond entry
                bar("2026-12-07T13:00:00", 95.8, 96, 95, 95.5)]
        rule = {"mode": "breakeven_trail", "breakeven_at_r": 1.0, "breakeven_lock_r": 0.0,
                "trail_start_r": 1.0, "trail_atr": 1.5}
        out = simulate(direction="short", entry=100, stop=104, target=88, atr=2.0, bars=bars,
                       fill_until="2026-12-07T12:00:00", time_stop_date="2026-12-31", exit_rule=rule)
        self.assertEqual(out["status"], "open")
        self.assertEqual(out["risk_free_ts"], "2026-12-07T12:00:00")
        fixed = simulate(direction="short", entry=100, stop=104, target=88, atr=2.0, bars=bars[:2],
                         fill_until="2026-12-07T12:00:00", time_stop_date="2026-12-31", exit_rule=rule)
        self.assertIsNone(fixed["risk_free_ts"])


class AddAfterBreakevenTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.journal.store import add_records, list_records, update_record
        add_records([rec(symbol="SILVERM"), rec(symbol="GOLDM")])
        ids = {r["symbol"]: r["id"] for r in list_records()}
        update_record(ids["SILVERM"], {"track_status": "open", "extra": {"stop_now": {"state": "breakeven"}}})
        update_record(ids["GOLDM"], {"track_status": "open", "extra": {"stop_now": {"state": "initial"}}})

    def test_live_mcx_frees_a_symbol_whose_stop_is_at_breakeven(self):
        from backend.signals.selection import add_after_breakeven, open_positions
        self.assertTrue(add_after_breakeven("mcx"))
        self.assertFalse(add_after_breakeven("stock_futures"))
        self.assertEqual(open_positions(["mcx"]), {("mcx", "GOLDM")})

    def test_baseline_rule_set_keeps_one_trade_per_commodity(self):
        from backend.decision.config import available_rule_sets, use_config
        from backend.signals.selection import open_positions
        with use_config(available_rule_sets()["mcx_single_trade"]):
            self.assertEqual(open_positions(["mcx"]), {("mcx", "GOLDM"), ("mcx", "SILVERM")})

    def test_baseline_rule_set_matches_live_apart_from_the_switch(self):
        from pathlib import Path
        def body(path):
            return [ln for ln in Path(path).read_text().splitlines() if not ln.startswith("#")]
        live, exp = body("config/decision_engine.yaml"), body("config/experiments/mcx_single_trade.yaml")
        # 10 Dec 2026: the half-size second trade (``second_trade``) is off there too: one trade per commodity
        skip = ("add_after_breakeven", "second_trade:")
        self.assertEqual([ln for ln in exp if not any(k in ln for k in skip)],
                         [ln for ln in live if not any(k in ln for k in skip)])


class NearMissTests(LineUpBeforeDec21, IsolatedStateTestCase, unittest.TestCase):
    def _breakout(self, **kw):
        from backend.signals.setups import evaluate
        bars = test_signals.SetupTests.breakout_bars(test_signals.SetupTests())
        return [c for c in evaluate(bars, test_two_stage_and_cup.downtrend_weekly(), "STRONG_UP",
                                    directions=("long",), **kw) if c["setup"] == "breakout"]

    def test_relaxed_recheck_turns_the_htf_miss_into_a_near_miss(self):
        from backend.signals import near_miss
        live = self._breakout()
        self.assertFalse(live[0]["trackable"])
        self.assertEqual(live[0]["reject_reason"], "higher-timeframe trend does not agree")
        relaxed = self._breakout(selection_mode="scored", htf_mode="penalty", require_permission=False)
        self.assertTrue(relaxed[0]["valid"], relaxed[0].get("reject_reason"))
        self.assertEqual(relaxed[0]["penalties"]["htf_against"], 20)
        picked = near_miss.pick(live, relaxed, min_score=0)
        self.assertEqual(len(picked), 1)
        nm = picked[0]
        self.assertFalse(nm["valid"])           # never ranked or shortlisted
        self.assertTrue(nm["trackable"])        # but journaled and tracked
        self.assertEqual(nm["near_miss"], "higher-timeframe trend does not agree")
        self.assertEqual(near_miss.pick(live, relaxed, min_score=101), [])

    def test_a_trackable_live_twin_is_not_journaled_twice(self):
        from backend.signals import near_miss
        live = [{"setup": "pullback", "direction": "long", "trackable": True, "valid": False}]
        relaxed = [{"setup": "pullback", "direction": "long", "trackable": True, "valid": True, "score": 80}]
        self.assertEqual(near_miss.pick(live, relaxed, 55), [])

    def test_journal_decision_and_postmortem_book(self):
        from backend.journal.postmortem import _book, _stage
        from backend.signals.fno import _journal_row
        r = {"segment": "mcx", "symbol": "GOLDM", "token": 1, "setup": "breakout", "direction": "short",
             "entry": 100, "stop": 104, "target": 92, "score": 66, "valid": False, "trackable": True,
             "near_miss": "4h trend against the trade", "reject_reason": "near miss: 4h trend against the trade"}
        row = _journal_row(r, date(2026, 12, 7), datetime(2026, 12, 7, 10), datetime(2026, 12, 7, 12),
                           date(2026, 12, 9), "MCX")
        self.assertEqual(row["decision"], "near_miss")
        self.assertEqual(row["extra"]["near_miss"], "4h trend against the trade")
        self.assertEqual(_book(row), "near_miss")
        self.assertEqual(_stage(row), "near_miss")

    def test_alerts_respect_the_per_scan_and_daily_caps(self):
        from backend.journal.store import add_records, list_records
        from backend.signals import near_miss
        ts = "2026-12-07T10:00:00"
        add_records([rec(symbol=s, decision="near_miss", score=sc, signal_ts=ts, extra={"near_miss": "x"})
                     for s, sc in (("GOLDM", 70), ("SILVERM", 80), ("CRUDEOILM", 60))])
        with mock.patch("backend.journal.panel._send", return_value="sent") as send:
            out = near_miss.alert_new(["mcx"], ts, date(2026, 12, 7))
        self.assertEqual(out["sent"], ["SILVERM"])        # best score, one per scan
        self.assertEqual(send.call_count, 1)
        sent = [r for r in list_records() if (r.get("panel") or {}).get("alert") == "sent"]
        self.assertEqual([r["symbol"] for r in sent], ["SILVERM"])
        # an alerted near miss never blocks a symbol for the live setups
        from backend.signals.selection import open_positions
        self.assertEqual(open_positions(["mcx"]), set())

    def test_live_config_turns_it_on_for_futures_and_mcx(self):
        from backend.signals import near_miss
        for seg in ("stock_futures", "index_futures", "mcx"):
            self.assertTrue(near_miss.settings(seg)["enabled"], seg)
        self.assertFalse(near_miss.settings("cash_swing")["enabled"])


class YourTradesVsSystemTests(IsolatedStateTestCase, unittest.TestCase):
    def test_signalled_rejected_and_not_scanned(self):
        from backend.db import get_db
        from backend.journal.missed import your_trades_vs_system
        from backend.journal.store import add_records
        from backend.my_trades import ensure_table
        from backend.signals.cash_swing import ensure_scan_tables
        ensure_table()
        ensure_scan_tables()
        add_records([rec(symbol="GOLDM", decision="near_miss", signal_ts="2026-12-07T10:00:00")])
        with get_db() as conn:
            conn.execute("INSERT INTO scan_runs (segment, signal_date, started_at, status) "
                         "VALUES ('mcx_1h', '2026-12-07', '2026-12-07T11:02:00', 'ok')")
            conn.execute("INSERT INTO scan_candidates (run_id, segment, signal_date, symbol, setup, valid, "
                         "reject_reason, shortlisted) VALUES (1, 'mcx_1h', '2026-12-07', 'SILVERM', NULL, 0, "
                         "'long pullback: RSI not in band; short breakout: 2h trend against the trade', 0)")
            cols = ("symbol, exchange, contract, instrument_token, direction, lots, entry_price, entry_time, "
                    "initial_stop, interval, atr_period, breakeven_at_r, breakeven_lock_r, trail_start_r, "
                    "trail_atr, status, realised_r")
            for sym, t, r in (("GOLDM", "2026-12-07T10:30:00", 1.5), ("SILVERM", "2026-12-07T11:30:00", 2.0),
                              ("COPPER", "2026-12-07T12:00:00", -1.0)):
                conn.execute(f"INSERT INTO my_trades ({cols}) VALUES (?, 'MCX', 'X', 1, 'short', 1, 100, ?, 104, "
                             f"'60minute', 14, 1, 0, 1, 2, 'closed', ?)", (sym, t, r))
        out = your_trades_vs_system(date(2026, 12, 7), date(2026, 12, 13))
        by = {t["symbol"]: t for t in out["trades"]}
        self.assertEqual(by["GOLDM"]["verdict"], "signalled")
        self.assertEqual(by["GOLDM"]["decision"], "near_miss")
        self.assertEqual(by["SILVERM"]["verdict"], "rejected")
        self.assertEqual(by["SILVERM"]["reasons"], ["short breakout: 2h trend against the trade"])
        self.assertEqual(by["COPPER"]["verdict"], "not_scanned")
        self.assertEqual(out["summary"]["rejected"], {"n": 1, "total_r": 2.0, "with_result": 1})


if __name__ == "__main__":
    unittest.main()


class HeldBackAlertTests(LineUpBeforeDec21, IsolatedStateTestCase, unittest.TestCase):
    """11 Dec 2026: a strong setup soft-rejected only for regime permission / volume / RSI turn."""

    def test_only_soft_reasons_qualify(self):
        from backend.signals.near_miss import soft_only
        self.assertTrue(soft_only({"reject_reason": "volume 1.6x < 2.0x"}))
        self.assertTrue(soft_only({"reject_reason": "breakout short not allowed in SIDEWAYS; volume 1.2x < 1.5x"}))
        self.assertFalse(soft_only({"reject_reason": "short breakout blocked in SIDEWAYS (blocked_setups)"}))
        self.assertFalse(soft_only({"reject_reason": "skipped: stop risk too big"}))
        self.assertFalse(soft_only({"reject_reason": "daily trend strongly against the trade (STRONG_UP)"}))
        self.assertFalse(soft_only({"reject_reason": None}))
        # a blocked setup keeps its earlier soft reason, but its stage shows the block
        self.assertFalse(soft_only({"reject_reason": "volume 1.6x < 2.0x",
                                    "stages": [{"stage": "regime", "decision": "fail", "reason": "blocked"}]}))

    def test_best_strong_one_sent_and_capped(self):
        from backend.journal.store import add_records, list_records
        from backend.signals import near_miss
        from backend.signals.selection import open_positions
        ts = "2026-12-11T10:00:00"
        add_records([
            rec(symbol="CRUDEOILM", decision="soft_rejected", signal_date="2026-12-11", score=88, signal_ts=ts, reject_reason="volume 1.6x < 2.0x"),
            rec(symbol="GOLDM", decision="soft_rejected", signal_date="2026-12-11", score=92, signal_ts=ts,
                reject_reason="short breakout blocked in SIDEWAYS (blocked_setups)"),
            rec(symbol="SILVERM", decision="soft_rejected", signal_date="2026-12-11", score=75, signal_ts=ts, reject_reason="volume 1.6x < 2.0x"),
        ])
        with mock.patch("backend.journal.panel._send", return_value="sent") as send:
            out = near_miss.soft_alerts(["mcx"], ts, date(2026, 12, 11))
        self.assertEqual(out["sent"], ["CRUDEOILM"])        # GOLDM blocked, SILVERM under 80
        self.assertIn("Strong setup held back", send.call_args[0][0])
        crude = [r for r in list_records() if r["symbol"] == "CRUDEOILM"][0]
        self.assertEqual(crude["decision"], "soft_rejected")       # record unchanged
        self.assertEqual(crude["panel"]["alert_kind"], "soft_reject")
        self.assertEqual(open_positions(["mcx"]), set())           # never blocks a symbol
        # daily cap
        for i in range(3):
            t = f"2026-12-11T1{i + 1}:00:00"
            add_records([rec(symbol=f"X{i}", decision="soft_rejected", signal_date="2026-12-11", score=90, signal_ts=t,
                             reject_reason="volume 1.0x < 1.5x")])
            with mock.patch("backend.journal.panel._send", return_value="sent"):
                out = near_miss.soft_alerts(["mcx"], t, date(2026, 12, 11))
        self.assertEqual(out, {"sent": [], "skipped": "daily held-back alert limit reached"})

    def test_live_config(self):
        from backend.signals import near_miss
        for seg in ("stock_futures", "index_futures", "mcx"):
            s = near_miss.settings(seg)
            self.assertEqual((s["soft_alert_min_score"], s["soft_alerts_per_day"]), (80, 3))
