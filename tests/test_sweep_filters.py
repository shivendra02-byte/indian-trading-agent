"""Sweeps against a trend and tighter stops (28 Dec 2026, backtest only)."""

import unittest

from backend.backtest import sweep_filters as sf
from tests.test_sweep_momentum import bars_from, flip, trade as base_trade

OFF = {"against_daily": False, "against_hourly": False, "against_move": False}


def trade(day, r, symbol="A", tight=None, **against):
    return {**base_trade(day, r, symbol=symbol), **OFF, **against, "tight_stop_r": tight or {"0.75": r, "0.5": r}}


class ReadingTests(unittest.TestCase):
    def test_falling_stock_is_against_buys_only(self):
        down = bars_from([200 - 0.8 * i for i in range(120)])
        flat = bars_from([100.0] * 120)
        pat = {"sweep_ts": down[-1]["ts"][:16]}
        r = sf.Readings(down, down)
        buy, sell = r.tags(119, 120, pat, "long"), r.tags(119, 120, pat, "short")
        self.assertEqual([buy[k] for k in OFF], [True] * 3)
        self.assertEqual([sell[k] for k in OFF], [False] * 3)
        self.assertEqual([sf.Readings(flip(down), flip(down)).tags(119, 120, pat, "short")[k] for k in OFF], [True] * 3)
        self.assertEqual([sf.Readings(flat, flat).tags(119, 120, pat, "long")[k] for k in OFF], [False] * 3)

    def test_a_dip_inside_a_rising_stock_is_not_a_downtrend(self):
        bars = bars_from([100 + 0.5 * i for i in range(110)] + [154 - 3 * i for i in range(1, 11)])
        r = sf.Readings(bars, bars).tags(119, 120, {"sweep_ts": bars[-1]["ts"][:16]}, "long")
        self.assertFalse(r["against_hourly"])
        self.assertTrue(r["against_move"])

    def test_only_bars_before_the_sweep_and_completed_days_count(self):
        up = bars_from([100 + 0.8 * i for i in range(120)])
        crash = up[:-1] + [{**up[-1], "close": 50.0, "low": 49.0}]
        pat = {"sweep_ts": up[-1]["ts"][:16]}
        self.assertEqual(sf.Readings(crash, crash).tags(119, 119, pat, "long"), sf.Readings(up, up).tags(119, 119, pat, "long"))


class SummaryTests(unittest.TestCase):
    def test_a_filter_passes_only_when_the_removed_trades_lose_in_both_periods(self):
        rows = [trade(2 * i, 1.0 if i % 2 else -0.5) for i in range(110)]
        rows += [trade(2 * i, -0.8, symbol="B", against_daily=True) for i in range(110)]
        got = sf.summary(rows, "2026-04-20")
        self.assertTrue(got["verdicts"][sf.FILTERS["daily"]])
        self.assertFalse(got["verdicts"][sf.FILTERS["hourly"]])           # removes nothing
        rows += [trade(2 * i, 1.0, symbol="C", against_daily=True) for i in range(50)]
        rows += [trade(2 * i, 1.0, symbol="D", against_daily=True) for i in range(50)]
        self.assertFalse(sf.summary(rows, "2026-04-20")["verdicts"][sf.FILTERS["daily"]])

    def test_tighter_stop_is_costed_in_its_own_r(self):
        from backend.backtest.batch import COST_KIND
        from backend.research.config import cost_bps
        got = sf.summary([trade(0, 1.0, tight={"0.75": 1.2, "0.5": None})])
        cost = 2 * cost_bps(COST_KIND["sweep_proxy"]) / 1e4 * 100 / 2     # entry 100, stop 2 away
        self.assertAlmostEqual(got["groups"]["Stop at 75% of the distance"]["avg_r"], 1.2 - cost / 0.75, places=3)
        self.assertEqual(got["groups"]["Stop at 50% of the distance"], {"trades": 0, "still_open": 0})
        self.assertEqual(got["checks"], [])

    def test_the_same_target_price_with_a_nearer_stop(self):
        seen = []
        c = {"direction": "short", "entry": 100.0, "stop": 104.0, "target": 92.0, "rr": 2.0}
        out = sf.tighter_stops(c, lambda x: seen.append(x) or {"status": "closed", "pnl_r": 0.5})
        self.assertEqual([(x["stop"], x["target"], round(x["rr"], 2)) for x in seen], [(103.0, 92.0, 2.67), (102.0, 92.0, 4.0)])
        self.assertEqual(out, {"0.75": 0.5, "0.5": 0.5})

    def test_older_runs_and_tracked_only_trades(self):
        self.assertIsNone(sf.summary([base_trade(0, 1.0)]))
        rows = [trade(0, 1.0), {**trade(4, -1.0), "decision": "soft_rejected"}]
        self.assertEqual(sf.summary(rows)["groups"][sf.BASE]["trades"], 1)

    def test_the_live_rule_reads_none_of_it(self):
        from backend.signals import liquidity_sweep
        self.assertFalse([k for k in liquidity_sweep.DEFAULTS if k.startswith("against") or "fraction" in k])


if __name__ == "__main__":
    unittest.main()
