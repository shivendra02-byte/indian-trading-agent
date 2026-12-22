"""22 Dec 2026: cash swing, low-vol momentum, first-half-hour momentum, the stock-futures RSI fade,
the old NIFTY option books and the shadow spread books 2h / v3 retired; exposure by market for
the research journal."""

import unittest

from tests._support import IsolatedStateTestCase


class LiveConfigTests(unittest.TestCase):
    def test_books_switched_off(self):
        from backend.decision.config import get_config
        from backend.options.spread_v2 import settings as v2
        from backend.signals import nifty_options
        c = get_config()
        for name in ("cash_swing", "lowvol_mom", "fhm"):
            self.assertFalse(c.instrument(name).enabled, name)
        self.assertFalse(c.instrument("stock_futures").model_extra["rsi_extreme"]["enabled"])
        mcx = c.instrument("mcx").model_extra["rsi_extreme"]
        self.assertTrue(mcx["enabled"])
        self.assertEqual(len(mcx["variants"]), 2)          # the merge kept the MCX settings
        self.assertEqual(nifty_options.settings()["setups"], [])
        self.assertEqual(v2()["variants"], ["2h_daily", "mr_a", "mr_b"])   # MR books added the same day

    def test_retired_books(self):
        from backend.retire import retired_books
        segments, setups = retired_books()
        self.assertTrue({"cash_swing", "lowvol_mom", "fhm"} <= segments)
        self.assertTrue({("index_futures", "fhm"), ("mcx", "fhm"), ("stock_futures", "rsi14_fade"),
                         ("stock_futures", "rsi2_fade"), ("nifty_options", "opt_vwap_ema"),
                         ("nifty_options", "opt_supertrend")} <= setups)
        self.assertNotIn(("mcx", "rsi14_fade"), setups)
        self.assertNotIn(("nifty_options", "opt_pb_a"), setups)

    def test_backtest_segments(self):
        from backend.backtest import batch, engine
        for seg in ("cash_swing", "lowvol_mom", "fhm_proxy", "rsi_fade_proxy"):
            self.assertIn(seg, engine.RETIRED_SEGMENTS)
            self.assertNotIn(seg, engine.SEGMENTS)
            self.assertNotIn(seg, dict(batch.JOBS))
        self.assertIn("rsi_fade_mcx", dict(batch.JOBS))     # MCX keeps the RSI fade


class CloseTests(IsolatedStateTestCase, unittest.TestCase):
    def _rec(self, segment, setup, symbol="X", direction="long"):
        return {"segment": segment, "symbol": symbol, "instrument_token": 1, "exchange": "NSE",
                "signal_date": "2026-12-21", "signal_ts": f"2026-12-21T10:00:00{setup}", "setup": setup,
                "direction": direction, "regime": None, "score": 60, "factors": {}, "soft_checks": None,
                "decision": "shortlisted", "reject_reason": None, "entry": 100.0, "stop": 95.0, "target": 110.0,
                "rr": 2.0, "atr": 1.0, "entry_date": "2026-12-21", "fill_until": "2026-12-21T11:00:00",
                "time_stop_date": "2026-12-28", "extra": {}, "stages": [], "rule_version": "t"}

    def test_journal_records_of_retired_books_close(self):
        from backend.journal.store import add_records, list_records
        from backend.retire import close_retired_journal
        add_records([self._rec("index_futures", "fhm"), self._rec("stock_futures", "rsi2_fade"),
                     self._rec("mcx", "rsi2_fade"), self._rec("nifty_options", "opt_supertrend"),
                     self._rec("nifty_options", "opt_pb_a"), self._rec("cash_swing", "pullback")])
        close_retired_journal()
        status = {(r["segment"], r["setup"]): r["track_status"] for r in list_records("1 = 1")}
        for key in (("index_futures", "fhm"), ("stock_futures", "rsi2_fade"), ("nifty_options", "opt_supertrend"),
                    ("cash_swing", "pullback")):
            self.assertEqual(status[key], "no_fill", key)      # still waiting for an entry → cancelled
        self.assertEqual(status[("mcx", "rsi2_fade")], "pending")
        self.assertEqual(status[("nifty_options", "opt_pb_a")], "pending")

    def test_shadow_spreads_of_retired_books_close(self):
        from backend.db import get_db
        from backend.options import spread_v2
        spread_v2.ensure_table()
        with get_db() as conn:
            for book, variant in (("v2_2h", "2h"), ("v3", "v3"), ("v2_2h_daily", "2h_daily")):
                conn.execute("INSERT INTO option_spreads_shadow (book, variant, symbol, signal_date, signal_ts, expiry, "
                             "strategy, legs, credit, width, lot_size, lots, last_value) VALUES "
                             "(?, ?, 'NIFTY', '2026-12-21', '2026-12-21T10:00:00', '2026-12-29', 'bull_put', '[]', "
                             "30, 200, 65, 1, 20)", (book, variant))
        closed = spread_v2.close_retired_books()
        self.assertEqual(sorted(c["book"] for c in closed), ["v2_2h", "v3"])
        rows = {r["book"]: r for r in spread_v2.spreads()}
        self.assertEqual(rows["v2_2h"]["exit_reason"], "retired")
        self.assertGreater(rows["v2_2h"]["pnl_points"], 0)      # credit 30, closed at 20
        self.assertEqual(rows["v2_2h_daily"]["status"], "open")


class ExposureTests(unittest.TestCase):
    def test_overlaps_and_conflicts(self):
        from backend.research.exposure import by_market
        trades = [
            {"strategy": "tsmom", "symbol": "GOLDM", "direction": "short", "status": "open", "pnl_r": 0.16, "pnl_rupees": 100},
            {"strategy": "tsmom_metals", "symbol": "GOLDM", "direction": "short", "status": "open", "pnl_r": 0.16,
             "pnl_rupees": 100},
            {"strategy": "tsmom", "symbol": "CRUDEOILM", "direction": "long", "status": "open", "pnl_r": 0.01},
            {"strategy": "donchian_squeeze", "symbol": "CRUDEOILM", "direction": "short", "status": "open", "pnl_r": -0.8},
            {"strategy": "cash_momentum", "symbol": "PNB", "direction": "long", "status": "open", "pnl_r": -0.2},
            {"strategy": "tsmom", "symbol": "NIFTY", "direction": "long", "status": "closed", "pnl_r": 1.0},
            {"strategy": "retired_book", "symbol": "SILVERM", "direction": "short", "status": "open"},
        ]
        out = by_market(trades, enabled={"tsmom", "tsmom_metals", "donchian_squeeze", "cash_momentum"})
        m = {x["market"]: x for x in out["markets"]}
        self.assertEqual(out["markets"][0]["market"], "CRUDEOILM")      # conflicts first
        self.assertTrue(m["CRUDEOILM"]["conflict"])
        self.assertEqual(m["CRUDEOILM"]["side"], "both ways")
        self.assertEqual((m["GOLDM"]["books"], m["GOLDM"]["net"], m["GOLDM"]["open_r"]), (2, -2, 0.32))
        self.assertIn("tsmom_metals", m["GOLDM"]["live_books"])
        self.assertNotIn("NIFTY", m)                                      # closed trades left out
        self.assertNotIn("SILVERM", m)                                    # strategy switched off
        self.assertEqual((out["overlaps"], out["conflicts"], out["singles"]), (2, 1, 1))


if __name__ == "__main__":
    unittest.main()
