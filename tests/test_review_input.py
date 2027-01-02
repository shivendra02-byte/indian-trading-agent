"""What the weekly AI reviews are given (2 Jan 2027): nothing cut in the middle, facts about the rules, Auto-Tune results."""

import json
import unittest
from datetime import date

from backend import review_memory as rm
from tests._support import IsolatedStateTestCase


def json_after(text: str, head: str) -> dict:
    return json.JSONDecoder().raw_decode(text[text.index(head) + len(head):].lstrip())[0]


class FitTests(unittest.TestCase):
    def test_everything_when_it_fits_without_empty_values(self):
        self.assertEqual(json.loads(rm.fit({"a": {"x": 1.23456, "y": None}, "b": [], "c": 0}, 1000)), {"a": {"x": 1.235}, "c": 0})

    def test_whole_parts_are_left_out_and_named(self):
        data = {"first": {"n": 1}, "big": {f"k{i}": "x" * 300 for i in range(20)}, "last": {"n": 2}}
        for cap in (500, 1500, 3000, 6000):
            text = rm.fit(data, cap)
            got = json.loads(text)                                    # always valid JSON
            self.assertEqual(got["first"], {"n": 1})
            self.assertTrue(got["left_out"])
            self.assertLess(len(text), cap + 1000)
            kept = len(got.get("big") or {})
            self.assertTrue(kept + sum(x.startswith("big.") for x in got["left_out"]) == 20 or "big" in got["left_out"], cap)


class PromptTests(IsolatedStateTestCase, unittest.TestCase):
    def test_the_owners_trades_reach_the_live_review(self):
        from backend.journal.postmortem import _prompt
        stats = {f"stat_{i}": i * 1.111 for i in range(30)}
        summary = {"week_start": "2026-12-28", "other_books": {"rolling": {f"b{i}": stats for i in range(40)}},
                   "rolling": {"by_setup_all": {f"s{i}": stats for i in range(120)}}, "by_stage": {"ai_approved": {"n": 7}},
                   "your_trades_vs_system": {"trades": [{"symbol": "CRUDEOILM", "result_r": 2.45}]}}
        text = _prompt(summary, [])
        got = json_after(text, "WEEK SUMMARY (JSON):")
        self.assertEqual(got["your_trades_vs_system"]["trades"][0]["result_r"], 2.45)
        self.assertEqual(got["by_stage"]["ai_approved"]["n"], 7)
        self.assertIn("STOCK's own daily regime", text)
        self.assertIn("exit_by_book", json_after(text, "CONFIG EXCERPT (JSON):"))

    def test_research_review_leaves_retired_strategies_out_and_names_live_books(self):
        from backend.research.postmortem import _prompt
        text = _prompt({"week": ["2026-12-28", "2027-01-03"], "strategies": {"tsmom": {"enabled": False}, "trend_ewma": {"enabled": True, "label": "x"}}})
        got = json_after(text, "SUMMARY (JSON):")
        self.assertEqual((set(got["strategies"]), got["retired_not_shown"]), ({"trend_ewma"}, ["tsmom"]))
        self.assertIn("donchian_1h", json_after(text, "MEMORY (JSON):")["books_now"]["live_paper_with_telegram"])
        self.assertIn("buys only since 2026-12-28", text)
        self.assertNotIn("shadow only: no real", text)

    def test_autotune_results_are_remembered(self):
        from backend.autotune import engine
        from backend.db import get_db
        engine.ensure_tables()
        part = lambda n, r: {"train": {"trades": n, "avg_r": r}, "test": {"trades": n, "avg_r": r + .1}}      # noqa: E731
        res = {"tsmom_metals": {"start": "2018-01-01", "split": "2023-01-01", "baseline": part(100, .05), "verdict": {"passed": False, "label": "Stop 3 ATR"},
                                "versions": [{"label": "Stop 3 ATR", "result": part(120, .1)}, {"label": "broken", "error": "x"}]},
               "sweep_range": {"start": "2025-12-01", "split": "2026-06-01", "baseline": part(50, .2), "versions": []}}
        with get_db() as conn:
            for body in ({"tsmom_metals": {**res["tsmom_metals"], "versions": []}}, res):
                conn.execute("INSERT INTO autotune_runs (status, results) VALUES ('done', ?)", (json.dumps(body),))
        got = rm.memory("research", date(2026, 12, 28))["autotune"]
        self.assertEqual(set(got), {"tsmom_metals"})
        self.assertEqual(got["tsmom_metals"]["versions_tried"], ["Stop 3 ATR: before the split 120 trades +0.100R, after 120 trades +0.200R"])
        self.assertIn("failed", got["tsmom_metals"]["verdict"])
        self.assertEqual(set(rm.memory("live", date(2026, 12, 28))["autotune"]), {"sweep_range"})


class TodaysRulesTests(IsolatedStateTestCase, unittest.TestCase):
    def test_sweeps_since_the_last_rule_change_are_apart(self):
        from unittest import mock
        from backend.journal import reasons, store
        store.ensure_journal_table()
        rec = {"segment": "stock_futures", "symbol": "A", "setup": "sweep_range", "direction": "long", "decision": "approved", "track_status": "closed",
               "entry": 100.0, "stop": 98.0, "target": 104.0, "exit_reason": "stop", "extra": {}, "regime": "UNSTABLE"}
        rows = [{**rec, "symbol": f"S{i}", "signal_ts": f"{d}T10:15:00", "signal_date": d, "fill_ts": f"{d}T11:15:00", "exit_ts": f"{d}T14:15:00", "pnl_r": r}
                for i, (d, r) in enumerate((("2026-12-24", 2.0), ("2026-12-28", 2.0), ("2026-12-30", -1.0), ("2026-12-30", -1.0)))]
        with mock.patch("backend.journal.store.list_records", return_value=rows), mock.patch("backend.journal.other_books.load_rows", return_value=[]):
            got = reasons.live(date(2026, 12, 28), date(2027, 1, 3))["setups"]["stock_futures · sweep_range"]
        self.assertEqual((got["n"], got["todays_rules"]["n"]), (4, 2))
        self.assertLess(got["todays_rules"]["avg_r"], -.9)


class NotesTests(unittest.TestCase):
    def test_the_notes_match_the_live_rules(self):
        """Change config/review_notes.yaml together with these rules."""
        from backend.decision.config import get_config
        from backend.research import config as rcfg
        sweep = get_config().instrument("stock_futures").model_extra["liquidity_sweep"]
        self.assertEqual((sweep["min_stop_pct"], sweep["max_volume_mult"], sweep["same_bar_reclaim"], sweep["early_exit"], sweep["range_regimes"]),
                         (1.0, 2.5, True, False, ["SIDEWAYS"]))
        for key in ("donchian_1h", "trend_ewma"):
            self.assertFalse(rcfg.strategy(key)["short_enabled"])
        self.assertEqual(set(rm.notes()), {"rules_from", "live", "research"})


if __name__ == "__main__":
    unittest.main()
