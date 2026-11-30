"""Weekly-trend penalty experiment (asked 30 Nov 2026): only the higher-timeframe check changes."""

import unittest

from tests import test_signals, test_two_stage_and_cup


class WeeklyTrendPenaltyTests(unittest.TestCase):
    def _breakout(self, regime):
        from backend.signals.setups import evaluate
        bars = test_signals.SetupTests.breakout_bars(test_signals.SetupTests())
        return next(c for c in evaluate(bars, test_two_stage_and_cup.downtrend_weekly(), regime, directions=("long",))
                    if c["setup"] == "breakout")

    def test_htf_disagreement_becomes_a_penalty_only(self):
        from backend.decision.config import available_rule_sets, get_config, use_config
        live = self._breakout("STRONG_UP")
        self.assertFalse(live["trackable"])
        self.assertEqual(live["reject_reason"], "higher-timeframe trend does not agree")
        sets = available_rule_sets()
        self.assertIn("weekly_trend_penalty", sets)
        with use_config(sets["weekly_trend_penalty"]):
            self.assertEqual(get_config().global_.selection.mode, "strict")
            self.assertEqual(get_config().global_.selection.htf_mode, "penalty")
            exp = self._breakout("STRONG_UP")
            self.assertTrue(exp["trackable"], exp.get("reject_reason"))
            self.assertEqual(exp["penalties"], {"htf_against": 20})
            self.assertAlmostEqual(exp["score"], max(0, exp["score_before_penalties"] - 20), places=1)
            # Other checks stay strict: a regime that doesn't permit the long still makes it invalid.
            blocked = self._breakout("UNSTABLE")
            self.assertFalse(blocked["valid"])
            self.assertIn("not allowed in UNSTABLE", blocked["reject_reason"])
        self.assertEqual(get_config().global_.selection.htf_mode, "hard")    # live unchanged

    def test_rule_set_matches_live_apart_from_the_knob(self):
        from pathlib import Path
        from backend.decision.config import available_rule_sets
        live = Path("config/decision_engine.yaml").read_text().splitlines()
        exp = Path(available_rule_sets()["weekly_trend_penalty"]).read_text().splitlines()
        body = [line for line in exp if not line.startswith("# ") or line in live]
        self.assertEqual([line for line in body if "htf_mode" not in line], live)


if __name__ == "__main__":
    unittest.main()
