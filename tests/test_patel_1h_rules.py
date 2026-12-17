"""1H futures rules borrowed from "The Golden Nuggets" (17 Dec 2026): off live, on in two rule sets."""

import math
import unittest

from backend.decision.config import available_rule_sets, experiment_index, get_config, use_config
from backend.signals import setups
from tests.test_pullback_breakout_overlap import _strategy_with

TIMES = ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]


def hourly(rows):
    """Rows of (open, high, low, close, volume) as NSE 1H bars, seven a day."""
    return [{"ts": f"2026-{1 + i // 7 // 28:02d}-{1 + i // 7 % 28:02d}T{TIMES[i % 7]}:00", "open": o, "high": h, "low": lo,
             "close": c, "volume": v} for i, (o, h, lo, c, v) in enumerate(rows)]


def breakout(last, box=1.0, n=84):
    """A flat range of +-``box`` around 100 (bars of range 1), then ``last``."""
    rows = []
    for i in range(n):
        mid = 100 + (box - 0.5) * math.sin(2 * math.pi * i / 20)
        rows.append((mid, mid + 0.5, mid - 0.5, mid, 1000))
    return hourly(rows + [last])


UP = (100.4, 102.2, 100.3, 102.0, 2600)


def mirror(bars):
    return [{**b, "open": 200 - b["open"], "high": 200 - b["low"], "low": 200 - b["high"], "close": 200 - b["close"]}
            for b in bars]


def check(bars, s=1, **extra):
    ctx = setups._context(bars, "breakout")
    ctx["strategy"] = _strategy_with(ctx["strategy"], **extra)
    ok, why, _, _ = setups._breakout(bars, ctx, s, 1.5)
    return ok, why, ctx


class BreakoutRuleTests(unittest.TestCase):
    def test_stop_behind_the_breakout_candle_both_sides(self):
        for s, bars in ((1, breakout(UP)), (-1, mirror(breakout(UP)))):
            ok, why, ctx = check(bars, s, stop="breakout_bar")
            self.assertTrue(ok, why)
            self.assertEqual(ctx["stop_anchor"], bars[-1]["low"] if s > 0 else bars[-1]["high"])
            geo = setups.geometry(bars, ctx, s)
            self.assertGreater(s * (bars[-1]["close"] - geo["stop"]), 0)
            self.assertGreaterEqual(s * (ctx["stop_anchor"] - geo["stop"]), 0)        # beyond the candle
        self.assertNotIn("stop_anchor", check(breakout(UP))[2])                       # live: the last swing

    def test_narrow_box_only(self):
        self.assertTrue(check(breakout(UP), max_box_atr=4.0)[0])
        wide = breakout((102, 105, 101.8, 104.5, 2600), box=3.0)
        self.assertTrue(check(wide)[0])
        ok, why, _ = check(wide, max_box_atr=4.0)
        self.assertFalse(ok)
        self.assertIn("not a narrow range", why)

    def test_heavy_volume_without_progress_is_a_fake_breakout(self):
        weak = list(breakout(UP))
        weak[-2] = {**weak[-2], "close": 100.9}                # already at the edge of the box
        weak[-1] = {**weak[-1], "close": 101.1}                # 2.6x volume, 0.2 of progress
        self.assertTrue(check(weak)[0])
        ok, why, _ = check(weak, stall_volume=2.5, stall_min_move_atr=0.5)
        self.assertFalse(ok)
        self.assertIn("fake breakout", why)
        self.assertTrue(check(breakout(UP), stall_volume=2.5, stall_min_move_atr=0.5)[0])
        quiet = weak[:-1] + [{**weak[-1], "volume": 1500}]
        self.assertTrue(check(quiet, stall_volume=2.5, stall_min_move_atr=0.5)[0])


class VwapTests(unittest.TestCase):
    def test_only_the_days_bars_count(self):
        bars = hourly([(50, 50, 50, 50, 9999)] * 7 + [(100, 102, 98, 100, 1000), (100, 112, 108, 110, 3000)])
        self.assertAlmostEqual(setups.session_vwap(bars), (1000 * 100 + 3000 * 110) / 4000)

    def test_not_tested_without_volume_or_on_daily_bars(self):
        st = _strategy_with(get_config().strategy("breakout"), vwap_side=True)
        none = hourly([(100, 101, 99, 100, 0)] * 9)
        daily = [{**b, "ts": f"2026-01-{i + 1:02d}T00:00:00", "volume": 5} for i, b in enumerate(none)]
        for bars in (none, daily):
            self.assertIsNone(setups.session_vwap(bars))
            self.assertIsNone(setups._wrong_side_of_vwap(bars, st, 1))

    def test_wrong_side_is_rejected_for_longs_and_shorts(self):
        bars = hourly([(100, 101, 99, 100, 1000)] * 7 + [(110, 112, 108, 110, 5000), (103, 104, 102, 103, 1000)])
        st = _strategy_with(get_config().strategy("breakout"), vwap_side=True)
        self.assertIn("below", setups._wrong_side_of_vwap(bars, st, 1))
        self.assertIsNone(setups._wrong_side_of_vwap(bars, st, -1))
        self.assertIsNone(setups._wrong_side_of_vwap(bars, get_config().strategy("breakout"), 1))   # live: off


class RuleSetTests(unittest.TestCase):
    NEW = ("max_box_atr", "stall_volume", "vwap_side")

    def test_live_is_unchanged(self):
        for name in ("pullback", "breakout", "breakout_10"):
            extra = get_config().strategies[name].model_extra
            self.assertFalse([k for k in self.NEW if k in extra], name)
            self.assertNotEqual(extra.get("stop"), "breakout_bar")

    def test_rule_sets_differ_from_live_only_in_the_four_setups(self):
        live = get_config().model_dump()
        for name, full in (("patel_1h_stops", False), ("patel_1h_full", True)):
            with use_config(available_rule_sets()[name]):
                cfg = get_config()
                dump = cfg.model_dump()
                self.assertEqual(dump["instruments"], live["instruments"])
                self.assertEqual(dump["global_"], live["global_"])
                changed = {k for k in dump["strategies"] if dump["strategies"][k] != live["strategies"][k]}
                self.assertEqual(changed, {"pullback", "pullback_wide", "breakout", "breakout_10"})
                for k in changed:
                    x = cfg.strategies[k].model_extra
                    self.assertEqual((x["target"], x["target_r"]), ("fixed_r", 4.0))
                    self.assertEqual(x["stop"], "breakout_bar" if k.startswith("breakout") else "pullback_low")
                    self.assertEqual(x.get("vwap_side", False), full)
                    self.assertEqual(x.get("regime_source") == "stock", full)
                    self.assertEqual("max_box_atr" in x, full and k.startswith("breakout"))
            self.assertIn("stock_futures_proxy", experiment_index()["testing"][name]["segments"])


class AfterCostsTests(unittest.TestCase):
    def test_shortlisted_trades_only_split_and_by_setup(self):
        from backend.backtest.engine import summarize

        def row(ts, r, shortlisted=True):
            return {"pnl_r": r, "exit_ts": ts, "signal_ts": ts, "status": "closed", "decision": "passed", "entry": 100.0,
                    "stop": 99.0, "setup": "breakout", "direction": "long", "regime": "STRONG_UP", "exit_reason": "target",
                    "soft_checks": {}, "trail_pnl_r": None, "shortlisted": shortlisted}
        rows = [row("2026-05-04T10:15:00", 1.0), row("2026-06-02T10:15:00", 0.05), row("2026-06-03T10:15:00", 9.0, False)]
        s = summarize(rows, "stock_futures_proxy", split_date="2026-06-01")
        groups = s["after_costs"]["groups"]
        self.assertEqual((groups["All shortlisted"]["n"], groups["After the split"]["n"]), (2, 1))
        self.assertAlmostEqual(groups["After the split"]["avg_r"], 0.05 - 2 * 4 / 1e4 * 100, places=3)   # 4 bps a side
        self.assertEqual(groups["After the split: breakout long"]["n"], 1)
        self.assertEqual(s["groups"]["shortlisted"]["avg_r"], 0.525)                                      # still before costs
        self.assertNotIn("after_costs", summarize(rows, "cash_swing"))


if __name__ == "__main__":
    unittest.main()
