"""Scan funnels in check order for the rule-engine scans and dip in a winner (10 Dec 2026)."""

import unittest

from backend.signals import funnel


def st(name, decision, reason=None):
    return {"stage": name, "decision": decision, "reason": reason}


class LevelTests(unittest.TestCase):
    def test_levels(self):
        self.assertEqual(funnel.level({"setup": "x", "stages": []}), 0)
        self.assertEqual(funnel.level({"stages": [st("regime", "fail", "not permitted")]}), 1)
        self.assertEqual(funnel.level({"stages": [st("regime", "pass"),
                                                  st("setup", "fail", "higher-timeframe trend does not agree")]}), 2)
        self.assertEqual(funnel.level({"stages": [st("regime", "soft_fail"), st("setup", "fail", "no rejection candle")]}), 3)
        self.assertEqual(funnel.level({"stages": [st("regime", "pass"), st("setup", "pass"),
                                                  st("construction", "fail", "no room for 2R")]}), 4)
        self.assertEqual(funnel.level({"stages": [st("regime", "pass"), st("setup", "pass"),
                                                  st("construction", "pass")]}), 5)
        self.assertEqual(funnel.level({"valid": True, "stages": []}), 6)

    def test_best_ignores_shadow_and_near_miss(self):
        cands = [{"setup": "reversal", "valid": True, "stages": []},
                 {"setup": "pullback", "near_miss": True, "valid": False,
                  "stages": [st("regime", "pass"), st("setup", "pass"), st("construction", "pass")]},
                 {"setup": "pullback", "stages": [st("regime", "fail")]}]
        self.assertEqual(funnel.best(cands, lambda s: s == "reversal"), 1)

    def test_count(self):
        out = funnel.count({"A": 0, "B": 3, "C": 8, "D": 6})
        self.assertEqual(out[0], {"step": "checked", "dropped": 0, "left": 4})
        self.assertEqual([f["left"] for f in out[1:]], [3, 3, 3, 2, 2, 2, 1, 1])
        self.assertEqual(out[1]["dropped"], 1)


class WinnerDipFunnelTests(unittest.TestCase):
    def test_reasons_map_to_steps(self):
        from backend.signals.daily_cash_scan import ordered_funnel
        from backend.signals.winner_dip import FUNNEL_STEPS
        rows = [{"valid": False, "reject_reason": "no close above the previous bar's high"},
                {"valid": False, "reject_reason": "12-1 momentum 5% (min 20%)"},
                {"valid": False, "reject_reason": "no dip to the 20-day average in the last 5 bars"},
                {"valid": False, "reject_reason": "strength vs NIFTY -3.0% over 126 days (min +10%)"},
                {"valid": True}]
        out = {f["step"]: f for f in ordered_funnel(rows, FUNNEL_STEPS)}
        self.assertEqual(out["closed above the previous day's high"]["dropped"], 1)
        self.assertEqual(out["12-1 momentum at or above the minimum"]["dropped"], 1)
        self.assertEqual(out["dip to the 20-day average"]["dropped"], 1)
        self.assertEqual(out["stronger than NIFTY"]["dropped"], 1)
        self.assertEqual(out["NIFTY filter"]["dropped"], 0)
        self.assertNotIn("other checks", out)
        self.assertEqual(out["stop within limits"]["left"], 1)


if __name__ == "__main__":
    unittest.main()
