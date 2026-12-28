"""The daily trend books never trade across a hole in the price history (15 Dec 2026)."""

import random
import unittest
from datetime import date, timedelta
from unittest import mock

from backend.research import alerts, trend
from backend.research import trend_portfolio as tp
from backend.research import config as rcfg
from backend.research.data import segments
from tests._support import IsolatedStateTestCase

CTX = {"kind": "mcx", "pv": 10.0, "contract": None, "cost_bps": 3.0, "roll_bps": 4.0, "one_r": 10_000.0}
KEYS = ("ewma_both", "tsmom", "tsmom_metals")


def walk(n, start, price, drift, seed):
    rng, d, out = random.Random(seed), start, []
    while len(out) < n:
        if d.weekday() < 5:
            o = price
            price *= 1 + drift + rng.gauss(0, 0.006)
            out.append({"ts": f"{d}T00:00:00", "open": o, "high": max(o, price) * 1.003,
                        "low": min(o, price) * 0.997, "close": price, "volume": 1})
        d += timedelta(days=1)
    return out


BEFORE = walk(420, date(2017, 1, 2), 1000, -0.0015, 3)
AFTER = walk(420, date(2021, 1, 4), BEFORE[-1]["close"] * 1.8, 0.0012, 4)


def run(key, bars, **over):
    p = {**rcfg.strategy(key), "instruments": ["GOLDM"], "trail": None, **over}
    with mock.patch.object(trend, "_ctx", side_effect=lambda s: dict(CTX)):
        return trend.run_trades(key, p, bars_for=lambda s: bars)


class TradeTests(IsolatedStateTestCase, unittest.TestCase):
    def test_no_trade_crosses_the_hole(self):
        for key in KEYS:
            old, _ = run(key, BEFORE + AFTER, max_gap_days=0)
            crossing = [t for t in old if t["entry_date"] < "2021" <= (t["exit_date"] or "9999")]
            self.assertEqual(len(crossing), 1, key)                    # the bug
            self.assertLess(crossing[0]["pnl_r"], -5)

            new, states = run(key, BEFORE + AFTER)
            self.assertFalse([t for t in new if t["entry_date"] < "2021" <= (t["exit_date"] or "9999")])
            cut = [t for t in new if t["exit_reason"] == "data_gap"]
            self.assertEqual([(t["entry_date"], t["exit_date"], t["exit_price"]) for t in cut],
                             [(crossing[0]["entry_date"], BEFORE[-1]["ts"][:10], round(BEFORE[-1]["close"], 2))])
            self.assertEqual(states["GOLDM"]["no_prices"], f"{BEFORE[-1]['ts'][:10]} → 2021-01-04")

    def test_after_the_hole_the_rule_starts_afresh(self):
        for key in KEYS:
            both, st = run(key, BEFORE + AFTER)
            alone, st_alone = run(key, AFTER)
            self.assertTrue(alone)
            self.assertEqual([t for t in both if t["entry_date"] >= "2021"], alone)
            self.assertEqual(st["GOLDM"]["signal"], st_alone["GOLDM"]["signal"])

    def test_unbroken_history_is_unchanged(self):
        for key in KEYS:
            self.assertEqual(run(key, AFTER), run(key, AFTER, max_gap_days=0))

    def test_too_little_history_since_the_hole_gives_no_new_trade(self):
        trades, states = run("trend_ewma", BEFORE + AFTER[:100])
        self.assertFalse([t for t in trades if t["entry_date"] >= "2021"])
        self.assertIn("100 daily bars since the last hole", states["GOLDM"]["note"])


class AlertTests(unittest.TestCase):
    def test_decisions_use_only_the_history_since_the_hole(self):
        for key, rule in (("trend_ewma", alerts.ewma_decisions), ("tsmom_metals", alerts.decisions)):
            p = {**rcfg.strategy(key), "instruments": ["GOLDM"]}
            n = next(n for n in range(320, 420) if rule(p, lambda s: AFTER[:n], {}))
            self.assertEqual(rule(p, lambda s: BEFORE + AFTER[:n], {}), rule(p, lambda s: AFTER[:n], {}))
            self.assertEqual(rule(p, lambda s: BEFORE + AFTER[:60], {}), [])          # still warming up


class SqueezeTests(IsolatedStateTestCase, unittest.TestCase):
    def test_no_trade_crosses_the_hole(self):
        crossed = cut = 0
        for seed in range(30):
            a = walk(420, date(2017, 1, 2), 1000, -0.0015, seed)
            bars = a + walk(420, date(2021, 1, 4), a[-1]["close"] * 1.8, 0.0012, seed + 500)
            old, _ = run("donchian_squeeze", bars, max_gap_days=0)
            new, _ = run("donchian_squeeze", bars)
            crossed += len([t for t in old if t["entry_date"] < "2021" <= (t["exit_date"] or "9999")])
            self.assertFalse([t for t in new if t["entry_date"] < "2021" <= (t["exit_date"] or "9999")])
            cut += len([t for t in new if t["exit_reason"] == "data_gap"])
        self.assertGreater(crossed, 0)
        self.assertGreater(cut, 0)


class PortfolioTests(unittest.TestCase):
    def sim(self, series, **over):
        p = {**rcfg.strategy("trend_portfolio"), "max_lot_risk_pct": 100, "max_open_risk_pct": 1000,
             "max_group_risk_pct": 1000, **over}
        return tp.simulate(series, p, ctx_for=lambda s: dict(CTX))[0], tp.state(series, p)

    def test_position_closes_before_the_hole_and_the_rule_starts_afresh(self):
        bars = {"GOLDM": BEFORE + AFTER}
        old, _ = self.sim(bars, max_gap_days=0)
        self.assertTrue([t for t in old if t["entry_date"] < "2021" <= (t["exit_date"] or "9999")])
        new, st = self.sim(bars)
        self.assertFalse([t for t in new if t["entry_date"] < "2021" <= (t["exit_date"] or "9999")])
        cut = [t for t in new if t["exit_reason"] == "data_gap"]
        self.assertEqual([(t["exit_date"], t["exit_price"]) for t in cut],
                         [(BEFORE[-1]["ts"][:10], round(BEFORE[-1]["close"], 2))])
        alone, st_alone = self.sim({"GOLDM": AFTER})
        self.assertTrue(alone)
        self.assertEqual([t for t in new if t["entry_date"] >= "2021"], alone)
        self.assertEqual(st["GOLDM"].pop("no_prices"), f"{BEFORE[-1]['ts'][:10]} → 2021-01-04")
        self.assertEqual(st, st_alone)

    def test_a_hole_in_one_market_leaves_the_others_alone(self):
        other = walk(1400, date(2017, 1, 2), 500, 0.001, 9)
        both, _ = self.sim({"GOLDM": BEFORE + AFTER, "CRUDEOILM": other})
        alone, _ = self.sim({"CRUDEOILM": other})
        self.assertTrue(alone)
        self.assertEqual([t for t in both if t["symbol"] == "CRUDEOILM"], alone)

    def test_unbroken_history_is_unchanged(self):
        self.assertEqual(self.sim({"GOLDM": AFTER}), self.sim({"GOLDM": AFTER}, max_gap_days=0))


class SegmentTests(unittest.TestCase):
    def test_todays_partial_bar_after_a_late_sync_is_not_a_hole(self):
        bars = AFTER[:5] + [{**AFTER[30], "partial": True}]
        self.assertEqual(len(segments(bars, 10)), 1)
        self.assertEqual(len(segments(AFTER[:5] + [AFTER[30]], 10)), 2)

    def test_live_books_have_the_setting(self):
        self.assertTrue(all(rcfg.strategy(k)["max_gap_days"] == 10 for k in (*KEYS, "donchian_squeeze", "trend_portfolio")))


if __name__ == "__main__":
    unittest.main()
