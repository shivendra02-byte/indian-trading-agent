"""Futures stop experiments (10 Dec 2026): a daily-ATR stop floor and the pullback-low stop."""

import unittest

from backend.decision.config import available_rule_sets, get_config, use_config
from backend.signals import setups


def _ctx(atr=1.0):
    st = get_config().strategies["pullback"]
    return {"strategy": st, "atr": [atr], "swings": ([], [(5, 99.5)])}


def _bars(n=30, close=100.0):
    return [{"ts": f"2026-12-01 {i:02d}", "open": close, "high": close + 0.5, "low": close - 0.5,
             "close": close, "volume": 1} for i in range(n)]


class GeometryFloorTests(unittest.TestCase):
    def test_floor_widens_a_close_stop(self):
        bars = _bars()
        tight = setups.geometry(bars, _ctx(), 1)
        wide = setups.geometry(bars, _ctx(), 1, min_stop_points=4.0)
        self.assertLess(100 - tight["stop"], 4.0)
        self.assertAlmostEqual(100 - wide["stop"], 4.0)
        self.assertIn("daily-ATR floor", wide["stop_type"])

    def test_floor_skips_the_hourly_max_stop_check(self):
        # 4 points = 4 hourly ATR > max_stop_atr 3, but the floor is by design
        self.assertGreater(4.0, get_config().global_.geometry.max_stop_atr)
        res = setups.geometry(_bars(), _ctx(), 1, min_stop_points=4.0)
        self.assertNotIn("stop too wide", res.get("reason", ""))

    def test_no_floor_leaves_the_stop_alone(self):
        a = setups.geometry(_bars(), _ctx(), 1)
        b = setups.geometry(_bars(), _ctx(), 1, min_stop_points=None)
        self.assertEqual(a["stop"], b["stop"])


class PullbackLowAnchorTests(unittest.TestCase):
    def test_stop_anchor_is_the_pullback_low(self):
        from tests.test_pullback_breakout_overlap import _strategy_with, pullback_bars
        bars = pullback_bars(new_high=False)
        ctx = setups._context(bars, "pullback")
        ok, why, _, _ = setups._pullback(bars, ctx, 1)
        self.assertTrue(ok, why)
        self.assertNotIn("stop_anchor", ctx)              # live: the last confirmed swing
        on = dict(ctx, strategy=_strategy_with(ctx["strategy"], stop="pullback_low"))
        setups._pullback(bars, on, 1)
        n = int(on["strategy"].model_extra.get("touch_bars", 3))
        self.assertEqual(on["stop_anchor"], min(b["low"] for b in bars[-n:]))


class RuleSetTests(unittest.TestCase):
    def test_live_is_off(self):
        cfg = get_config()
        for book in ("stock_futures", "index_futures"):
            self.assertIsNone(cfg.instruments[book].model_extra.get("min_stop_daily_atr"))
        self.assertEqual(cfg.strategies["pullback"].model_extra.get("stop"), "swing")

    def test_rule_sets(self):
        sets = available_rule_sets()
        for name, k in (("futures_stop_floor_050", 0.5), ("futures_stop_floor_075", 0.75)):
            with use_config(sets[name]):
                for book in ("stock_futures", "index_futures"):
                    self.assertEqual(get_config().instruments[book].model_extra["min_stop_daily_atr"], k)
        with use_config(sets["pullback_low_stop"]):
            s = get_config().strategies
            self.assertEqual(s["pullback"].model_extra["stop"], "pullback_low")
            self.assertEqual(s["pullback_wide"].model_extra["stop"], "pullback_low")


if __name__ == "__main__":
    unittest.main()
