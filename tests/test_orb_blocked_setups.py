"""ORB honours the stock-futures book's blocked_setups (14 Dec 2026, rule set orb_no_short_strong_up)."""

import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

import yaml

from tests._support import IsolatedStateTestCase
from tests.test_orb import day_bars, daily_atr3

ALL_REGIMES = ["STRONG_UP", "STRONG_DOWN", "MODERATE_UP", "MODERATE_DOWN", "SIDEWAYS", "HIGH_VOL", "UNSTABLE"]


class OrbBlockTests(unittest.TestCase):
    def test_blocks_match_orb_candidates(self):
        from backend.signals.setups import apply_blocked_setups
        cands = [{"setup": "orb", "direction": "short", "valid": True, "trackable": True},
                 {"setup": "orb", "direction": "long", "valid": True, "trackable": True}]
        blocks = [{"setup": "orb", "directions": ["short"], "regimes": ["STRONG_UP"]}]
        self.assertEqual(apply_blocked_setups(cands, blocks, "STRONG_UP"), 1)
        self.assertEqual([c["valid"] for c in cands], [False, True])
        self.assertTrue(cands[0]["trackable"])
        self.assertIn("blocked in STRONG_UP", cands[0]["reject_reason"])

    def test_rule_set_is_live_plus_the_orb_block(self):
        from backend.decision.config import available_rule_sets, experiment_index
        exp = yaml.safe_load(Path(available_rule_sets()["orb_no_short_strong_up"]).read_text())
        live = yaml.safe_load(Path("config/decision_engine.yaml").read_text())
        blocks = exp["instruments"]["stock_futures"]["blocked_setups"]
        self.assertIn({"setup": "orb", "directions": ["short"], "regimes": ["STRONG_UP"]}, blocks)
        exp["instruments"]["stock_futures"]["blocked_setups"] = live["instruments"]["stock_futures"]["blocked_setups"]
        # ORB retired live on 14 Dec 2026: the archived rule set keeps it on so it can still be replayed
        self.assertTrue(exp["instruments"]["stock_futures"]["orb_enabled"])
        exp["instruments"]["stock_futures"]["orb_enabled"] = live["instruments"]["stock_futures"]["orb_enabled"]
        self.assertEqual(exp, live)
        self.assertIn("orb_no_short_strong_up", experiment_index()["archived"])


class OrbBacktestBlockTests(IsolatedStateTestCase, unittest.TestCase):
    def test_backtest_records_nifty_regime_and_blocks(self):
        from backend.backtest import engine
        from backend.decision.config import available_rule_sets
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        from tradingagents.utils.market_calendar import is_trading_day
        ensure_marketdata_tables()
        with self.db.get_db() as conn:
            conn.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-11-20"),
                (501, "NSE", "NSE", "LIQ", "LIQ", "EQ", None, 0, 1, 0.05, "2026-11-20"),
                (601, "NFO", "NFO-FUT", "LIQ99DECFUT", "LIQ", "FUT", "2099-12-31", 0, 500, 0.05, "2026-11-20")])
        save_candles(501, "day", [{**b, "date": b["ts"]} for b in daily_atr3(n=400)])
        save_candles(256265, "day", [{**b, "date": b["ts"]} for b in daily_atr3(n=400, price=20000)])
        rows, d = [], date(2026, 10, 1)
        while d <= date(2026, 10, 30):
            if is_trading_day(d):
                rows += day_bars(d, [100.6, 101.4, 101.8, 102.6] + [104.5] * 30)
            d += timedelta(days=1)
        save_candles(501, "10minute", [{**b, "date": b["ts"]} for b in rows])
        base = yaml.safe_load(Path(available_rule_sets()["before_dec8"]).read_text())
        base["instruments"]["stock_futures"]["blocked_setups"] = [
            {"setup": "orb", "directions": ["long"], "regimes": ALL_REGIMES}]
        tmp = Path(tempfile.mkdtemp()) / "block_all_orb_longs.yaml"
        tmp.write_text(yaml.safe_dump(base))
        engine.ensure_tables()
        with self.db.get_db() as conn:
            run_id = conn.execute("INSERT INTO rule_backtests (segment, rule_set, start_date, end_date, status) "
                                  "VALUES ('orb_proxy', 'x', '2026-10-01', '2026-10-30', 'running')").lastrowid
        engine.run_backtest(run_id, "orb_proxy", str(tmp), date(2026, 10, 1), date(2026, 10, 30))
        trades = engine.get_run(run_id, with_trades=True)["trades"]
        self.assertTrue(trades)
        self.assertTrue(all(t["regime"] for t in trades))                 # NIFTY regime recorded
        self.assertTrue(all(t["decision"] == "soft_rejected" for t in trades))
        self.assertFalse(any(t.get("shortlisted") for t in trades))


if __name__ == "__main__":
    unittest.main()
