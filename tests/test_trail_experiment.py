"""The 1.5 ATR trailing-stop experiment (asked 26 Nov 2026): same rules as live, tighter trail.

30 Nov 2026: NSE futures (stock + index) and MCX futures went live at 1.5 ATR; the other books stay at 2.0.
"""

import unittest

from backend.decision.config import available_rule_sets, exit_rule_for, get_config, use_config

BOOKS = ("stock_futures", "index_futures", "mcx", "cash_swing", "cup_handle", "cash_reversal", "vcp",
         "nifty_options")
FUTURES = ("stock_futures", "index_futures", "mcx")   # live at 1.5 ATR since 30 Nov 2026


class TrailExperimentTests(unittest.TestCase):
    def test_only_the_trail_distance_changes(self):
        sets = available_rule_sets()
        self.assertIn("trail_1_5_atr", sets)
        live = {b: exit_rule_for(b) for b in BOOKS}
        with use_config(sets["trail_1_5_atr"]):
            for b in BOOKS:
                rule = exit_rule_for(b)
                self.assertEqual(rule["trail_atr"], 1.5, b)
                self.assertEqual({k: v for k, v in rule.items() if k != "trail_atr"},
                                 {k: v for k, v in live[b].items() if k != "trail_atr"}, b)
            g = get_config().global_
            self.assertEqual(g.my_trades.trail_atr, 2.0)          # your own trades keep their setting
        for b in BOOKS:
            self.assertEqual(exit_rule_for(b)["trail_atr"], 1.5 if b in FUTURES else 2.0, b)

    def test_live_futures_trail_is_1_5_atr(self):
        """30 Nov 2026: NSE + MCX futures — stop to breakeven at 1R, then 1.5 ATR behind the best close."""
        for b in FUTURES:   # 18 Dec 2026: stock futures also close early after 4 bars (tests/test_rs_and_early_exit.py)
            rule = {k: v for k, v in exit_rule_for(b).items() if not k.startswith("early_exit_")}
            self.assertEqual(rule, {"mode": "breakeven_trail", "breakeven_at_r": 1.0,
                                    "breakeven_lock_r": 0.0, "trail_start_r": 1.0, "trail_atr": 1.5}, b)
        self.assertEqual(get_config().global_.my_trades.trail_atr, 2.0)   # your own trades unchanged


if __name__ == "__main__":
    unittest.main()
