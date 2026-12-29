"""Two Forex Factory rules next to the live EWMA book (asked 29 Dec 2026), backtest only."""

import math
import unittest
from unittest.mock import patch

from backend.research import config as rcfg
from backend.research import forum_rules as fr
from backend.research.registry import all_entries
from tests._support import IsolatedStateTestCase
from tests.test_breakout_study import CTX, make


def P(**over) -> dict:
    return {**rcfg.strategy("forum_rules"), **over}


def rising(n: int = 120, step: float = 0.5) -> list[tuple]:
    return [(100 + step * i, 101 + step * i, 99 + step * i, 100.4 + step * i) for i in range(n)]


def run(version: str, rows: list[tuple], **over) -> list[dict]:
    return fr.simulate(version, make(rows), P(**over), "TESTM", dict(CTX))


class SupertrendTests(unittest.TestCase):
    def test_line_is_under_price_in_a_rise_and_flips_in_a_fall(self):
        st = fr.supertrend(make(rising() + [(159, 159, 120, 121), (121, 122, 110, 111)]), 10, 3.0)
        self.assertEqual(st[118][0], 1)
        self.assertLess(st[118][1], 159)
        self.assertEqual(st[-1][0], -1)
        self.assertIsNone(st[3])

    def test_same_sides_as_the_option_books_supertrend(self):
        from backend.signals.nifty_options import supertrend_dirs
        bars = make([(100 + 9 * math.sin(i / 9), 101.5 + 9 * math.sin(i / 9), 98.5 + 9 * math.sin(i / 9),
                      100 + 9 * math.sin((i + 1) / 9)) for i in range(200)])
        self.assertEqual([x and x[0] for x in fr.supertrend(bars, 10, 3.0)], supertrend_dirs(bars, 10, 3.0))


class TripleSupertrendTests(unittest.TestCase):
    def test_enters_once_next_open_with_a_two_atr_stop_and_two_r_target(self):
        # a steady rise sits ~2.25 above its 10 EMA (over 0.5 ATR); one flat day brings the average close
        rows = rising() + [(159.4, 159.8, 157.3, 157.8), (158, 159, 157.5, 158.5), (158.5, 159, 158, 158.6)]
        bars, p = make(rows), P()
        pre = fr._pre(bars, p)
        self.assertEqual(fr.tst_side(bars, 119, p, pre), 0)
        self.assertEqual(fr.tst_side(bars, 120, p, pre), 1)
        t, = run("tst_2r", rows)
        self.assertEqual((t["direction"], t["entry_price"], t["extra"]["signal"]), ("long", 158, bars[120]["ts"][:10]))
        self.assertAlmostEqual(t["entry_price"] - t["stop"], 2 * pre["atr"][120], places=1)
        self.assertAlmostEqual(t["target"] - t["entry_price"], 2 * (t["entry_price"] - t["stop"]), places=1)

    def test_trailing_version_has_no_target_and_the_stop_follows(self):
        rows = rising() + [(159.4, 159.8, 157.3, 157.8)] + [(158 + 2 * i, 160 + 2 * i, 157.5 + 2 * i, 159.5 + 2 * i)
                                                          for i in range(20)] + [(190, 190, 150, 151)]
        t, = run("tst_trail", rows)
        self.assertIsNone(t["target"])
        self.assertEqual(t["exit_reason"], "trailing_stop")
        self.assertGreater(t["exit_price"], t["entry_price"])


class InsideBarTests(unittest.TestCase):
    MOTHER, INSIDE = (160, 163, 158, 161), (161, 162, 160, 161.5)

    def rows(self, *after) -> list[tuple]:
        return rising() + [self.MOTHER, self.INSIDE, *after]

    def test_fills_at_the_mother_high_and_takes_three_r(self):
        t, = run("inside_bar", self.rows((161.5, 164, 161, 163.8), (164, 179, 163.5, 178)))
        self.assertEqual((t["entry_price"], t["stop"], t["target"]), (163, 158, 178))
        self.assertEqual((t["exit_reason"], t["exit_price"], t["extra"]["gross_r"]), ("target", 178, 3.0))

    def test_a_day_touching_entry_and_stop_is_a_loss(self):
        t, = run("inside_bar", self.rows((161.5, 180, 157, 170), (170, 171, 169, 170)))
        self.assertEqual((t["exit_reason"], t["extra"]["gross_r"]), ("stop", -1.0))
        self.assertEqual(t["entry_date"], t["exit_date"])

    def test_a_gap_past_the_order_fills_at_the_open(self):
        t, = run("inside_bar", self.rows((165, 166, 164, 165.5)))
        self.assertEqual((t["entry_price"], t["target"]), (165, 186))

    def test_order_ends_after_three_days_or_a_close_past_the_other_end(self):
        quiet = [(161, 162.9 - 0.01 * i, 158.1 + 0.01 * i, 161) for i in range(4)]
        # days that are themselves inside bars would place new orders, so switch the trend filter off for them
        with patch.object(fr, "inside_side", lambda bars, i, pre: 1 if i == 121 else 0):
            self.assertEqual(run("inside_bar", self.rows(*quiet[:3], (161, 170, 160, 169))), [])
            self.assertEqual(run("inside_bar", self.rows((160, 160.5, 156, 157), (157, 170, 157, 169))), [])
            self.assertEqual(len(run("inside_bar", self.rows(*quiet[:2], (161, 170, 160, 169)))), 1)

    def test_no_order_against_the_trend_and_sells_mirror(self):
        fall = [(300 - r[0], 300 - r[2], 300 - r[1], 300 - r[3]) for r in self.rows((161.5, 164, 161, 163.8))]
        t, = run("inside_bar", fall)
        self.assertEqual((t["direction"], t["entry_price"], t["stop"]), ("short", 137, 142))


class VerdictTests(unittest.TestCase):
    BAR = {"min_later_trades": 50, "min_profit_factor": 1.2}

    def row(self, before, after, drop=5.0, n=60, pf=1.5):
        return {"all": {"n": 2 * n, "total_r": before + after, "max_drawdown_r": drop},
                "train": {"n": n, "total_r": before}, "test": {"n": n, "total_r": after, "profit_factor": pf}}

    def test_every_check_must_hold(self):
        live = self.row(10, 10, 5.0)          # 4R per R of drop
        self.assertTrue(fr.verdict(self.row(12, 12), live, self.BAR)["passed"])
        for bad in (self.row(-1, 30), self.row(30, -1), self.row(12, 12, n=20), self.row(12, 12, pf=1.1),
                    self.row(12, 12, drop=10)):
            self.assertFalse(fr.verdict(bad, live, self.BAR)["passed"])
        self.assertFalse(fr.verdict({"all": {"n": 0}, "train": {"n": 0}, "test": {"n": 0}}, live, self.BAR)["passed"])

    def test_overlap_counts_days_in_the_same_trade(self):
        a = {"symbol": "GOLDM", "direction": "long", "entry_date": "2026-01-01", "exit_date": "2026-01-10"}
        self.assertEqual(fr.overlap_pct([a], [{**a, "entry_date": "2026-01-06", "exit_date": None}]), 50)
        self.assertEqual(fr.overlap_pct([a], [{**a, "direction": "short"}]), 0)
        self.assertIsNone(fr.overlap_pct([], [a]))


class BacktestTests(IsolatedStateTestCase, unittest.TestCase):
    def test_reports_every_version_with_a_verdict_only_on_the_fixed_dates(self):
        from datetime import date
        from backend.marketdata.store import ensure_marketdata_tables
        from tests.test_breakout_study import _days
        ensure_marketdata_tables()
        rows = [(c := 100 + 0.02 * i + 12 * math.sin(i / 25) + 2 * math.sin(i * 1.7),
                 c + (w := 0.8 if i % 9 == 0 else 3.0), c - w, c + 0.5)
                for i in range(2300)]
        bars = [{**b, "ts": f"{d}T00:00:00"} for b, d in zip(make(rows), _days(2300, date(2017, 1, 2)))]
        params = {"start_date": "2018-01-01", "end_date": "2025-12-31", "split_date": "2023-01-01"}
        out = fr.backtest(params, bars_for=lambda s: bars if s != "COPPER" else bars[:200])
        ex = out["extra"]
        self.assertEqual(set(ex["variants"]), {*fr.VERSIONS, "live"})
        self.assertEqual(ex["forum"]["missing"], ["COPPER"])
        for v in fr.VERSIONS:
            self.assertGreater(ex["variants"][v]["all"]["n"], 0, v)
            self.assertIn("passed", ex["forum"]["versions"][v])
            self.assertLessEqual(ex["forum"]["versions"][v]["double_costs"]["total_r"], ex["variants"][v]["all"]["total_r"])
        self.assertTrue(all("2018-01-01" <= t["entry_date"] <= "2025-12-31" for t in out["trades"]))
        other = fr.backtest({**params, "split_date": "2024-01-01"}, bars_for=lambda s: bars)
        self.assertNotIn("passed", other["extra"]["forum"]["versions"]["tst_2r"])

    def test_never_runs_live(self):
        e = all_entries()["forum_rules"]
        self.assertFalse(e["enabled"])
        self.assertEqual(e["live"]()["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
