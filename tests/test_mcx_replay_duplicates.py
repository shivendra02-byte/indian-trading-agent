"""MCX replay: one order found by two setups is one trade; a half-size second trade is half its R."""

from __future__ import annotations

import unittest
from datetime import date
from unittest import mock


def cand(setup, score, entry=100.0):
    return {"setup": setup, "direction": "short", "entry": entry, "stop": 105.0, "target": 85.0, "score": score,
            "valid": True, "trackable": True, "stages": []}


class DuplicateOrderTests(unittest.TestCase):
    def test_same_order_from_two_setups_counts_once(self):
        from backend import mcx_replay as m
        from backend.decision.config import get_config
        inst = get_config().instrument("mcx")
        rows = [cand("breakout", 80), cand("breakout_10", 75), cand("pullback", 70, entry=99.0)]
        with mock.patch.object(m, "evaluate", return_value=rows), \
                mock.patch.object(m, "oi_signal", return_value={}), \
                mock.patch.object(m.mcx_engine, "regime_for", return_value={"regime": "SIDEWAYS"}), \
                mock.patch.object(m, "current_regime", return_value={"regime": "SIDEWAYS"}), \
                mock.patch.object(m.mcx_trend, "candidates", return_value=[]), \
                mock.patch.object(m.mcx_engine, "apply_daily_context"), \
                mock.patch.object(m.rsi_extreme, "candidates", return_value=[]), \
                mock.patch.object(m.liquidity_sweep, "candidates", return_value=[]):
            cands, _ = m.candidates_at("new", "SILVERM", [], [], [], [], inst)
        self.assertEqual([c["setup"] for c in cands if c["valid"]], ["breakout", "pullback"])

    def test_half_size_second_trade_is_half_its_r(self):
        from backend.backtest import batch
        base = {"rule_set": "new", "taken": True, "symbol": "CRUDEOILM", "setup": "breakout", "direction": "short",
                "signal_ts": "2026-12-01T10:00", "entry": 1000.0, "stop": 1010.0, "target": 970.0, "pnl_r": -1.0,
                "mfe_r": 0.2, "mae_r": 1.0}
        signals = [base, {**base, "second_trade": True, "second_size_mult": 0.5}]
        with mock.patch("backend.mcx_replay.replay", return_value={"signals": signals}):
            rows, _ = batch._run_mcx(date(2026, 11, 1), date(2026, 12, 15), None, None)
        batch.apply_costs("mcx", rows)
        full, half = rows
        self.assertEqual((full["pnl_r_gross"], half["pnl_r_gross"]), (-1.0, -0.5))
        self.assertAlmostEqual(half["pnl_r"], full["pnl_r"] / 2)
        self.assertEqual((full["size_mult"], half["size_mult"], half["mae_r"]), (None, 0.5, 1.0))


if __name__ == "__main__":
    unittest.main()
