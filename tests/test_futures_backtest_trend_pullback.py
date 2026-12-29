"""Stock/index futures backtests replay the trend pullback (shadow live) in its own book;
gap stops by setup; two futures experiment rule sets (7 Dec 2026)."""

import unittest
from datetime import date
from unittest import mock

from tests._support import OffDec29On
from tests.test_rule_backtests import EndToEndTests


def _row(setup, pnl, *, shadow=False, exit_reason="target", shortlisted=False):
    return {"pnl_r": pnl, "exit_ts": "2026-06-02", "signal_ts": "2026-06-01T10:15:00", "status": "closed",
            "decision": "passed", "setup": setup, "direction": "long", "regime": "STRONG_UP",
            "exit_reason": exit_reason, "soft_checks": {}, "trail_pnl_r": None, "shortlisted": shortlisted,
            **({"shadow_setup": True, "eligible": False, "book": f"{setup}:X"} if shadow else {})}


class SummaryTests(unittest.TestCase):
    def test_shadow_setup_is_only_in_its_group_and_the_setup_tables(self):
        from backend.backtest.engine import summarize
        rows = [_row("breakout", 2.0, shortlisted=True), _row("breakout", -1.0),
                _row("trend_pullback", 3.0, shadow=True), _row("trend_pullback", -1.5, shadow=True, exit_reason="gap_stop")]
        s = summarize(rows, "stock_futures_proxy", split_date="2026-03-01")
        self.assertEqual(s["groups"]["all_trackable"]["n"], 2)
        self.assertEqual(s["groups"]["passed_all_rules"]["n"], 2)
        self.assertEqual(s["groups"]["shadow_setups"]["n"], 2)
        self.assertEqual(s["by_setup"]["trend_pullback long"]["n"], 2)
        self.assertEqual(s["by_exit"].get("gap_stop"), None)            # live tables stay live
        self.assertEqual(s["gap_stops_by_setup"]["trend_pullback long"]["n"], 1)
        self.assertEqual(s["by_period"]["test"]["groups"]["all_trackable"]["n"], 2)
        self.assertEqual(s["by_period"]["test"]["by_setup"]["trend_pullback long"]["n"], 2)

    def test_no_shadow_group_without_shadow_trades(self):
        from backend.backtest.engine import summarize
        self.assertNotIn("shadow_setups", summarize([_row("breakout", 1.0)])["groups"])

    def test_shadow_setup_never_takes_a_shortlist_slot(self):
        from backend.backtest.engine import apply_position_books, mark_shortlist
        a = {**_row("breakout", 1.0), "symbol": "X", "score": 60}
        b = {**_row("trend_pullback", 1.0, shadow=True), "symbol": "X", "score": 95}
        mark_shortlist([a, b], 1)
        self.assertTrue(a.get("shortlisted"))
        self.assertFalse(b.get("shortlisted"))
        stacking = apply_position_books([a, b], 1)
        self.assertEqual(stacking["all_trackable"], 0)                  # own book: doesn't block the symbol
        self.assertTrue(a["shortlisted"])
        self.assertFalse(b["shortlisted"])


class ProxyReplaysTrendPullbackTests(OffDec29On, EndToEndTests):
    def test_futures_proxy_calls_the_trend_pullback_on_the_own_daily_regime(self):
        from backend.signals import mcx_trend
        real = mcx_trend.candidates
        calls = []

        def spy(*args, **kwargs):
            calls.append((args, kwargs))
            return real(*args, **kwargs)
        with mock.patch.object(mcx_trend, "candidates", side_effect=spy):
            summary, run = self._run("stock_futures_proxy", "current")
        self.assertEqual(run["status"], "done")
        self.assertTrue(calls)
        args, kwargs = calls[-1]
        self.assertEqual(kwargs["setup_name"], "trend_pullback")
        self.assertIn("regime", args[3])                                 # the stock's own daily regime
        for t in run["trades"]:
            if t["setup"] == "trend_pullback":
                self.assertTrue(t["shadow_setup"])
                self.assertFalse(t.get("shortlisted"))

    def test_rule_set_without_the_block_does_not_replay_it(self):
        from backend.signals import mcx_trend
        with mock.patch.object(mcx_trend, "candidates", return_value=[]) as m:
            self._run("stock_futures_proxy", "v1_baseline")
        m.assert_not_called()

    # the parent's own end-to-end tests are already run from test_rule_backtests
    test_futures_proxy_runs_both_rule_sets_without_look_ahead = None
    test_routes = None
    test_index_futures_without_volume = None
    test_index_futures_with_sideways_mean_reversion_and_managed_exit = None
    test_cash_swing_uses_daily_bars_before_hourly_history = None
    test_daily_only_models_every_entry_on_daily_bars = None
    test_cup_handle_backtest_finds_the_breakout = None
    test_cash_swing_runs = None


class ExperimentRuleSetTests(unittest.TestCase):
    def test_soft_checks_and_no_range_short(self):
        from backend.decision.config import available_rule_sets, get_config, use_config
        sets = available_rule_sets()
        with use_config(sets["futures_soft_checks"]):
            c = get_config()
            self.assertFalse(c.instrument("stock_futures").model_extra["shortlist_requires_permission"])
            self.assertFalse(c.instrument("index_futures").model_extra["shortlist_requires_permission"])
            self.assertFalse(c.strategies["breakout"].model_extra["volume_hard"])
            self.assertTrue(c.instrument("cash_swing").model_extra["shortlist_requires_permission"])
        with use_config(sets["futures_no_range_short"]):
            c = get_config()
            for seg in ("stock_futures", "index_futures"):
                blocks = c.instrument(seg).model_extra["blocked_setups"]
                self.assertIn("range_reversal", [b["setup"] for b in blocks])
        live = get_config()
        self.assertTrue(live.instrument("stock_futures").model_extra["shortlist_requires_permission"])
        self.assertNotIn("range_reversal", [b["setup"] for b in live.instrument("stock_futures").model_extra["blocked_setups"]])


if __name__ == "__main__":
    unittest.main()
