"""Pullback 2R experiments (7 Dec 2026): the live room check rejected nearly every pullback."""

import unittest
from pathlib import Path


def body(path):
    return [ln for ln in Path(path).read_text().splitlines() if not ln.startswith("#")]


class PullbackFixed2RTests(unittest.TestCase):
    def test_rule_sets_change_only_their_lines(self):
        live = body("config/decision_engine.yaml")
        for name, extra in (("pullback_fixed_2r", 2), ("pullback_fixed_2r_stock_regime", 4)):
            exp = body(f"config/experiments/{name}.yaml")
            self.assertEqual(len(exp) - len(live), extra)
            i = next(k for k, ln in enumerate(exp) if ln.startswith("    target: fixed_r"))
            self.assertEqual(exp[i + 1], "    target_r: 2.0")
            drop = {i, i + 1} | {k for k, ln in enumerate(exp) if "experiment 7 Dec 2026" in ln}
            self.assertEqual([ln for k, ln in enumerate(exp) if k not in drop], live)

    def test_settings_reach_the_strategies(self):
        from backend.decision.config import available_rule_sets, get_config, use_config
        sets = available_rule_sets()
        with use_config(sets["pullback_fixed_2r"]):
            pb = get_config().strategies["pullback"].model_extra
            self.assertEqual((pb["target"], pb["target_r"]), ("fixed_r", 2.0))
            self.assertIsNone(pb.get("regime_source"))
        with use_config(sets["pullback_fixed_2r_stock_regime"]):
            s = get_config().strategies
            self.assertEqual(s["pullback"].model_extra["regime_source"], "stock")
            self.assertEqual(s["breakout"].model_extra["regime_source"], "stock")
        self.assertNotIn("target", get_config().strategies["pullback"].model_extra)   # live unchanged


if __name__ == "__main__":
    unittest.main()
