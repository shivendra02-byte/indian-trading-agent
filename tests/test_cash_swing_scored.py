"""Cash swing in scored mode (30 Nov 2026): only that book is scored; futures stay strict."""

import unittest
from pathlib import Path

from tests import test_signals, test_two_stage_and_cup


class CashSwingScoredTests(unittest.TestCase):
    def _breakout(self, regime, **kw):
        from backend.signals.setups import evaluate
        bars = test_signals.SetupTests.breakout_bars(test_signals.SetupTests())
        return next(c for c in evaluate(bars, test_two_stage_and_cup.downtrend_weekly(), regime,
                                        directions=("long",), **kw) if c["setup"] == "breakout")

    def test_scored_books(self):
        """Cash swing scored since 30 Nov 2026, NSE stock/index futures since 2 Dec; MCX stays strict."""
        from backend.decision.config import get_config
        from backend.signals import cash_swing
        cfg = get_config()
        self.assertEqual(cfg.global_.selection.mode, "strict")                 # MCX (no override)
        self.assertEqual(cash_swing.settings()["selection_mode"], "scored")
        for seg in ("stock_futures", "index_futures"):
            self.assertEqual((cfg.instrument(seg).model_extra or {}).get("selection_mode"), "scored", seg)
        self.assertIsNone((cfg.instrument("mcx").model_extra or {}).get("selection_mode"))

    def test_scored_keeps_a_weekly_downtrend_breakout_with_a_penalty(self):
        strict = self._breakout("STRONG_UP")
        self.assertFalse(strict["trackable"])
        self.assertIn("higher-timeframe", strict["reject_reason"])
        scored = self._breakout("STRONG_UP", selection_mode="scored")
        self.assertTrue(scored["trackable"], scored.get("reject_reason"))
        self.assertTrue(scored["valid"], scored.get("reject_reason"))
        self.assertEqual(scored["penalties"]["htf_against"], 20)

    def test_unstable_and_range_reversal_stay_hard(self):
        blocked = self._breakout("UNSTABLE", selection_mode="scored")
        self.assertFalse(blocked["valid"])
        from backend.signals.setups import evaluate
        bars = test_signals.SetupTests.breakout_bars(test_signals.SetupTests())
        rr = [c for c in evaluate(bars, test_two_stage_and_cup.downtrend_weekly(), "STRONG_UP",
                                  directions=("long",), selection_mode="scored") if c["setup"] == "range_reversal"]
        self.assertTrue(rr and all(not c.get("trackable") for c in rr))
        self.assertIn("requires a SIDEWAYS regime", rr[0]["reject_reason"])

    def test_strict_baseline_rule_set(self):
        from backend.decision.config import available_rule_sets, use_config
        from backend.signals import cash_swing
        sets = available_rule_sets()
        self.assertIn("cash_swing_strict", sets)
        with use_config(sets["cash_swing_strict"]):
            self.assertIsNone(cash_swing.settings()["selection_mode"])
        live = Path("config/decision_engine.yaml").read_text().splitlines()
        base = Path(sets["cash_swing_strict"]).read_text().splitlines()
        self.assertEqual([l for l in live if "selection_mode: scored         # 30 Nov" not in l],
                         [l for l in base if not l.startswith("# ") or l in live])


if __name__ == "__main__":
    unittest.main()
