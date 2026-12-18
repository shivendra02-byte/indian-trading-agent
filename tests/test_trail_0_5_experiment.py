"""The 0.5 ATR trailing-stop test (asked 18 Dec 2026, "all my strategies following 0.5 ATR TSL"; test first).

Live rules are unchanged: a rule set for the decision-engine books, a ``trail_atr`` setting for the trend
books (backtest grid + improvement tests) and a 0.5 ATR version in every Auto-Tune strategy that trails.
"""

import unittest

from backend.decision.config import available_rule_sets, exit_rule_for, get_config, use_config

TRAILING = ("stock_futures", "index_futures", "mcx", "cash_swing", "winner_dip", "sector_leaders")


class RuleSetTests(unittest.TestCase):
    def test_only_the_trail_distance_changes(self):
        live = {b: exit_rule_for(b) for b in TRAILING}
        live_mom = get_config().instruments["momentum"]
        with use_config(available_rule_sets()["trail_0_5_atr"]):
            for b in TRAILING:
                rule = exit_rule_for(b)
                self.assertEqual(rule["trail_atr"], 0.5, b)
                self.assertEqual({k: v for k, v in rule.items() if k != "trail_atr"},
                                 {k: v for k, v in live[b].items() if k != "trail_atr"}, b)
            g = get_config().global_
            self.assertEqual(g.my_trades.trail_atr, 2.0)           # your own trades keep their setting
            self.assertEqual(g.trailing_shadow.trail_atr, 2.0)     # the shadow record is not an exit
            mom = get_config().instruments["momentum"]
            self.assertEqual(_get(mom, "trail_atr"), 0.5)
            self.assertEqual(_get(mom, "stop_atr"), _get(live_mom, "stop_atr"))

    def test_live_rules_unchanged(self):
        self.assertEqual(exit_rule_for("stock_futures")["trail_atr"], 1.5)
        self.assertEqual(exit_rule_for("cash_swing")["trail_atr"], 2.0)
        self.assertEqual(_get(get_config().instruments["momentum"], "trail_atr"), 3.0)


def _get(block, key):
    return block[key] if isinstance(block, dict) else getattr(block, key)


class TrendTrailTests(unittest.TestCase):
    def trade(self, mfe):
        return {"direction": "long", "entry_price": 100.0, "stop": 90.0, "_risk_pts": 10.0, "_best": 100.0,
                "mfe_r": mfe}

    def test_wide_stop_until_1r_then_breakeven_and_half_atr(self):
        from backend.research.trend import _next_stop
        p = {"trail_atr": 0.5}
        self.assertEqual(_next_stop(self.trade(0.5), 105.0, 5.0, 2.0, 90.0, p), 95.0)    # 5 ATR trail as before
        self.assertEqual(_next_stop(self.trade(1.2), 112.0, 5.0, 2.0, 90.0, p), 111.0)   # 0.5 ATR behind
        self.assertEqual(_next_stop(self.trade(1.0), 100.5, 5.0, 2.0, 90.0, p), 100.0)   # breakeven floor
        self.assertEqual(_next_stop(self.trade(1.2), 112.0, 5.0, 2.0, 90.0, {}), 102.0)  # unset: the old trail

    def test_grid_and_improvement_tests(self):
        from backend.research import trend
        self.assertIn("trail_atr", trend.GRID_KEYS["trend_ewma"])
        self.assertIn("trail_atr", trend.GRID_KEYS["tsmom"])
        self.assertEqual(trend.IMPROVEMENT_TESTS["Trail 0.5 ATR from +1R"], {"trail_atr": 0.5})


class AutoTuneTests(unittest.TestCase):
    def test_every_trailing_strategy_has_a_half_atr_version(self):
        from backend.autotune.spec import STRATEGIES, exit_rule
        for key in ("mcx_1h", "stock_futures_1h", "momentum", "trend_ewma", "tsmom_metals"):
            versions = {v["key"]: v for v in STRATEGIES[key]["variants"]}
            self.assertIn("trail_050", versions, key)
        fut = {v["key"]: v for v in STRATEGIES["stock_futures_1h"]["variants"]}["trail_050"]["set"]
        rule = exit_rule(fut, exit_rule_for("stock_futures"))
        self.assertEqual((rule["mode"], rule["trail_atr"], rule["early_exit_bars"]), ("breakeven_trail", 0.5, 4))


if __name__ == "__main__":
    unittest.main()
