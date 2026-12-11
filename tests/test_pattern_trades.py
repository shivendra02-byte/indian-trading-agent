"""Chart patterns as trades (7 Dec 2026): each new pattern signal becomes a shadow journal record
in cash, stock futures and MCX, with the pattern as the setup. No network."""

import unittest
from datetime import date
from unittest import mock

from backend.signals import pattern_trades as pt
from tests._support import AlertsOn, IsolatedStateTestCase

SIG = {"pattern": "trendline_bounce", "direction": "long", "signal_date": "2026-12-04", "close": 100.0,
       "stop": 96.0, "risk": 4.0, "atr": 3.0, "target_r": 2.0, "detail": {"touches": 3, "near_sma": False},
       "s": 299, "id": 7}
STOCK = {**SIG, "symbol": "ABC", "segment": "stock", "token": 501}
FUT = {"instrument_token": 601, "tradingsymbol": "ABC26DECFUT", "expiry": "2026-12-29", "lot_size": 500}
MCX_FUT = {"instrument_token": 701, "tradingsymbol": "SILVERM27FEBFUT", "expiry": "2027-02-26", "lot_size": 5}
TODAY = date(2026, 12, 7)   # Monday; the signal was on Friday 4 Dec


class RecordTests(unittest.TestCase):
    def setUp(self):
        self.cfg = pt.settings()

    def test_cash_record_long_at_the_spot_levels_next_session(self):
        with mock.patch("backend.signals.events.results_note", return_value=None):
            rec = pt.cash_record(STOCK, STOCK, self.cfg, TODAY, "SIDEWAYS")
        self.assertEqual(rec["segment"], "cash_swing")
        self.assertEqual(rec["setup"], "trendline_bounce")
        self.assertEqual((rec["entry"], rec["stop"], rec["target"]), (100.0, 96.0, 108.0))
        self.assertEqual(rec["entry_date"], "2026-12-07")
        self.assertEqual(rec["fill_until"], "2026-12-07T15:30:00")
        self.assertEqual(rec["decision"], "shortlisted")
        self.assertTrue(rec["extra"]["chart_pattern"])

    def test_cash_is_long_only(self):
        self.assertIsNone(pt.cash_record({**STOCK, "direction": "short", "stop": 104.0}, STOCK, self.cfg, TODAY, None))

    def test_entry_session_already_past_is_skipped(self):
        self.assertIsNone(pt.cash_record(STOCK, STOCK, self.cfg, date(2026, 12, 8), None))

    def test_futures_record_carries_the_stop_in_percent_and_exits_before_expiry(self):
        bar = {"ts": "2026-12-04T15:15:00", "close": 101.0}
        with mock.patch("backend.marketdata.instruments.active_future", return_value=FUT), \
                mock.patch("backend.marketdata.candles.get_candles", return_value=[bar]), \
                mock.patch("backend.signals.events.results_note", return_value=None):
            rec = pt.futures_record(STOCK, STOCK, self.cfg, TODAY, "SIDEWAYS", {"status": "ok", "symbols": []})
        self.assertEqual(rec["segment"], "stock_futures")
        self.assertEqual(rec["instrument_token"], 601)
        self.assertEqual(rec["entry"], 101.0)
        self.assertAlmostEqual(rec["stop"], 96.96, places=2)       # 4% below
        self.assertAlmostEqual(rec["target"], 109.08, places=2)    # 2R
        self.assertLess(rec["time_stop_date"], "2026-12-29")
        self.assertEqual(rec["decision"], "shortlisted")

    def test_futures_in_ban_is_tracked_as_a_soft_reject(self):
        bar = {"ts": "2026-12-04T15:15:00", "close": 101.0}
        with mock.patch("backend.marketdata.instruments.active_future", return_value=FUT), \
                mock.patch("backend.marketdata.candles.get_candles", return_value=[bar]), \
                mock.patch("backend.signals.events.results_note", return_value=None):
            rec = pt.futures_record(STOCK, STOCK, self.cfg, TODAY, None, {"status": "ok", "symbols": ["ABC"]})
        self.assertEqual(rec["decision"], "soft_rejected")
        self.assertEqual(rec["reject_reason"], "in F&O ban")

    def test_mcx_record_on_the_signal_contract(self):
        sig = {**SIG, "symbol": "SILVERM", "segment": "mcx", "token": 701, "close": 160000.0, "stop": 158000.0,
               "risk": 2000.0, "atr": 1500.0}
        with mock.patch("backend.marketdata.instruments.active_future", return_value=MCX_FUT):
            rec = pt.mcx_record(sig, sig, self.cfg, TODAY, "SIDEWAYS")
        self.assertEqual(rec["segment"], "mcx")
        self.assertEqual(rec["exchange"], "MCX")
        self.assertEqual(rec["target"], 164000.0)
        self.assertEqual(rec["extra"]["lots"], 1)
        self.assertEqual(rec["decision"], "shortlisted")              # ₹10,000 a lot, inside the MCX one-lot rule

    def test_mcx_contract_rolled_since_the_signal_is_skipped(self):
        sig = {**SIG, "symbol": "SILVERM", "segment": "mcx", "token": 999}
        with mock.patch("backend.marketdata.instruments.active_future", return_value=MCX_FUT):
            self.assertIsNone(pt.mcx_record(sig, sig, self.cfg, TODAY, None))


class JournalTests(AlertsOn, IsolatedStateTestCase, unittest.TestCase):
    def test_signals_become_shadow_records_once_per_symbol_and_book(self):
        from backend.decision.config import get_config
        from backend.journal.store import list_records
        bar = {"ts": "2026-12-04T15:15:00", "close": 101.0}
        second = {**STOCK, "pattern": "triangle_breakout", "id": 8}
        with mock.patch("backend.marketdata.instruments.active_future", return_value=FUT), \
                mock.patch("backend.marketdata.candles.get_candles", return_value=[bar]), \
                mock.patch("backend.marketdata.instruments.ban_status", return_value={"status": "ok", "symbols": []}), \
                mock.patch("backend.signals.market_context.nifty_regime_on", return_value="SIDEWAYS"), \
                mock.patch("backend.signals.events.results_note", return_value=None):
            out = pt.journal_signals([STOCK, second], "nse", TODAY)
        self.assertEqual(out["by_book"], {"cash_swing": 1, "stock_futures": 1})
        self.assertEqual(out["skipped"], {"cash_swing: pattern trade already open": 1,
                                          "stock_futures: pattern trade already open": 1})
        rows = list_records("setup = ?", ("trendline_bounce",))
        self.assertEqual({r["segment"] for r in rows}, {"cash_swing", "stock_futures"})
        g = get_config().global_
        self.assertTrue(all(g.is_shadow(r["segment"], r["setup"]) for r in rows))   # never reviewed or alerted

    def test_index_signals_are_not_traded(self):
        out = pt.journal_signals([{**SIG, "symbol": "NIFTY", "segment": "index", "token": 256265}], "nse", TODAY)
        self.assertEqual(out["journaled"], 0)

    def test_the_scan_journals_new_patterns(self):
        from backend.signals import chart_patterns
        found = [{**SIG}]
        with mock.patch.object(chart_patterns, "_instruments", return_value=[{"symbol": "ABC", "segment": "stock",
                                                                             "token": 501}]), \
                mock.patch("backend.marketdata.candles.get_candles",
                           return_value=[{"ts": f"2026-12-04T00:00:00", "close": 100.0}] * 100), \
                mock.patch.object(chart_patterns, "_liquid", return_value=True), \
                mock.patch.object(chart_patterns, "find_patterns", return_value=[{**SIG, "s": 99}]), \
                mock.patch("backend.signals.pattern_trades.journal_signals",
                           return_value={"journaled": 2}) as journal:
            out = chart_patterns.run_scan("nse", now=__import__("datetime").datetime(2026, 12, 4, 18, 0),
                                          notify=lambda new, group: "sent")
        self.assertEqual(out["trades"], {"journaled": 2})
        journal.assert_called_once()
        self.assertEqual(found[0]["pattern"], "trendline_bounce")


if __name__ == "__main__":
    unittest.main()
