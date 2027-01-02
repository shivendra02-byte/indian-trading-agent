"""Setup grades (1 Jan 2027): display only, from stored results."""

import json
import unittest
from pathlib import Path
from unittest import mock

from backend import groups, setup_grades as sg
from backend.db import get_db
from tests._support import IsolatedStateTestCase

LIM = sg.config()["limits"]
NONE = {"closed": 0, "avg_r": None}


def test_of(a, b, na=100, nb=100, se=0.01):
    return {"before": {"trades": na, "avg_r": a}, "after": {"trades": nb, "avg_r": b}, "se": se, "split": "2023-01-01"}


class GradeTests(unittest.TestCase):
    def g(self, *args, live=NONE, before_costs=False, **kw):
        return sg.grade(test_of(*args, **kw), live, LIM, before_costs)["grade"]

    def test_the_four_grades(self):
        good = {"closed": 30, "avg_r": 0.1}
        self.assertEqual(self.g(.2, .2, live=good), "A")
        self.assertEqual(self.g(.2, .2), "B")                                  # no new trades
        self.assertEqual(self.g(.2, .2, live={"closed": 29, "avg_r": .5}), "B")
        self.assertEqual(self.g(.2, .2, live=good, se=.11), "B")               # could be luck
        self.assertEqual(self.g(.2, .2, live=good, se=None), "B")              # an old run that never measured it
        self.assertEqual(self.g(.2, .2, live=good, na=49, nb=50), "B")
        self.assertEqual(self.g(.2, .2, live=good, before_costs=True), "B")
        self.assertEqual(self.g(.2, -.1, live=good), "C")
        self.assertEqual(self.g(.2, .2, live={"closed": 30, "avg_r": -.1}), "C")
        self.assertEqual(self.g(-.1, -.1), "D")
        self.assertEqual(self.g(-.1, -.1, nb=19), "C")                         # too few is never a D
        self.assertEqual(sg.grade({"error": "no backtest"}, NONE, LIM)["grade"], "C")
        self.assertEqual(self.g(0.0, 0.2), "C")

    def test_few_trades_are_pulled_to_zero(self):
        few, many = (sg.grade(test_of(.2, .2, n, n), NONE, LIM)["expected_r"] for n in (30, 500))
        self.assertLess(few, many)
        self.assertEqual(sg.grade(test_of(.2, .2, 50, 50), NONE, LIM)["expected_r"], .1)

    def test_a_month_is_one_bet(self):
        same = [("2024-01-05", 1.0)] * 20 + [("2024-02-05", -1.0)] * 20
        spread = [(f"{2020 + i // 12}-{i % 12 + 1:02d}-05", 1.0 if i % 2 else -1.0) for i in range(40)]
        self.assertGreater(sg.margin(same), 3 * sg.margin(spread))
        self.assertIsNone(sg.margin([("2024-01-05", 1.0)]))


class EvidenceTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        sg.overview()                                                          # creates the tables

    def row(self, key):
        o = sg.overview()
        return next(r for r in o["live"] + o["research"] if r["key"] == key)

    def autotune(self, day, res, status="done"):
        with get_db() as c:
            c.execute("INSERT INTO autotune_runs (created_at, status, results) VALUES (?, ?, ?)", (day, status, json.dumps(res)))

    def test_empty_server_shows_every_setup(self):
        o = sg.overview()
        rows = o["live"] + o["research"]
        self.assertEqual({s["strategy"] for s in sg.config()["setups"]}, {s[0] for s in groups.STRATEGIES})    # none left out
        self.assertEqual(len(rows), len({r["key"] for r in rows}))
        self.assertEqual({r["grade"] for r in rows}, {"C"}, [r["reason"] for r in rows if r["grade"] is None])
        self.assertIn("sweep_stock_sells", {r["key"] for r in o["live"]})
        self.assertIn("momentum", {r["key"] for r in o["research"]})

    def test_auto_tune_baseline_version_and_side(self):
        part = {"train": {"trades": 60, "avg_r": .1}, "test": {"trades": 60, "avg_r": .3}}
        bad = {"train": {"trades": 60, "avg_r": -.1}, "test": {"trades": 60, "avg_r": -.3}}
        self.autotune("2026-12-30 10:00:00", {
            "trend_ewma": {"start": "2018-01-01", "split": "2023-01-01", "baseline": {**part, "first": {"se_r": .05}},
                           "versions": [{"key": "base_metals", "result": bad}]},
            "donchian_squeeze": {"start": "2018-01-01", "split": "2023-01-01", "baseline": part, "versions": [],
                                 "groups": {"Side": [{"name": "long", **part}, {"name": "short", **bad}]}}})
        self.autotune("2026-12-31 10:00:00", {"trend_ewma": {"baseline": bad, "split": "x", "start": "x"}}, status="error")
        buys = self.row("ewma_buys")
        self.assertEqual((buys["grade"], buys["avg_r"], buys["test"]["se"]), ("B", .2, .05))
        self.assertEqual(self.row("ewma_base_metals")["grade"], "D")
        self.assertEqual((self.row("squeeze_buys")["grade"], self.row("squeeze_sells")["grade"]), ("B", "D"))
        self.assertIn("luck not measured", self.row("squeeze_buys")["reason"])

    def test_a_test_from_before_a_rule_change_is_not_used(self):
        part = {"train": {"trades": 60, "avg_r": .1}, "test": {"trades": 60, "avg_r": .3}}
        self.autotune("2026-12-27 10:00:00", {"trend_ewma": {"start": "2018-01-01", "split": "2023-01-01", "baseline": part, "versions": []}})
        self.assertIn("since its rules last changed on 2026-12-28", self.row("ewma_buys")["reason"])

    def rule_run(self, segment, trades, options, rule_set="current", start="2016-01-01"):
        with get_db() as c:
            c.execute("INSERT INTO rule_backtests (created_at, segment, rule_set, start_date, end_date, status, trades, options) "
                      "VALUES ('2027-01-01 12:00:00', ?, ?, ?, '2025-11-30', 'done', ?, ?)",
                      (segment, rule_set, start, json.dumps(trades), json.dumps(options)))

    @staticmethod
    def trade(i, side, r, **kw):
        return {"status": "closed", "signal_ts": f"{2018 if i % 2 else 2023}-{i // 2 % 12 + 1:02d}-10T10:15:00", "direction": side, "setup": "sweep_range",
                "shortlisted": True, "pnl_r": r, "pnl_r_gross": r + .1, "entry": 100, "stop": 98, **kw}

    def test_sweep_buys_and_sells_from_the_longest_run(self):
        rows = [self.trade(i, "long", .1) for i in range(80)] + [self.trade(i, "short", -.1) for i in range(80)]
        self.rule_run("sweep_score", rows, {"split_date": "2022-01-01"})
        self.rule_run("sweep_score", [self.trade(0, "long", -9)], {"split_date": "2022-01-01"}, start="2024-01-01")
        self.rule_run("sweep_score", [self.trade(0, "long", -9)], {"split_date": None}, start="2010-01-01")
        buys, sells = self.row("sweep_stock_buys"), self.row("sweep_stock_sells")
        self.assertEqual((buys["grade"], buys["trades"], buys["avg_r"]), ("B", 80, .1))
        self.assertEqual((sells["grade"], sells["avg_r"]), ("D", -.1))

    def test_index_breakout_counts_costs_and_only_picked_trades(self):
        def t(i, r, **kw):
            return {**self.trade(i, "long", r, **kw), "setup": kw.get("setup", "ixb_now_trail"), "pnl_r_gross": r + .08}
        rows = [t(i, .1) for i in range(60)] + [t(i, 9, shortlisted=False) for i in range(60)] + [t(i, 9, setup="ixb_cap_trail") for i in range(5)]
        self.rule_run("index_breakout", rows, {"split_date": "2022-01-01"})
        got = self.row("breakout_index_buys")
        self.assertEqual((got["trades"], got["avg_r"]), (60, .1))          # the run took its costs off itself

    def test_research_run_with_other_settings_is_skipped(self):
        rows = [{"status": "closed", "entry_date": f"{2019 + i % 7}-05-0{i % 9 + 1}", "pnl_r": .2, "direction": "long"} for i in range(140)]
        with get_db() as c:
            for start, extra in (("2018-01-01", {}), ("2012-01-01", {"overrides": {"stop_atr": 2}})):
                c.execute("INSERT INTO research_backtests (strategy, created_at, status, params, trades) VALUES ('ewma_both', '2027-01-01', 'done', ?, ?)",
                          (json.dumps({"start_date": start, "end_date": "2026-12-31", "split_date": "2023-01-01", **extra}), json.dumps(rows)))
        got = self.row("ewma_both")
        self.assertEqual((got["grade"], got["test"]["start"]), ("B", "2018-01-01"))

    def test_new_trades_only_from_the_proof_date(self):
        def t(day, r, side="long", seg="stock_futures"):
            return {"status": "closed", "r": r, "entry_date": f"{day} 10:15", "side": side, "segment": seg}
        rows = [t("2026-12-29", 5), t("2026-12-30", 1), t("2026-12-31", 2, side="short"), t("2026-12-31", 4, seg="mcx")]
        s = next(x for x in sg.config()["setups"] if x["key"] == "sweep_stock_buys")
        self.assertEqual(sg.live_record(s, rows, "2026-12-30"), {"closed": 1, "avg_r": 1.0})

    def test_one_broken_strategy_does_not_hide_the_rest(self):
        real = groups.trades
        with mock.patch.object(groups, "trades", side_effect=lambda k: 1 / 0 if k == "sweep" else real(k)):
            o = sg.overview()
        self.assertIsNone(next(r for r in o["live"] if r["key"] == "sweep_mcx")["grade"])
        self.assertEqual(len(o["live"]) + len(o["research"]), len(sg.config()["setups"]))


class WiringTests(unittest.TestCase):
    def test_versions_exist(self):
        from backend.autotune import spec
        for s in sg.config()["setups"]:
            if "autotune" in s["test"]:
                self.assertIn(s["test"]["autotune"], spec.STRATEGIES)
                if "version" in s["test"]:
                    self.assertIn(s["test"]["version"], {v["key"] for v in spec.STRATEGIES[s["test"]["autotune"]]["variants"]})

    def test_nothing_that_trades_reads_it(self):
        root = Path(sg.__file__).parent
        users = {str(p.relative_to(root)) for p in root.rglob("*.py") if "setup_grades" in p.read_text()}
        self.assertEqual(users, {"app.py", "setup_grades.py", "routers/setup_grades.py", "autotune/checks.py"})


if __name__ == "__main__":
    unittest.main()
