"""Auto-Tune (17 Dec 2026): the stepped stop, changes that never touch open trades, the checks, the AI
limits, shadow and the pull request. The runner tests use the real backtesters on synthetic bars."""

from __future__ import annotations

import base64
import json
import math
import os
import random
import tempfile
import unittest
import urllib.error
from xml.sax.saxutils import escape
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from backend import tuned
from backend.autotune import checks, engine, promote, runner, shift, spec as S, walk
from backend.decision import config as dconf
from tests._support import IsolatedStateTestCase


def bar(ts, o, h, l, c, **kw):  # noqa: E741
    return {"ts": ts, "open": o, "high": h, "low": l, "close": c, **kw}


def row(day, r, symbol="GOLDM", first=True):
    return {"symbol": symbol, "setup": "x", "direction": "long", "date": day, "exit_date": day, "pnl_r": r, "first": first}


class StepStopTests(unittest.TestCase):
    def sim(self, closes, rule, direction="long"):
        from backend.journal.simulate import simulate
        s = 1 if direction == "long" else -1
        bars = [bar("2026-12-01T09:00:00", 100, 100.2, 99.8, 100)]
        prev = 100
        for i, c in enumerate(closes, 1):
            bars.append(bar(f"2026-12-01T{9 + i:02d}:00:00", prev, max(prev, c) + .05, min(prev, c) - .05, c))
            prev = c
        return simulate(direction=direction, entry=100, stop=100 - s * 3, target=100 + s * 50, atr=2.0, bars=bars,
                        fill_until="2026-12-01T10:00:00", time_stop_date="2026-12-31", exit_rule=rule)

    def test_shifts_half_an_atr_for_every_half_atr(self):
        rule = {"mode": "step_trail", "step_atr": 0.5}        # ATR 2 → the stop (97) moves 1 for every 1 point
        self.assertEqual(self.sim([100.9], rule)["trail_stop"], 97)        # step not complete
        self.assertEqual(self.sim([101.0], rule)["trail_stop"], 98)
        self.assertEqual(self.sim([103.7], rule)["trail_stop"], 100)       # three full steps
        self.assertEqual(self.sim([103.7, 102.5], rule)["trail_stop"], 100)   # never moves back

    def test_short_side_and_exit(self):
        rule = {"mode": "step_trail", "step_atr": 0.5}
        self.assertEqual(self.sim([97.9], rule, "short")["trail_stop"], 101)
        out = self.sim([104.1, 100.5], rule)                                # stop at 101 after four steps
        self.assertEqual((out["exit_reason"], out["exit_price"], out["pnl_r"]), ("trail_stop", 101, round(1 / 3, 3)))

    def test_never_placed_beyond_the_market(self):
        out = self.sim([106, 103.5], {"mode": "step_trail", "step_atr": 0.5, "step_move_atr": 1.5})
        self.assertEqual(out["status"], "open")                             # 97 + 6 × 3 = 115 is above the price
        self.assertEqual(out["trail_stop"], 97)

    def test_config_needs_a_step(self):
        with self.assertRaises(ValueError):
            dconf.ExitCfg(mode="step_trail")

    def test_trend_and_momentum_books_step(self):
        from backend.momentum.rules import follow
        from backend.research.trend import _next_stop
        t = {"direction": "long", "stop": 90.0, "entry_price": 100.0, "_best": 100.0, "_risk_pts": 10.0}
        self.assertEqual(_next_stop(t, 102.2, 5, 2.0, 90.0, {"step_atr": 0.5}), 92.0)
        self.assertEqual(_next_stop(t, 101.0, 5, 2.0, 92.0, {"step_atr": 0.5}), 92.0)
        self.assertEqual(_next_stop(t, 101.0, 5, 2.0, 90.0, {}), 91.0)      # the paper's trail, unchanged
        pos = {"side": "long", "entry": 100, "stop": 96, "initial_stop": 96, "best": 100, "atr": 2, "last_ts": None}
        out = follow(pos, [bar("a", 100, 103.2, 99.9, 103)], {"trail_atr": 3.0, "step_atr": 0.5, "step_move_atr": 0.5})
        self.assertEqual(out["stop"], 99)


class TunedFileTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.file = Path(self.home.name) / "tuned.yaml"
        patcher = mock.patch.dict(os.environ, {"TRADINGAGENTS_TUNED_CONFIG": str(self.file)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self, text):
        self.file.write_text(text)
        stamp = self.file.stat().st_mtime + random.random() + 1
        os.utime(self.file, (stamp, stamp))

    def test_no_file_changes_nothing(self):
        raw = dconf.DEFAULT_PATH.read_bytes()
        import hashlib
        self.assertTrue(dconf.get_config().rule_version.endswith(hashlib.sha256(raw).hexdigest()[:8]))

    def test_approved_change_is_applied_and_versioned(self):
        before = dconf.get_config().rule_version
        self.write("decision_engine:\n- {id: t1, strategy: mcx_1h, set: {instruments.mcx.exit_management: "
                   "{mode: step_trail, step_atr: 0.5, step_move_atr: 0.5}}}\n")
        self.assertEqual(dconf.exit_rule_for("mcx")["mode"], "step_trail")
        self.assertEqual(dconf.exit_rule_for("stock_futures")["mode"], "breakeven_trail")
        self.assertNotEqual(dconf.get_config().rule_version, before)

    def test_a_shared_yaml_block_changes_in_one_book_only(self):
        self.write("decision_engine:\n- {id: t1, set: {instruments.mcx.liquidity_sweep.target_r: 3.5}}\n")
        cfg = dconf.get_config()
        self.assertEqual(cfg.instrument("mcx").model_extra["liquidity_sweep"]["target_r"], 3.5)
        self.assertNotEqual(cfg.instrument("stock_futures").model_extra["liquidity_sweep"]["target_r"], 3.5)

    def test_typo_is_refused(self):
        with self.assertRaises(KeyError):
            tuned.apply({"a": {"b": 1}}, {"a.c.d": 1})

    def test_research_change_keeps_open_trades_on_the_old_rules(self):
        from backend.research import config as rcfg, trend
        self.assertEqual(len(rcfg.versions("trend_ewma")), 1)
        self.write("research:\n- {id: t9, strategy: trend_ewma, set: {step_atr: 0.5}}\n")
        vs = rcfg.versions("trend_ewma")
        tomorrow = (date.today() + timedelta(days=1)).isoformat()
        self.assertEqual([v[0] for v in vs], [None, tomorrow])
        self.assertNotIn("step_atr", vs[0][1])
        self.assertEqual(rcfg.strategy("trend_ewma")["step_atr"], 0.5)
        calls = []

        def fake(key, p, start=None, end=None, bars_for=None, symbols=None):
            calls.append((p.get("step_atr"), start, end))
            if p.get("step_atr"):
                return [{"symbol": "GOLDM", "entry_date": tomorrow, "status": "open", "exit_date": None},
                        {"symbol": "SILVERM", "entry_date": tomorrow, "status": "open", "exit_date": None}], {}
            return [{"symbol": "GOLDM", "entry_date": "2026-01-05", "status": "open", "exit_date": None, "old": 1}], {}
        with mock.patch.object(trend, "run_trades", side_effect=fake):
            rows, _ = trend.run_versions("trend_ewma", None, None)
        self.assertEqual(calls, [(None, None, date.today().isoformat()), (0.5, tomorrow, None)])
        self.assertEqual([(r["symbol"], r.get("old")) for r in rows], [("GOLDM", 1), ("SILVERM", None)])


class OpenTradesKeepTheirRuleTests(IsolatedStateTestCase, unittest.TestCase):
    def test_journal_trade_keeps_the_rule_it_started_with(self):
        from backend.journal import store, tracker
        old = dconf.exit_rule_for("mcx")
        store.add_records([{"segment": "mcx", "symbol": "GOLDM", "instrument_token": 1, "exchange": "MCX",
                            "signal_date": "2026-12-01", "signal_ts": "2026-12-01T10:00:00", "setup": "breakout",
                            "direction": "long", "entry": 100, "stop": 97, "target": 150, "atr": 2, "decision": "shortlisted",
                            "entry_date": "2026-12-01", "fill_until": "2026-12-01T13:00:00", "time_stop_date": "2026-12-04"}])
        rec = store.list_records()[0]
        self.assertEqual(rec["extra"]["exit_rule"], old)
        bars = [bar("2026-12-01T11:00:00", 100, 101, 99.5, 100.5, eod=False)]
        with mock.patch.object(tracker, "hourly_bars", return_value=(bars, None)), \
                mock.patch.object(tracker, "exit_rule_for", return_value={"mode": "fixed"}), \
                mock.patch.object(tracker, "simulate", wraps=tracker.simulate) as sim:
            tracker.track_record(rec)
        self.assertEqual(sim.call_args.kwargs["exit_rule"], old)

    def test_older_open_trade_gets_todays_rule_once(self):
        from backend.db import get_db
        from backend.journal import store, tracker
        store.add_records([{"segment": "mcx", "symbol": "GOLDM", "instrument_token": 1, "exchange": "MCX",
                            "signal_date": "2026-12-01", "setup": "breakout", "direction": "long", "entry": 100, "stop": 97,
                            "target": 150, "decision": "shortlisted", "entry_date": "2026-12-01",
                            "fill_until": "2026-12-01T13:00:00", "time_stop_date": "2026-12-04"}])
        with get_db() as conn:
            conn.execute("UPDATE trade_journal SET extra = '{\"lots\": 1}', track_status = 'open'")
        with mock.patch.object(tracker, "track_record", return_value={}), \
                mock.patch("backend.retire.close_retired_journal", return_value=0):
            tracker.track_open_records()
        extra = store.list_records()[0]["extra"]
        self.assertEqual((extra["lots"], extra["exit_rule"]["mode"]), (1, "breakeven_trail"))

    def test_open_spread_keeps_its_take_profit(self):
        from backend.options import spreads
        sp = {"strategy": "bull_put", "credit": 20.0, "width": 200, "exit_rule": json.dumps({"take_profit_pct": 50, "stop_multiple": 1.5})}
        now = {**spreads.settings(), "take_profit_pct": 40, "stop_multiple": 3.0}
        self.assertIsNone(spreads.exit_check(sp, 11.5, "2026-12-01", "2026-12-09", spreads.exit_cfg(sp, now)))
        self.assertEqual(spreads.exit_check(sp, 11.5, "2026-12-01", "2026-12-09", now), "take_profit")
        self.assertEqual(spreads.exit_check(sp, 31, "2026-12-01", "2026-12-09", spreads.exit_cfg(sp, now)), "stop")


LIMITS = {"min_test_trades": 10, "min_train_trades": 5, "min_test_avg_r": 0.0}


def trades(train, test, n=12):
    out = []
    for i in range(n):
        s = ("GOLDM", "SILVERM")[i % 2]
        out += [row(f"2022-01-{i + 1:02d}", train, s), row(f"202{3 + i % 3}-02-{i + 1:02d}", test, s)]
    return out


class CheckTests(unittest.TestCase):
    def version(self, key, rows, **kw):
        return {"key": key, "label": key, "change": {"a": key}, "result": checks.result(rows, "2023-01-01"), **kw}

    def test_choice_uses_only_the_early_trades(self):
        base = checks.result(trades(.1, .1), "2023-01-01")
        early, late = self.version("early", trades(.3, -.5)), self.version("late", trades(.2, 9))
        best = checks.pick([early, late], base, 5)
        self.assertEqual(best["key"], "early")                  # although "late" did far better afterwards
        self.assertFalse(all(c["ok"] for c in checks.judge(best, [early, late], base, LIMITS)))

    def test_one_instrument_cannot_carry_a_version(self):
        rows = [row(f"2022-01-{i + 1:02d}", .5) for i in range(10)]
        rows += [row(f"2023-01-{i + 1:02d}", 3 if i % 2 else -1, "SILVERM" if i % 2 else "CRUDEOILM") for i in range(20)]
        v = self.version("v", rows)
        out = {c["check"]: c["ok"] for c in checks.judge(v, [v], checks.result(trades(.1, .1), "2023-01-01"), LIMITS)}
        self.assertFalse(out["Still positive without its best instrument"])
        self.assertTrue(out["Makes money on later trades, after costs"])

    def test_add_ons_do_not_count(self):
        rows = trades(.1, .1) + [row("2023-05-01", 50, first=False)]
        res = checks.result(rows, "2023-01-01")
        self.assertEqual(res["test"]["avg_r"], .1)
        self.assertGreater(res["all"]["total_r"], 50)

    def test_neighbour_must_agree(self):
        base = checks.result(trades(.1, .1), "2023-01-01")
        v, nb = self.version("v", trades(.3, .3), neighbour="nb"), self.version("nb", trades(.2, .05))
        self.assertFalse(checks.judge(v, [v, nb], base, LIMITS)[-1]["ok"])
        nb = self.version("nb", trades(.2, .2))
        self.assertTrue(all(c["ok"] for c in checks.judge(v, [v, nb], base, LIMITS)))


class WalkForwardTests(unittest.TestCase):
    LIMITS = {"min_periods": 3, "min_trades": 20, "min_train_trades": 20}
    MONTHS = {"train_months": 12, "test_months": 12}
    NAMES = {"": "Live rules", "a": "A", "b": "B"}

    def year(self, y, r, n=24):
        return [row(f"{y}-{i % 12 + 1:02d}-{i // 12 + 1:02d}", r) for i in range(n)]

    def run_it(self, rows, end=date(2025, 12, 31)):
        return walk.walk(rows, self.NAMES, date(2022, 1, 1), end, self.MONTHS, self.LIMITS)

    def test_each_round_knows_only_the_past(self):
        # A is best until 2023, B from 2024: a round can only follow one year late
        live = [t for y in range(2022, 2026) for t in self.year(y, .1)]
        a = self.year(2022, .5) + self.year(2023, .5) + self.year(2024, -1) + self.year(2025, -1)
        b = self.year(2022, 0) + self.year(2023, 0) + self.year(2024, 3) + self.year(2025, .4)
        w = self.run_it({"": live, "a": a, "b": b})
        self.assertEqual([(r["from"][:4], r["pick"], r["tuned"]["avg_r"]) for r in w["rounds"]],
                         [("2023", "a", .5), ("2024", "a", -1.0), ("2025", "b", .4)])
        self.assertEqual((w["tuned"]["trades"], w["live"]["trades"], w["better"], w["won"]), (72, 72, 2, False))
        later = {"": live, "a": a, "b": b[:72] + self.year(2025, 99)}          # changing a test year moves no choice
        self.assertEqual([r["pick"] for r in self.run_it(later)["rounds"]], ["a", "a", "b"])

    def test_a_trade_still_open_at_the_boundary_is_not_used_to_choose(self):
        live = [t for y in range(2022, 2026) for t in self.year(y, .1)]
        a = [{**t, "exit_date": "2023-01-05"} if t["date"] >= "2022-12" else t for t in self.year(2022, 0)]
        a[11]["pnl_r"] = 50                                                     # the big win closes in the test year
        w = self.run_it({"": live, "a": a + self.year(2023, 0) + self.year(2024, 0) + self.year(2025, 0)})
        self.assertEqual(w["rounds"][0]["pick"], "")

    def test_keeps_the_live_rules_when_nothing_is_better(self):
        live = [t for y in range(2022, 2026) for t in self.year(y, .1)]
        w = self.run_it({"": live, "a": [{**t, "pnl_r": 0} for t in live]})
        self.assertEqual(({r["pick"] for r in w["rounds"]}, w["tuned"], w["won"]), ({""}, w["live"], False))
        self.assertIn("stayed the choice", w["text"])

    def test_only_a_gap_beyond_luck_counts_as_beating_the_live_rules(self):
        rnd = random.Random(4)
        live = [{**t, "pnl_r": rnd.gauss(.1, 1.2)} for y in range(2022, 2026) for t in self.year(y, 0)]
        noisy = [{**t, "pnl_r": t["pnl_r"] + .05 + (1 if i % 2 else -1)} for i, t in enumerate(live)]
        w = self.run_it({"": live, "a": noisy})
        self.assertEqual((w["better"], w["won"]), (3, False))
        self.assertIn("small enough to be luck", w["text"])
        w = self.run_it({"": live, "a": [{**t, "pnl_r": t["pnl_r"] + .3} for t in live]})
        self.assertTrue(w["won"])
        wins = 0
        for seed in range(800):                                                 # no version has an edge
            rnd = random.Random(seed)
            wins += self.run_it({k: [{**t, "pnl_r": rnd.gauss(.1, 1.2)} for t in live] for k in self.NAMES})["won"]
        self.assertLess(wins / 800, .06)

    def test_not_enough_history(self):
        live = [t for y in range(2022, 2025) for t in self.year(y, .1)]
        w = self.run_it({"": live}, date(2025, 6, 30))                          # half of 2025: not a period yet
        self.assertEqual((w["enough"], w["rounds"]), (False, []))
        self.assertIn("2 of 3 test periods", w["text"])
        w = self.run_it({"": live + self.year(2025, .1, 5)})
        self.assertIn("1 more had under 20 trades", w["text"])
        self.assertFalse(self.run_it({"": []})["enough"])

    def test_periods(self):
        p = walk.periods(date(2018, 2, 9), date(2026, 12, 16), 36, 24)
        self.assertEqual([(a.isoformat(), b.isoformat()) for a, b in p],
                         [("2021-02-01", "2023-01-31"), ("2023-02-01", "2025-01-31"), ("2025-02-01", "2026-12-16")])


class WalkViewTests(unittest.TestCase):
    """Fold visualizer, parameter shift table, illusion vs reality."""
    year, run_it = WalkForwardTests.year, WalkForwardTests.run_it
    LIMITS, MONTHS, NAMES = WalkForwardTests.LIMITS, WalkForwardTests.MONTHS, WalkForwardTests.NAMES

    def test_illusion_compares_with_the_live_rules_on_the_same_rounds(self):
        # A looked 0.5R better in 2022, then made nothing; the live rules made 0.1R throughout
        live = [t for y in range(2022, 2026) for t in self.year(y, .1)]
        w = self.run_it({"": live, "a": self.year(2022, .6) + self.year(2023, 0) + self.year(2024, 0) + self.year(2025, 0)})
        x = w["illusion"]
        self.assertEqual([r["past"]["avg_r"] for r in w["rounds"]], [.6, .3, .2])
        self.assertEqual((x["before"], x["after"], x["live_before"], x["live_after"]), (.367, 0, .1, .1))
        self.assertEqual((x["promised"], x["delivered"]), (.267, -.1))
        same = self.run_it({"": live, "a": [{**t, "pnl_r": 0} for t in live]})["illusion"]
        self.assertEqual((same["promised"], same["delivered"]), (0, 0))        # live rules kept: no illusion

    def test_timeline_shows_what_is_still_missing(self):
        live = self.year(2022, .1) + self.year(2023, .1) + self.year(2024, .1, 5)
        w = self.run_it({"": live}, date(2025, 3, 31))
        self.assertFalse(w["enough"])
        self.assertEqual([(f["from"], f["to"], f["status"]) for f in w["folds"]],
                         [("2023-01-01", "2023-12-31", "counted"), ("2024-01-01", "2024-12-31", "few"),
                          ("2025-01-01", "2025-12-31", "coming"), ("2026-01-01", "2026-12-31", "coming")])
        self.assertEqual(w["began"], "2022-01-01")

    def test_shift_table(self):
        rows = {r["setting"]: r for r in shift.table("trend_ewma", [
            {}, {"target_r": 4.0}, {"skip": [{"symbol": "NIFTY"}, {"direction": "short"}]},
            {"step_atr": .5, "step_move_atr": .75}, {"target_r": None}])}
        self.assertEqual((rows["Target"]["live"], [c["value"] for c in rows["Target"]["rounds"]]),
                         ("3R", ["3R", "4R", "3R", "3R", "none"]))
        self.assertEqual([c["changed"] for c in rows["Target"]["rounds"]], [False, True, False, False, True])
        self.assertEqual(rows["Left out"]["rounds"][2]["value"], "NIFTY; shorts")
        self.assertEqual(rows["Stop shifts in steps"]["rounds"][3], {"value": "0.75 ATR for every 0.5 ATR", "changed": True})
        self.assertEqual(shift.table("trend_ewma", [{}, {}]), [])

    def test_a_stepped_stop_replaces_the_trail(self):
        rows = {r["setting"]: r for r in shift.table("mcx_1h", [{"exit.trail_atr": 2.0}, {"exit.step_atr": 1.0}])}
        self.assertEqual([rows["Trailing distance"]["live"], *[c["value"] for c in rows["Trailing distance"]["rounds"]]],
                         ["1.5 ATR", "2 ATR", "not used"])

    def test_every_fixed_version_reads_as_a_change_from_live(self):
        for key, s in S.STRATEGIES.items():
            for v in s["variants"]:
                for n in v["set"]:
                    self.assertTrue(n in shift.NAMES or n.endswith(("step_atr", "step_move_atr")), (key, n))
                rows = shift.table(key, [v["set"]])
                self.assertTrue(any(r["rounds"][0]["changed"] for r in rows), (key, v["key"], rows))


class DroppedStrategiesTests(unittest.TestCase):
    def test_the_list_and_credit_versions_around_12(self):
        self.assertEqual(sum(S.group_of(k) == "live" for k in S.STRATEGIES), 13)     # the book strategies have their own page
        self.assertNotIn("sweep_trend", S.STRATEGIES)
        self.assertNotIn("pullback_wide", S.STRATEGIES)
        credit = {v["key"]: v["set"]["min_credit_ratio_single"] for v in S.STRATEGIES["trend_spreads"]["variants"]
                  if "min_credit_ratio_single" in v["set"]}
        self.assertEqual(credit, {"credit_10": 0.10, "credit_11": 0.11, "credit_15": 0.15})


class SpecTests(unittest.TestCase):
    def test_every_fixed_change_is_a_valid_rule_set(self):
        import yaml
        raw = yaml.safe_load(dconf.DEFAULT_PATH.read_text())
        live = dconf.exit_rule_for("mcx")
        for key, s in S.STRATEGIES.items():
            keys = [v["key"] for v in s["variants"]]
            for v in s["variants"]:
                self.assertTrue(v.get("neighbour") is None or v["neighbour"] in keys, (key, v))
                if s["kind"] not in ("trend", "books"):         # books: tests/test_books.py
                    out = tuned.apply(raw, {**{f"{s['block']}.{k}": x for k, x in (s.get("base") or {}).items()},
                                            **S.overrides(key, v["set"], live)})
                    self.assertNotEqual(out, raw, (key, v["key"]))
                    dconf.DecisionConfig.model_validate(out)
        self.assertTrue(set(engine.config()["strategies"]) <= set(S.STRATEGIES))   # 21 Dec: live books only
        self.assertEqual(engine.active_strategies(), ["tsmom_metals", "trend_ewma", "option_spreads", "trend_spreads",
                                                         "sweep_range", "mcx_breakout", "donchian_squeeze", "donchian_1h"])

    def test_ai_can_only_change_listed_settings_inside_their_limits(self):
        self.assertEqual(S.check_change("mcx_1h", {"exit.step_atr": 0.4}), {"exit.step_atr": 0.4})
        for bad in ({"global.risk.risk_per_trade_pct": 5}, {"exit.step_atr": 9}, {"exit.step_atr": True}, {}, "x",
                    {"exit.step_atr": float("nan")}, {"exit.step_move_atr": 0.5}):
            with self.assertRaises(ValueError):
                S.check_change("mcx_1h", bad)


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    """The whole run with a stand-in backtester."""

    def run_it(self, good="step_050", llm=None, keys=("trend_ewma",)):
        engine.ensure_tables()
        from backend.db import get_db
        with get_db() as conn:
            rid = conn.execute("INSERT INTO autotune_runs (status, results) VALUES ('running', '{}')").lastrowid
        change = {v["key"]: v["set"] for v in S.STRATEGIES["trend_ewma"]["variants"]}
        self.calls = []

        def fake(key, changes, start, end, progress):
            self.calls.append((key, changes))
            out = []
            for ch in changes:
                strong = ch == change.get(good)
                near = bool(ch.get("step_atr"))
                out.append(trades(.5 if strong else .3 if near else .1, .4 if strong else .3 if near else .1, 28))
            return out
        engine.execute(rid, list(keys), llm is not None, date(2026, 12, 16), fake, llm)
        return rid, engine.get_run(rid)

    def test_passing_version_goes_to_shadow_then_pull_request(self):
        rid, run = self.run_it()
        v = run["results"]["trend_ewma"]["verdict"]
        self.assertEqual((run["status"], v["passed"], v["version"]), ("done", False, "step_050"))   # 28 < 50 later trades
        cfg = engine.config()
        cfg["checks"]["min_test_trades"] = 20
        with mock.patch.object(engine, "config", return_value=cfg):
            rid, run = self.run_it()
        self.assertTrue(run["results"]["trend_ewma"]["verdict"]["passed"], run["results"]["trend_ewma"]["verdict"])
        cid = promote.approve_shadow(rid, "trend_ewma")
        with self.assertRaises(ValueError):
            promote.approve_shadow(rid, "trend_ewma")               # one at a time
        with self.assertRaisesRegex(ValueError, "0 of 5 shadow trades"):
            promote.make_live(cid)
        new = [row(f"2026-12-{i + 18}", .3) for i in range(6)]
        with mock.patch("backend.notifications.telegram.send_message") as send:
            c = promote.update(cid, lambda *a: [[row("2026-12-18", .1)], new])
            promote.update(cid, lambda *a: [[row("2026-12-18", .1)], new])
        self.assertTrue(promote.readiness(c)["ready"])
        send.assert_called_once()
        with self.assertRaisesRegex(ValueError, "token"):
            promote.make_live(cid)
        promote.save_token("test-token")
        seen = []

        def api(method, path, body=None):
            seen.append((method, path, body))
            if path.endswith("heads/main"):
                return {"object": {"sha": "abc"}}
            if method == "GET":
                raise urllib.error.HTTPError(path, 404, "x", {}, None)
            return {"html_url": "https://github.com/x/pull/1"}
        self.assertEqual(promote.make_live(cid, api), "https://github.com/x/pull/1")
        put = next(b for m, p, b in seen if m == "PUT")
        self.assertNotEqual(put["branch"], "main")
        data = tuned.parse(base64.b64decode(put["content"]).decode())
        self.assertEqual(data["research"][0]["set"], {"step_atr": 0.5, "step_move_atr": 0.5})
        self.assertEqual(promote.get(cid)["status"], "pull_request")

    def test_github_refusal_is_explained_and_nothing_changes(self):
        with mock.patch.object(promote, "readiness", return_value={"ready": True, "why": None, "needed": 5}), \
                mock.patch.object(promote, "token", return_value="t"), \
                mock.patch.object(promote, "get", return_value={"id": 1, "strategy": "trend_ewma", "label": "x", "change": {}}):
            def api(method, path, body=None):
                raise urllib.error.HTTPError(path, 403, "x", {}, None)
            with self.assertRaisesRegex(RuntimeError, "may not write"):
                promote.make_live(1, api)

    def test_ai_sees_only_the_early_results_and_is_checked(self):
        asked = []

        def llm(prompt):
            asked.append(prompt)
            return ('Here: {"review": {"earns": "gold", "loses": "crude", "weakest": "x"}, "ideas": [{"idea": "i", "why": "w"}],'
                    '"suggestions": [{"change": {"step_atr": 0.4}, "label": "0.4 step", "reason": "r"},'
                    '{"change": {"capital": 1}}, {"change": {"skip": [{"symbol": "TATA"}]}},'
                    '{"change": {"skip": [{"direction": "short"}]}}]}'), "model"
        _, run = self.run_it(llm=llm)
        results = asked[0].split("BACKTEST RESULTS")[1].split("SETTINGS YOU MAY")[0]
        self.assertNotIn("0.4,", results)                                                # the later average is 0.4
        self.assertNotIn('"test"', results)
        self.assertEqual(run["results"]["trend_ewma"]["groups"]["Year"][-1]["train"], {"trades": 0})
        for later in {g["name"] for g in run["results"]["trend_ewma"]["groups"]["Year"] if not g["train"]["trades"]}:
            self.assertNotIn(f'"{later}"', results)
        self.assertIn('"entry_buffer_atr": 1.0', asked[0])                               # the live settings are there
        self.assertEqual(run["ai"]["reviews"]["trend_ewma"]["ideas"], [{"idea": "i", "why": "w"}])
        self.assertEqual([s["change"] for s in run["ai"]["suggestions"]], [{"step_atr": 0.4}])
        self.assertEqual(len(run["ai"]["refused"]), 3)
        self.assertEqual(self.calls[-1], ("trend_ewma", [{"step_atr": 0.4}]))
        self.assertEqual(run["results"]["trend_ewma"]["versions"][-1]["source"], "ai")

    def test_ai_failure_never_stops_the_run(self):
        _, run = self.run_it(llm=lambda p: ("no json", "m"))
        self.assertEqual((run["status"], run["ai"]["suggestions"]), ("done", []))

    def test_each_strategy_gets_its_own_review(self):
        asked = []

        def llm(prompt):
            asked.append(prompt)
            if len(asked) == 1:
                raise OSError("down")
            return '{"review": {"earns": "a"}, "suggestions": [], "ideas": []}', "m"
        _, run = self.run_it(llm=llm, keys=("tsmom_metals", "trend_ewma"))
        self.assertEqual((len(asked), list(run["ai"]["reviews"])), (2, ["trend_ewma"]))
        self.assertIn("failed for 1 of 2", run["ai"]["status"])
        with mock.patch("backend.system_state.is_paused", return_value=True):
            _, run = self.run_it(llm=llm)
        self.assertEqual((len(asked), run["status"]), (2, "done"))

    def test_one_failing_strategy_is_recorded(self):
        engine.ensure_tables()
        from backend.db import get_db
        with get_db() as conn:
            rid = conn.execute("INSERT INTO autotune_runs (status, results) VALUES ('running', '{}')").lastrowid

        def fake(key, changes, *a):
            if key == "tsmom_metals":
                raise RuntimeError("no history")
            return [trades(.1, .1)] * len(changes)
        res = engine.execute(rid, ["tsmom_metals", "trend_ewma"], False, date(2026, 12, 16), fake)
        self.assertIn("no history", res["tsmom_metals"]["error"])
        self.assertIn("Keep the live rules", res["trend_ewma"]["verdict"]["text"])

    def test_finished_run_is_sent_with_its_file(self):
        import zipfile
        rid, _ = self.run_it(llm=lambda p: ("no json", "m"))
        files = []

        def upload(path, caption):
            with zipfile.ZipFile(path) as z:
                files.append([z.read(n).decode() for n in ["xl/workbook.xml", "xl/worksheets/sheet2.xml"]])
            return {"status": "sent"}
        with mock.patch("backend.notifications.telegram.send_message") as msg, \
                mock.patch("backend.backup.send_to_telegram", side_effect=upload), \
                mock.patch.object(engine, "execute"):
            engine._safely(rid)
        text = msg.call_args[0][0]
        self.assertIn("finished", text)
        self.assertIn("Live rules: +0.10R over 28 trades after the split", text)
        self.assertIn("Keep the live rules (1 of", text)
        self.assertIn("AI review failed", text)
        workbook, versions = files[0]
        for name in ("Summary", "Versions", "Checks", "Walk-forward", "Parameter shift", "Won and lost", "AI review", "About"):
            self.assertIn(f'name="{name}"', workbook)
        for v in S.STRATEGIES["trend_ewma"]["variants"]:
            self.assertIn(escape(v["label"]), versions)

    def test_failed_run_and_restart_are_reported_but_stop_is_not(self):
        engine.ensure_tables()
        from backend.db import get_db

        def new():
            with get_db() as conn:
                return conn.execute("INSERT INTO autotune_runs (status, results) VALUES ('running', '{}')").lastrowid
        for exc, sent in ((ValueError("bad"), 1), (engine.Cancelled(), 0)):
            with mock.patch("backend.notifications.telegram.send_message") as msg, \
                    mock.patch.object(engine, "execute", side_effect=exc):
                engine._safely(new())
            self.assertEqual(msg.call_count, sent)
        rid = new()
        with mock.patch.object(engine.report, "send_later") as later:
            engine.recover_interrupted()
            later.assert_called_once_with([rid])
        self.assertIn("server restart", engine.report.message(engine.get_run(rid)))

    def test_telegram_trouble_never_changes_the_run(self):
        rid, _ = self.run_it()
        with mock.patch.object(engine, "execute"):
            engine._safely(rid)                                   # Telegram not set up
            with mock.patch("backend.notifications.telegram.send_message", side_effect=OSError), \
                    mock.patch("backend.backup.send_to_telegram", side_effect=OSError):
                engine._safely(rid)
        self.assertEqual(engine.get_run(rid)["status"], "done")

    def test_message_fits_telegram_with_every_strategy(self):
        _, run = self.run_it()
        one = {**run["results"]["trend_ewma"], "label": "x" * 60}
        for group in ("live", "books"):
            text = engine.report.message({**run, "results": {k: one for k in engine.active_strategies(group)}})
            self.assertLess(len(text), 4000)

    def test_retired_and_shared_settings_cannot_go_live(self):
        self.assertIn("iron condors", S.step_is_test_only("trend_spreads", {"stop_multiple": 2.0}))
        self.assertIsNone(S.step_is_test_only("trend_spreads", {"min_credit_ratio_single": 0.12}))
        self.assertIn("other futures books", S.step_is_test_only("mcx_1h", {"strategies.breakout.lookback": 30}))

    def test_leaving_trades_out_can_go_live(self):
        c = {"id": 8, "strategy": "mcx_1h", "label": "x", "change": {"skip": [{"setup": "breakout", "direction": "long"}]}}
        data = tuned.parse(promote.new_file("", c))
        self.assertEqual(data["decision_engine"][0]["set"],
                         {"instruments.mcx.blocked_setups": [{"setup": "breakout", "directions": ["long"]}]})
        c = {"id": 9, "strategy": "trend_ewma", "label": "x", "change": {"skip": [{"symbol": "GOLDM"}, {"direction": "short"}]}}
        data = tuned.parse(promote.new_file("", c))["research"][0]["set"]
        self.assertEqual((data["short_enabled"], "GOLDM" in data["instruments"], len(data["instruments"])), (False, False, 3))

    def test_trend_spreads_never_block_the_condors(self):
        from backend.options.spreads import blocked_strategy, settings
        with runner.rules(S.overrides("trend_spreads", {"skip": [{"symbol": "SENSEX"}]})):
            cfg = settings()
        self.assertIsNone(blocked_strategy("SENSEX", "SIDEWAYS", "iron_condor", cfg))
        self.assertTrue(blocked_strategy("SENSEX", "STRONG_UP", "bull_put", cfg))
        self.assertTrue(blocked_strategy("NIFTY", "STRONG_DOWN", "bear_call", cfg))           # the live block stays
        self.assertIsNone(blocked_strategy("NIFTY", "MODERATE_DOWN", "bear_call", cfg))

    def test_new_file_for_a_futures_book_loads(self):
        c = {"id": 7, "strategy": "mcx_1h", "label": "step", "change": {"exit.step_atr": 0.5}}
        data = tuned.parse(promote.new_file("", c))
        self.assertEqual(data["decision_engine"][0]["set"], {"instruments.mcx.exit_management": {
            "mode": "step_trail", "step_atr": 0.5, "step_move_atr": 0.5}})


def market(seed, days, hours, start=date(2024, 6, 3), per_day=7, first="09:15"):
    """(daily, hourly) bars of one synthetic market with trends, volume and open interest."""
    rnd = random.Random(seed)
    price, d, daily, hourly = 1000.0, start, [], []
    while len(daily) < days:
        if d.weekday() < 5:
            keep = len(daily) >= days - hours
            opened, hi, lo, vol = price, price, price, 0
            t = datetime.fromisoformat(f"{d}T{first}:00")
            for k in range(per_day):
                o = price
                price *= math.exp(0.0015 * math.sin(len(daily) / 18 + seed) + rnd.gauss(0, 0.004))
                h, l = max(o, price) * 1.001, min(o, price) * .999  # noqa: E741
                v = int(1e6 * (1 + rnd.random() * 2))
                hi, lo, vol = max(hi, h), min(lo, l), vol + v
                if keep:
                    hourly.append(bar((t + timedelta(hours=k)).isoformat(), o, h, l, price, volume=v, oi=1000 + k))
            daily.append(bar(f"{d}T00:00:00", opened, hi, lo, price, volume=vol, oi=1000))
        d += timedelta(days=1)
    return daily, hourly


class RealBacktesterTests(IsolatedStateTestCase, unittest.TestCase):
    """The runner against the real engines: the baseline must equal the engine's own result."""

    def setUp(self):
        super().setUp()
        from backend.marketdata import ensure_marketdata_tables
        ensure_marketdata_tables()

    def test_trend(self):
        daily = {s: market(i, 900, 0)[0] for i, s in enumerate(("GOLDM", "SILVERM", "CRUDEOILM", "NATGASMINI"), 1)}
        from backend.research import trend
        with mock.patch.object(trend, "daily_bars", side_effect=lambda s: daily.get(s, [])):
            out = runner.run("trend_ewma", [{}, {"step_atr": 0.5}, {"target_r": None}], date(2024, 1, 1), date(2030, 1, 1))
            from backend.research.config import strategy
            own, _ = trend.run_trades("trend_ewma", strategy("trend_ewma"), bars_for=lambda s: daily.get(s, []))
        self.assertEqual([r["pnl_r"] for r in out[0]], [t["pnl_r"] for t in own if t["status"] == "closed"])
        self.assertTrue(out[0] and all(isinstance(r, list) for r in out))
        self.assertNotEqual(out[0], out[1])

    def test_stock_futures_exits_in_one_pass_equal_their_own_pass(self):
        from backend.backtest import engine as be
        data = {i: market(i, 420, 25) for i in range(1, 5)}
        data[99] = market(99, 420, 0)
        calls = []

        def candles(token, interval, limit=0, **kw):
            return data[token][0 if interval == "day" else 1]
        stocks = [{"symbol": f"S{i}", "spot_token": i} for i in range(1, 5)]
        start, end = date(2025, 10, 1), date(2026, 1, 12)
        real = be.run_futures_proxy
        with mock.patch.object(be, "get_candles", candles), mock.patch("backend.marketdata.candles.get_candles", candles), \
                mock.patch("backend.marketdata.instruments.spot_instrument", return_value={"instrument_token": 99}), \
                mock.patch("backend.marketdata.instruments.fno_universe", return_value=stocks), \
                mock.patch.object(be, "run_futures_proxy", side_effect=lambda *a: calls.append(1) or real(*a)):
            step = {"exit.step_atr": 0.5}
            out = runner.run("stock_futures_1h", [{}, step, {"min_stop_daily_atr": 0.5}], start, end)
            self.assertEqual(len(calls), 2)                  # live + step together, the stop floor on its own
            with runner.rules(S.overrides("stock_futures_1h", step)):
                trades_ = real(start, end, stocks, data[99][0])
            trades_ = [t for t in trades_ if not t.get("shadow_setup") and t["setup"] != "pullback_wide"]
            be.apply_position_books(trades_, dconf.get_config().instrument("stock_futures").shortlist_per_scan)
        alone = [(t["symbol"], t["signal_ts"][:10]) for t in trades_ if t["status"] == "closed" and t["shortlisted"]]
        self.assertTrue(all(isinstance(r, list) for r in out), out)
        self.assertEqual([(r["symbol"], r["date"]) for r in out[1]], alone)
        self.assertEqual(be.EXIT_VARIANTS.get(), {})

    def test_leaving_trades_out_equals_a_run_with_the_live_block(self):
        from backend.backtest import engine as be
        data = {i: market(i, 420, 60) for i in range(1, 9)}
        stocks = [{"symbol": f"S{i}", "spot_token": i} for i in data]
        start, end = date(2025, 10, 1), date(2026, 1, 12)
        for nifty, skip in ((2, [{"setup": "breakout_10", "direction": "short"}]), (11, [{"regime": "STRONG_DOWN"}])):
            bars = {**data, 99: market(nifty, 420, 0)}

            def candles(token, interval, limit=0, **kw):
                return bars[token][0 if interval == "day" else 1]
            with mock.patch.object(be, "get_candles", candles), mock.patch("backend.marketdata.candles.get_candles", candles), \
                    mock.patch("backend.marketdata.instruments.spot_instrument", return_value={"instrument_token": 99}), \
                    mock.patch("backend.marketdata.instruments.fno_universe", return_value=stocks):
                live, out = runner.run("stock_futures_1h", [{}, {"skip": skip}], start, end)
                with runner.rules(S.overrides("stock_futures_1h", {"skip": skip})):   # what the live scan would read
                    own = be.run_futures_proxy(start, end, stocks, bars[99][0])
            own = [t for t in own if not t.get("shadow_setup") and t["setup"] != "pullback_wide"]
            be.apply_position_books(own, dconf.get_config().instrument("stock_futures").shortlist_per_scan)
            self.assertEqual([(r["symbol"], r["date"], r["setup"], r["direction"]) for r in out],
                             [(t["symbol"], t["signal_ts"][:10], t["setup"], t["direction"]) for t in own
                              if t["status"] == "closed" and t["shortlisted"]])
            self.assertTrue(out and len(out) < len(live))

    def test_exit_tried_alongside_equals_its_own_backtest(self):
        """Every simulated trade, shortlisted or not: the side-by-side exit gives the same result as a full run."""
        from backend.backtest import engine as be
        data = {i: market(i, 420, 60) for i in range(1, 9)}
        nifty = market(99, 420, 0)[0]
        stocks = [{"symbol": f"S{i}", "spot_token": i} for i in data]
        step = {"mode": "step_trail", "step_atr": 0.5, "step_move_atr": 0.5}
        args = (date(2025, 10, 1), date(2026, 1, 12), stocks, nifty)
        with mock.patch.object(be, "get_candles", lambda tok, interval, limit=0: data[tok][0 if interval == "day" else 1]):
            token = be.EXIT_VARIANTS.set({0: step})
            try:
                both = be.run_futures_proxy(*args)
            finally:
                be.EXIT_VARIANTS.reset(token)
            plain = be.run_futures_proxy(*args)
            with runner.rules({"instruments.stock_futures.exit_management": step}):
                alone = be.run_futures_proxy(*args)
        self.assertGreater(len(both), 10)
        self.assertEqual([(t["symbol"], t["signal_ts"], t["alt"][0]["pnl_r"], t["alt"][0]["exit_ts"]) for t in both],
                         [(t["symbol"], t["signal_ts"], t["pnl_r"], t["exit_ts"]) for t in alone])
        self.assertEqual([t["pnl_r"] for t in both], [t["pnl_r"] for t in plain])
        self.assertNotEqual([t["pnl_r"] for t in alone], [t["pnl_r"] for t in plain])

    def test_mcx(self):
        from backend import mcx_replay
        daily, hourly = market(3, 420, 35, start=date(2025, 5, 1), per_day=14, first="09:00")
        fut = {"tradingsymbol": "GOLDM26DECFUT", "expiry": "2027-12-31", "instrument_token": 1}
        seen = []
        real = mcx_replay.exit_rule_for
        with mock.patch.object(mcx_replay, "_load", return_value=(fut, hourly, daily, "x")), \
                mock.patch.object(mcx_replay, "exit_rule_for", side_effect=lambda s: seen.append(real(s)) or real(s)):
            out = runner.run("mcx_1h", [{}, {"exit.step_atr": 0.5}, {"add_after_breakeven": False, "second_trade.enabled": False},
                                        {"skip": [{"symbol": "GOLDM"}]}, {"skip": [{"direction": "long"}]}],
                             date.fromisoformat(hourly[0]["ts"][:10]), date(2030, 1, 1))
        self.assertTrue(all(isinstance(r, list) for r in out), out)
        self.assertEqual({r["mode"] for r in seen}, {"breakeven_trail", "step_trail"})
        self.assertTrue(all(r["first"] for r in out[2]))
        self.assertNotIn("GOLDM", {r["symbol"] for r in out[3]})
        self.assertTrue(len(out[3]) < len(out[0]) and all(r["direction"] == "short" for r in out[4]))

    def test_every_live_mcx_setup_can_be_left_out(self):
        from backend import mcx_replay
        daily, hourly = market(1, 420, 35, start=date(2025, 5, 1), per_day=14, first="09:00")
        fut = {"tradingsymbol": "X", "expiry": "2027-12-31", "instrument_token": 1}
        skips = [v["set"] for v in S.STRATEGIES["mcx_1h"]["variants"] if v["key"] in ("no_breakout", "no_rsi")]      # trend pullback off since 29 Dec
        with mock.patch.object(mcx_replay, "_load", return_value=(fut, hourly, daily, "x")):
            live, *out = runner.run("mcx_1h", [{}, *skips], date.fromisoformat(hourly[0]["ts"][:10]), date(2030, 1, 1))
        families = ({"breakout", "breakout_10"}, {"rsi14_fade", "rsi2_fade"})
        for rows, gone in zip(out, families):
            self.assertTrue(gone & {r["setup"] for r in live})
            self.assertFalse(gone & {r["setup"] for r in rows})
            self.assertTrue(rows)

    def test_momentum(self):
        from backend.momentum import backtest as mb
        data = {i: market(i, 420, 60) for i in range(1, 7)}
        data[99] = market(99, 420, 0)

        def candles(token, interval, limit=0, **kw):
            return data[token][0 if interval == "day" else 1]
        got = []
        real = mb.run
        with mock.patch("backend.marketdata.candles.get_candles", candles), \
                mock.patch("backend.marketdata.instruments.spot_instrument", return_value={"instrument_token": 99}), \
                mock.patch("backend.marketdata.instruments.fno_universe",
                           return_value=[{"symbol": f"S{i}", "spot_token": i, "lot_size": 1} for i in range(1, 7)]), \
                mock.patch.object(mb, "run", side_effect=lambda *a, **k: got.append(k["cfg"].get("step_atr")) or real(*a, **k)):
            out = runner.run("momentum", [{}, {"step_atr": 0.5, "step_move_atr": 0.5}], date(2025, 10, 1), date(2026, 1, 12))
        self.assertTrue(all(isinstance(r, list) for r in out), out)
        self.assertEqual(got, [None, 0.5])

    def test_spreads_settings_reach_the_backtest(self):
        from backend.options import mtf_backtest, spreads
        seen = []

        def fake(start, end, variants, progress=None, full_trades=False):
            seen.append((spreads.settings()["take_profit_pct"], variants[0].get("trend_only"), full_trades))
            t = {"symbol": "NIFTY", "signal_date": "2026-01-05", "exit_date": "2026-01-06", "pnl_r": .5, "direction": "up"}
            return {"variants": [{"trades": [{**t, "strategy": "bull_put"}, {**t, "strategy": "bull_call"}]}]}
        with mock.patch.object(mtf_backtest, "run", side_effect=fake):
            a = runner.run("option_spreads", [{}, {"take_profit_pct": 40}], date(2026, 1, 1), date(2026, 2, 1))
            b = runner.run("trend_spreads", [{}], date(2026, 1, 1), date(2026, 2, 1))
        self.assertEqual(seen, [(50, None, True), (40, None, True), (50, True, True)])
        self.assertEqual((len(a[0]), len(b[0])), (2, 1))

    def test_spread_step_stop(self):
        from backend.options.mtf_backtest import step_exit
        cfg = {"stop_multiple": 1.5, "step_trail_r": 0.5}            # credit 20 → 1R = 10 points
        book = {"strategy": "bull_put", "credit": 20.0}
        self.assertIsNone(step_exit(book, 14.0, cfg))                # +0.6R: the stop moves in to -0.5R
        self.assertIsNone(step_exit(book, 24.0, cfg))
        self.assertEqual(step_exit(book, 25.0, cfg), "trail_stop")
        self.assertIsNone(step_exit({"strategy": "bull_put", "credit": 20.0}, 99.0, {"stop_multiple": 1.5}))   # off

    def test_stop_button_gets_through(self):
        def progress(msg):
            raise engine.Cancelled()
        with self.assertRaises(engine.Cancelled):
            runner.run("trend_ewma", [{}], date(2024, 1, 1), date(2024, 2, 1), progress)


class ApiTests(IsolatedStateTestCase, unittest.TestCase):
    def test_overview_and_token_is_never_sent_back(self):
        from backend.routers import autotune as r
        out = r.overview()
        self.assertEqual((len(out["strategies"]), out["github_ready"], out["latest"]), (8, False, None))   # 29 Dec: every live strategy
        self.assertEqual(r.github_token(r.TokenRequest(token="secret-value")), {"github_ready": True})
        self.assertNotIn("secret-value", json.dumps(r.overview()))


if __name__ == "__main__":
    unittest.main()
