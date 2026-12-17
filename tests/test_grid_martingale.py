"""Grid + martingale test (17 Dec 2026, backtest only)."""

import unittest
from datetime import date, timedelta

import numpy as np

from backend.research import config as rcfg, grid
from tests._support import IsolatedStateTestCase

P = {"atr_period": 2, "trend_sma": 3, "step_atr": 1.0, "stop_steps": 5}


def bars(*ohlc, start=date(2024, 1, 1)):
    """Three flat warm-up days (ATR 10) and then the given days."""
    days = [(100, 105, 95, 100)] * 3 + list(ohlc)
    return [{"ts": (start + timedelta(days=i)).isoformat() + "T00:00:00", "open": o, "high": h, "low": lo, "close": c}
            for i, (o, h, lo, c) in enumerate(days)]


def walk(seed, n=2500, vol=.012, steps=1000):
    """Random daily bars without any drift. Fine steps inside the day: with a coarse path the price jumps past the
    levels, and every version looks worse than it is."""
    r = np.random.default_rng(seed)
    x = np.concatenate([[1.0], np.cumprod(1 + r.normal(0, vol / steps ** .5, n * steps))]) * 1000
    out = []
    for i in range(n):
        day = x[i * steps:(i + 1) * steps + 1]
        out.append({"ts": (date(2018, 1, 1) + timedelta(days=i)).isoformat() + "T00:00:00", "open": float(day[0]),
                    "high": float(day.max()), "low": float(day.min()), "close": float(day[-1])})
    return out


class SimulateTests(unittest.TestCase):
    def sim(self, data, lots=(1, 2, 4, 8, 16), side="long", **kw):
        kw = {"stop": True, "pv": 1, "margin": .1, "bps": 0, "roll_bps": 0, **kw}
        return grid.simulate(data, side, list(lots), P, **kw)

    def test_adds_on_the_way_down_and_closes_one_step_above_the_average(self):
        # lots at 100, 90 (2), 80 (4) -> average 600 / 7 = 85.71; target 95.71
        out = self.sim(bars((100, 102, 89, 91), (91, 93, 79, 85), (85, 96, 84, 95)))
        b = out["baskets"][0]
        self.assertEqual((b["lots"], b["why"]), (7, "target"))
        self.assertAlmostEqual(b["pnl"], 70)                                    # 7 lots x one step of 10

    def test_stop_closes_everything(self):
        out = self.sim(bars((100, 100, 49, 50)))["baskets"][0]                  # through all five levels to 50
        self.assertEqual((out["lots"], out["why"]), (31, "stop"))
        self.assertAlmostEqual(out["pnl"], -(50 + 2 * 40 + 4 * 30 + 8 * 20 + 16 * 10))

    def test_a_day_that_added_lots_needs_the_close_beyond_the_target(self):
        day = (100, 111, 89, 100)                                               # touched both 90 and 111
        self.assertEqual(self.sim(bars(day))["baskets"][0]["why"], "end of the data")
        self.assertEqual(self.sim(bars((100, 111, 91, 100)))["baskets"][0]["why"], "target")

    def test_gap_beyond_the_stop_fills_at_the_open_without_adding(self):
        b = self.sim(bars((100, 101, 95, 96), (40, 45, 39, 44)))["baskets"][0]
        self.assertEqual((b["lots"], b["why"], b["pnl"]), (1, "stop", -60))

    def test_short_side_mirrors_and_costs_count(self):
        data = bars((100, 111, 98, 109), (109, 121, 107, 115), (115, 116, 104, 105))
        out = self.sim(data, side="short", bps=100)["baskets"][0]
        fills, exit_ = 100 + 2 * 110 + 4 * 120, 800 / 7 - 10
        self.assertAlmostEqual(out["pnl"], 70 - (fills + 7 * exit_) / 100)

    def test_money_needed_and_margin_call(self):
        data = bars((100, 100, 72, 73), (73, 74, 61, 62), (62, 63, 55, 56), (56, 60, 55, 58))
        free = self.sim(data)
        # 31 lots, paid 2120, worst price 55: margin 170.5 + loss 135
        self.assertAlmostEqual(free["needed"], 31 * 5.5 + (2120 - 31 * 55))
        self.assertIsNone(self.sim(data, capital=free["needed"] + 1)["called"])
        small = self.sim(data, capital=150)
        self.assertEqual(small["called"], "2024-01-05")
        self.assertLess(small["pnl"], 0)
        self.assertGreaterEqual(150 + small["pnl"], 0)                          # closed while money was left


class FairnessTests(unittest.TestCase):
    def test_random_prices_without_costs_break_even(self):
        """Neither the trade without a grid nor the martingale gains or loses much from the way a day is read."""
        p, data = rcfg.load()["grid_test"], [walk(s) for s in range(12)]
        for version, low in (("single", .93), ("martingale_2", .85)):
            rows = [r["pnl"] for d in data for side in ("long", "short")
                    for r in grid.simulate(d, side, p["versions"][version]["lots"], p, stop=True, pv=1, margin=0, bps=0,
                                           roll_bps=0)["baskets"]]
            pf = sum(x for x in rows if x > 0) / -sum(x for x in rows if x < 0)
            self.assertTrue(low < pf < 1.08, (version, pf))


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    def test_no_version_makes_money_on_random_prices(self):
        """The martingale wins most baskets and still has no edge: on random prices the profit is noise, minus costs."""
        out = grid.run(lambda s: (walk(sum(map(ord, s))), 10))
        self.assertEqual((len(out["table"]), len(out["markets"])), (15, 105))
        t = {(x["side"], x["version"]): x for x in out["table"]}
        double, single = t["long", "martingale_2"], t["long", "single"]
        self.assertGreater(double["win_rate"], 80)
        self.assertLess(double["worst"], -5 * double["avg_win"])
        self.assertLess(double["worst"], 5 * single["worst"])
        self.assertNotIn("misses", single)
        self.assertTrue(all(x["misses"] for x in out["table"] if x["version"] != "single"))

    def test_missing_history_is_named(self):
        out = grid.run(lambda s: ([], None))
        self.assertEqual((out["table"], out["skipped"]), ([], rcfg.load()["grid_test"]["symbols"]))


if __name__ == "__main__":
    unittest.main()
