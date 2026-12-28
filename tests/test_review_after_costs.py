"""The weekly review judges backtests after costs (28 Dec 2026: it had called two losing liquidity-sweep
runs "mildly positive" from their before-cost figures)."""

import json
import unittest
from datetime import date

from backend.backtest import costs, engine
from backend.db import get_db
from tests._support import IsolatedStateTestCase


def trade(pnl, i=0, **kw):
    """Entry 100, stop 0.5 away: 4 bps a side costs 0.16R."""
    day = f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}"
    return {"status": "closed", "symbol": "TCS", "setup": "sweep_range", "direction": "long", "decision": "passed", "shortlisted": True,
            "signal_ts": f"{day}T10:15:00", "exit_ts": f"{day}T14:15:00", "exit_reason": "stop", "regime": "SIDEWAYS",
            "entry": 100.0, "stop": 99.5, "pnl_r": pnl, "mfe_r": 1.0, "mae_r": 0.5, "stacked_all": False, **kw}


# +0.05R a trade before costs (35 wins of +2R in 100), like the sweep runs
SWEEP = [trade(2.0 if i < 35 else -1.0, i) for i in range(100)]


def store(segment, trades, status="done", summary=None):
    engine.ensure_tables()
    with get_db() as conn:
        return conn.execute(
            "INSERT INTO rule_backtests (segment, rule_set, rule_version, start_date, end_date, status, summary, trades) "
            "VALUES (?, 'current', 'v', '2026-01-01', '2026-06-01', ?, ?, ?)",
            (segment, status, json.dumps(summary if summary is not None else engine.summarize(trades, segment)),
             json.dumps(trades))).lastrowid


class ResultTests(IsolatedStateTestCase, unittest.TestCase):
    def test_a_small_edge_before_costs_is_a_loss_after_them(self):
        summary = engine.summarize(SWEEP, "sweep_proxy")
        self.assertEqual(summary["groups"]["shortlisted"]["avg_r"], 0.05)
        got = costs.result("sweep_proxy", SWEEP, summary)
        self.assertEqual((got["basis"], got["bps_per_side"]), ("after_costs", 4.0))
        self.assertEqual((got["shortlisted"]["n"], got["shortlisted"]["avg_r"]), (100, -0.11))
        self.assertEqual(got["before_costs"], {"avg_r": 0.05, "total_r": 5.0})
        self.assertEqual(SWEEP[0]["pnl_r"], 2.0)                                     # stored trades untouched

    def test_same_trades_as_the_run_summary(self):
        rows = SWEEP[:10] + [trade(1.0, 11, stacked_all=True), trade(1.0, 12, shadow_setup=True), trade(1.0, 13, shortlisted=False),
                             trade(None, 14, status="no_fill")]
        summary = engine.summarize(rows, "sweep_proxy")
        got = costs.result("sweep_proxy", rows, summary)
        for g in ("shortlisted", "all_trackable"):
            self.assertEqual(got[g]["n"], summary["groups"][g]["n"], g)
        self.assertEqual({k: v["n"] for k, v in got["by_setup"].items()}, {k: v["n"] for k, v in summary["by_setup"].items()})

    def test_costs_are_never_taken_off_twice(self):
        rows = [trade(-0.11, i, pnl_r_gross=0.05, cost_r=0.16) for i in range(5)]
        got = costs.result("triangles", rows, {})
        self.assertEqual((got["basis"], got["shortlisted"]["avg_r"], got["before_costs"]["avg_r"]), ("after_costs", -0.11, 0.05))

    def test_without_a_cost_model_it_says_before_costs(self):
        groups = {"groups": {"shortlisted": {"n": 100, "avg_r": 0.05}}}
        self.assertEqual(costs.result("nifty_options_proxy", SWEEP, groups)["basis"], "before_costs")
        self.assertEqual(costs.result("sweep_proxy", [], groups)["basis"], "before_costs")       # no stored trades
        self.assertEqual(costs.result("sweep_proxy", [*SWEEP, trade(1.0, 101, stop=None)], groups)["basis"], "before_costs")


class ReviewTests(IsolatedStateTestCase, unittest.TestCase):
    def test_memory_gives_the_after_cost_result(self):
        from backend.review_memory import rule_backtests_since
        store("sweep_proxy", SWEEP)
        store("nifty_options_proxy", SWEEP, summary={"groups": {"shortlisted": {"n": 100, "avg_r": 0.05}}})
        store("sweep_proxy", [], status="running", summary={})
        running, options, sweep = rule_backtests_since("2020-01-01")
        self.assertIsNone(running["shortlisted"])
        self.assertEqual((options["shortlisted"]["basis"], options["shortlisted"]["avg_r"]), ("before_costs", 0.05))
        s = sweep["shortlisted"]
        self.assertEqual((s["basis"], s["avg_r"], s["avg_r_before_costs"]), ("after_costs", -0.11, 0.05))

    def test_live_and_backtest_are_compared_after_the_same_costs(self):
        from backend.journal.postmortem import _backtest_expectation, live_vs_backtest
        store("stock_futures_proxy", SWEEP)
        live = [{"segment": "stock_futures", "setup": "pullback", "direction": "long", "decision": "approved", "entry": 100, "stop": 99.5,
                 "fill_price": 100, "pnl_r": 2.0 if i % 3 == 0 else -1.0, "signal_date": f"2026-12-{8 + i % 3:02d}",
                 "exit_ts": "2026-12-24T10:00:00"} for i in range(12)]
        exp = _backtest_expectation(live)
        self.assertEqual((exp["stock_futures"]["basis"], exp["stock_futures"]["shortlisted"]["avg_r"]), ("after_costs", -0.11))
        got = live_vs_backtest(live, exp)["stock_futures"]
        self.assertEqual((got["basis"], got["live"]["n"], got["live"]["avg_r"], got["backtest"]["avg_r"]), ("after_costs", 12, -0.16, -0.11))
        self.assertEqual(got["backtest_before_costs"]["avg_r"], 0.05)

    def test_sweeps_are_measured_against_the_sweep_backtest(self):
        from backend.journal.postmortem import _backtest_expectation, live_vs_backtest
        store("stock_futures_proxy", [trade(1.0, i, setup="pullback") for i in range(40)])
        run = store("sweep_proxy", SWEEP + [trade(2.0, i, setup="sweep_trend") for i in range(50)])
        with get_db() as conn:       # a newer run of an experiment doesn't replace the live rules' run
            conn.execute("UPDATE rule_backtests SET rule_set = 'sweep_vol_2x' WHERE id = ?", (store("sweep_proxy", SWEEP[:10]),))
        def rec(setup, pnl, day, **kw):
            return {"segment": "stock_futures", "setup": setup, "direction": "long", "decision": "approved", "entry": 100, "stop": 99.5,
                    "fill_price": 100, "pnl_r": pnl, "signal_date": day, "exit_ts": f"{day}T14:15:00", **kw}
        live = [rec("sweep_range", -1.0, f"2026-12-{21 + i % 4}") for i in range(12)] + [rec("pullback", 1.0, "2026-12-08")]
        exp = _backtest_expectation([*live, rec("orb", 1.0, "2026-12-22")])               # shadow ORB: no line of its own
        self.assertEqual(sorted(exp), ["stock_futures", "stock_futures · sweep_range"])
        sweep = exp["stock_futures · sweep_range"]
        self.assertEqual((sweep["run_id"], sweep["shortlisted"]["n"], sweep["shortlisted"]["avg_r"], sweep["bps_per_side"]), (run, 100, -0.11, 4.0))
        got = live_vs_backtest(live, exp)
        self.assertEqual((got["stock_futures · sweep_range"]["live"]["n"], got["stock_futures"]["live"]["n"]), (12, 1))
        self.assertEqual(got["stock_futures · sweep_range"]["verdict"], "below")

    def test_prompt_tells_the_ai_which_figure_to_judge(self):
        from backend.journal.postmortem import _prompt
        store("sweep_proxy", SWEEP)
        text = _prompt({"week_start": date.today().isoformat()}, [])
        self.assertIn("Judge a backtest only on its after_costs result", text)
        self.assertIn("Backtest results quoted in reviews built before 2026-12-28 were before costs", text)
        self.assertIn('"avg_r": -0.11', text)


if __name__ == "__main__":
    unittest.main()
