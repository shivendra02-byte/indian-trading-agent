"""1H stock futures (18 Dec 2026): relative-strength filter, 4-bar early exit, and the
"picked vs every signal" backtest table."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from tests._support import IsolatedStateTestCase


def _bars(closes, start_hour=10, day="2026-12-01", spread=0.3):
    out = []
    for i, c in enumerate(closes):
        h = start_hour + i
        out.append({"ts": f"{day}T{h:02d}:15:00", "open": c, "high": c + spread, "low": c - spread, "close": c,
                    "volume": 1000})
    return out


def _daily(closes, first_day=1):
    from datetime import date, timedelta
    d0 = date(2026, 6, 1)
    return [{"ts": (d0 + timedelta(days=i)).isoformat() + "T00:00:00", "open": c, "high": c, "low": c, "close": c,
             "volume": 1} for i, c in enumerate(closes)]


RULE = {"mode": "breakeven_trail", "breakeven_at_r": 1.0, "breakeven_lock_r": 0.0, "trail_start_r": 1.0,
        "trail_atr": 1.5, "early_exit_bars": 4, "early_exit_min_r": 0.5}


class EarlyExitSimulationTests(unittest.TestCase):
    def sim(self, closes, rule=RULE):
        from backend.journal.simulate import simulate
        bars = _bars(closes)
        return simulate(direction="long", entry=100.0, stop=98.0, target=106.0, atr=1.0, bars=bars,
                        fill_until=bars[1]["ts"], time_stop_date="2026-12-31", exit_rule=rule)

    def test_closes_at_the_fourth_bar_when_never_half_r(self):
        out = self.sim([100.0, 100.2, 99.9, 100.3, 100.1, 105.0, 106.5])
        self.assertEqual(out["exit_reason"], "early_exit")
        self.assertEqual(out["exit_ts"], "2026-12-01T13:15:00")    # fill bar = bar 1, so bar 4 ends 13:15
        self.assertAlmostEqual(out["exit_price"], 100.3)
        self.assertEqual(out["no_early_exit"]["exit_reason"], "target")   # the same trade without it

    def test_a_trade_that_reached_half_r_is_not_closed_early(self):
        out = self.sim([100.0, 101.0, 100.2, 100.1, 100.0, 103.0, 106.5])  # high 101.3 = +0.65R in bar 2
        self.assertNotEqual(out["exit_reason"], "early_exit")

    def test_rules_without_it_are_unchanged(self):
        rule = {k: v for k, v in RULE.items() if not k.startswith("early_")}
        out = self.sim([100.0, 100.2, 99.9, 100.3, 100.1, 105.0, 106.5], rule)
        self.assertEqual(out["exit_reason"], "target")
        self.assertNotIn("no_early_exit", out)

    def test_works_on_a_fixed_exit_too(self):
        out = self.sim([100.0, 100.2, 99.9, 100.3, 100.1, 105.0, 106.5],
                       {"mode": "fixed", "early_exit_bars": 4, "early_exit_min_r": 0.5})
        self.assertEqual(out["exit_reason"], "early_exit")

    def test_config_validation(self):
        from backend.decision.config import ExitCfg
        with self.assertRaises(ValueError):
            ExitCfg(mode="fixed", early_exit_min_r=0.5)
        self.assertNotIn("early_exit_bars", ExitCfg(mode="fixed").model_dump())


class RelativeStrengthTests(unittest.TestCase):
    def test_excess_return_and_rank(self):
        from backend.signals import rel_strength as rs
        bench = _daily([100.0] * 70 + [110.0])                 # NIFTY +10% over the window
        strong = _daily([100.0] * 70 + [130.0])                # +30% → +20 points
        weak = _daily([100.0] * 70 + [95.0])                   # -5% → -15 points
        self.assertAlmostEqual(rs.excess_return(strong, bench, 63), 20.0)
        self.assertAlmostEqual(rs.excess_return(weak, bench, 63), -15.0)
        self.assertIsNone(rs.excess_return(strong[:30], bench, 63))
        ranks = rs.rank({"S": 20.0, "W": -15.0, "M": 1.0, "X": None})
        self.assertEqual((ranks["S"]["strong"], ranks["S"]["weak"], ranks["S"]["of"]), (1, 3, 3))
        self.assertEqual(ranks["W"]["weak"], 1)
        self.assertNotIn("X", ranks)

    def test_stale_stock_has_no_rank(self):
        from backend.signals import rel_strength as rs
        bench = _daily([100.0] * 80)
        self.assertIsNone(rs.excess_return(_daily([100.0] * 70), bench, 63))   # ends 10 days before NIFTY

    def test_apply_marks_trend_setups_not_valid_but_tracked(self):
        from backend.signals import rel_strength as rs
        cfg = rs.settings({"relative_strength_filter": {"enabled": True, "top_n": 2, "bottom_n": 2}})
        info = {"excess_pct": 3.0, "strong": 5, "weak": 6, "of": 10}
        cands = [{"setup": "pullback", "direction": "long", "valid": True, "trackable": True},
                 {"setup": "breakout", "direction": "short", "valid": True, "trackable": True},
                 {"setup": "range_reversal", "direction": "long", "valid": True, "trackable": True},
                 {"setup": "pullback", "direction": "long", "valid": False, "trackable": False}]
        self.assertEqual(rs.apply(cands, info, cfg), 2)
        self.assertFalse(cands[0]["valid"])
        self.assertTrue(cands[0]["trackable"])
        self.assertIn("not among the 2 strongest", cands[0]["reject_reason"])
        self.assertIn("not among the 2 weakest", cands[1]["reject_reason"])
        self.assertTrue(cands[2]["valid"])                     # range reversal is not filtered
        self.assertEqual(cands[0]["rs_rank"]["strong"], 5)

    def test_passes_and_edge(self):
        from backend.signals import rel_strength as rs
        cfg = rs.settings({"relative_strength_filter": {"enabled": True, "top_n": 20, "bottom_n": 20}})
        self.assertIsNone(rs.check("long", {"excess_pct": 4.0, "strong": 3, "weak": 150, "of": 152}, cfg))
        self.assertIn("not beating", rs.check("long", {"excess_pct": -1.0, "strong": 3, "weak": 150, "of": 152}, cfg))
        self.assertIsNone(rs.check("short", {"excess_pct": -6.0, "strong": 150, "weak": 3, "of": 152}, cfg))
        self.assertIn("no rank", rs.check("short", None, cfg))

    def test_off_does_nothing(self):
        from backend.signals import rel_strength as rs
        cands = [{"setup": "pullback", "direction": "long", "valid": True, "trackable": True}]
        self.assertEqual(rs.apply(cands, None, rs.settings({})), 0)
        self.assertTrue(cands[0]["valid"])


class LiveScanRanksTests(unittest.TestCase):
    def test_ranks_use_completed_sessions_only(self):
        from datetime import datetime
        from backend.signals import fno, rel_strength as rs
        bench = _daily([100.0] * 70 + [100.0])
        today = bench[-1]["ts"][:10]
        series = {1: _daily([100.0] * 70 + [120.0]), 2: _daily([100.0] * 70 + [90.0])}
        instruments = [{"segment": "stock_futures", "symbol": "A", "spot": {"instrument_token": 1}},
                       {"segment": "stock_futures", "symbol": "B", "spot": {"instrument_token": 2}},
                       {"segment": "index_futures", "symbol": "NIFTY", "spot": {"instrument_token": 3}}]
        with mock.patch.object(fno, "get_candles", side_effect=lambda tok, iv, limit: series[tok]), \
                mock.patch.object(fno, "_now", return_value=datetime.fromisoformat(today + "T11:20:00")):
            ranks = fno.stock_rs_ranks(instruments, bench, rs.settings({"relative_strength_filter": {"enabled": True}}))
        # today's bar (+20% / -10%) is left out: both flat against a flat NIFTY
        self.assertEqual(set(ranks), {"A", "B"})
        self.assertEqual(ranks["A"]["excess_pct"], 0.0)


class LiveRulesTests(unittest.TestCase):
    def test_live_stock_futures_have_both_and_others_do_not(self):
        from backend.decision.config import get_config, use_config
        from backend.signals import rel_strength as rs
        cfg = get_config()
        rule = cfg.exit_rule("stock_futures")
        self.assertEqual((rule["early_exit_bars"], rule["early_exit_min_r"]), (4, 0.5))
        self.assertNotIn("early_exit_bars", cfg.exit_rule("mcx"))
        self.assertNotIn("early_exit_bars", cfg.exit_rule("index_futures"))
        f = rs.settings(cfg.instrument("stock_futures").model_extra)
        self.assertTrue(f["enabled"])
        self.assertEqual((f["top_n"], f["bottom_n"], f["lookback_days"]), (20, 20, 63))
        with use_config(Path("config/experiments/futures_before_rs_early.yaml")):
            base = get_config()
            self.assertNotIn("early_exit_bars", base.exit_rule("stock_futures"))
            self.assertFalse(rs.settings(base.instrument("stock_futures").model_extra)["enabled"])


class BacktestSummaryTests(unittest.TestCase):
    def trade(self, **kw):
        t = {"symbol": "A", "signal_ts": "2026-03-02T10:15:00", "setup": "pullback", "direction": "short",
             "regime": "STRONG_DOWN", "score": 70, "decision": "passed", "entry": 100.0, "stop": 102.0,
             "target": 96.0, "status": "closed", "exit_reason": "target", "pnl_r": 1.0, "exit_ts": "2026-03-03T10:15:00"}
        t.update(kw)
        return t

    def test_selection_gap_rows(self):
        from backend.backtest.engine import selection_gap
        trades = [self.trade(shortlisted=True, pnl_r=-1.0), self.trade(pnl_r=2.0),
                  self.trade(decision="soft_rejected", reject_reason="regime does not permit (x)", pnl_r=1.5),
                  self.trade(decision="soft_rejected", signal_ts="2026-08-03T10:15:00",
                             reject_reason="relative strength: not among the 20 weakest vs NIFTY (rank 40 of 150)")]
        out = selection_gap(trades, "stock_futures_proxy", "2026-06-01")
        rows = out["rows"]
        self.assertIn("pullback short | shortlisted", rows)
        self.assertIn("pullback short | valid, not shortlisted", rows)
        self.assertTrue(any(k.startswith("pullback short | not valid: relative strength") for k in rows))
        self.assertEqual(rows["pullback short | shortlisted"]["before"]["n"], 1)
        self.assertLess(rows["pullback short | valid, not shortlisted"]["all"]["avg_r"], 2.0)   # after costs

    def test_early_and_rs_summaries(self):
        from backend.backtest.engine import early_exit_summary, relative_strength_summary
        trades = [self.trade(shortlisted=True, pnl_r=-0.2, no_early_pnl_r=-1.0, exit_reason="early_exit",
                             rs_rank={"strong": 140, "weak": 3}),
                  self.trade(pnl_r=1.0, no_early_pnl_r=1.0, decision="soft_rejected",
                             reject_reason="relative strength: not among the 20 weakest", rs_rank={"strong": 3, "weak": 140})]
        ee = early_exit_summary(trades, None)
        self.assertEqual(ee["shortlisted"]["all"], {"n": 1, "with_avg_r": -0.2, "without_avg_r": -1.0, "closed_early": 1})
        rs = relative_strength_summary(trades, None)
        self.assertEqual(rs["short | kept by the filter"]["all"]["n"], 1)
        self.assertEqual(rs["short | removed by the filter"]["all"]["n"], 1)


class AutoTuneTests(unittest.TestCase):
    def test_exit_versions_keep_or_drop_the_early_exit(self):
        from backend.autotune import spec as S
        live = {**RULE}
        self.assertNotIn("early_exit_bars", S.exit_rule({"exit.early_exit_bars": 0}, live))
        self.assertEqual(S.exit_rule({"exit.early_exit_bars": 6}, live)["early_exit_bars"], 6)
        step = S.exit_rule({"exit.step_atr": 0.5}, live)
        self.assertEqual((step["mode"], step["early_exit_bars"]), ("step_trail", 4))
        self.assertEqual(S.exit_rule({"exit.trail_atr": 2.0}, live)["early_exit_bars"], 4)
        self.assertNotIn("early_exit_bars", S.exit_rule({"exit.trail_atr": 2.0}, {**RULE, "early_exit_bars": None}))

    def test_versions_and_limits(self):
        from backend.autotune import spec as S
        keys = {v["key"] for v in S.STRATEGIES["stock_futures_1h"]["variants"]}
        self.assertTrue({"no_early_exit", "early_3", "early_6", "no_rs", "rs_top_40", "rs_126"} <= keys)
        self.assertEqual(S.part({"exit.early_exit_bars": 3}), "exit")
        self.assertEqual(S.part({"relative_strength_filter.top_n": 30}), "entry")
        self.assertEqual(S.check_change("stock_futures_1h", {"relative_strength_filter.top_n": 30.0}),
                         {"relative_strength_filter.top_n": 30})
        with self.assertRaises(ValueError):
            S.check_change("stock_futures_1h", {"relative_strength_filter.lookback_days": 50})
        self.assertIsNone(S.step_is_test_only("stock_futures_1h", {"relative_strength_filter.enabled": False}))
        self.assertEqual(S.overrides("stock_futures_1h", {"relative_strength_filter.top_n": 30}, RULE),
                         {"instruments.stock_futures.relative_strength_filter.top_n": 30})

    def test_the_version_applies_to_the_rules(self):
        from backend.autotune import runner
        from backend.decision.config import get_config
        from backend.signals import rel_strength as rs
        with runner.rules({"instruments.stock_futures.relative_strength_filter.top_n": 30}):
            self.assertEqual(rs.settings(get_config().instrument("stock_futures").model_extra)["top_n"], 30)


class EarlyExitAlertTests(IsolatedStateTestCase, unittest.TestCase):
    def rec(self, **kw):
        r = {"id": 7, "segment": "stock_futures", "symbol": "ABC", "direction": "long", "setup": "pullback",
             "decision": "approved", "extra": {"tradingsymbol": "ABC26DECFUT", "exit_rule": RULE}}
        r.update(kw)
        return r

    def test_sent_once_for_alerted_trades_only(self):
        from backend.journal import panel
        fields = {"exit_reason": "early_exit", "exit_price": 100.3, "pnl_r": 0.15, "mfe_r": 0.2}
        with mock.patch.object(panel, "_send", return_value="sent") as send:
            self.assertEqual(panel.early_exit_alert(self.rec(), fields), "sent")
            self.assertIsNone(panel.early_exit_alert(self.rec(), fields))          # once
            self.assertIsNone(panel.early_exit_alert(self.rec(id=8, decision="not_selected"), fields))
            self.assertIsNone(panel.early_exit_alert(self.rec(id=9), {**fields, "exit_reason": "stop"}))
            self.assertEqual(panel.early_exit_alert(self.rec(id=10, decision="not_selected", user_action="taken"),
                                                    fields), "sent")
        text = send.call_args_list[0][0][0]
        self.assertIn("no follow-through", text)
        self.assertIn("after 4 bars", text)

    def test_alert_wording_mentions_the_rule(self):
        from backend.journal import panel
        rec = {**self.rec(), "time_stop_date": "2026-12-24", "signal_date": "2026-12-18"}
        self.assertIn("end of bar 4", panel._exit_line(rec))


if __name__ == "__main__":
    unittest.main()
