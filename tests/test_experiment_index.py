"""The Rule Backtest rule-set list (11 Dec 2026): config/experiment_index.yaml lists every experiment
file once, as testing (with its segments) or archived; the API returns the short list."""

from __future__ import annotations

import unittest

from backend.decision.config import EXPERIMENTS_DIR, available_rule_sets, experiment_index
from tests._support import IsolatedStateTestCase, fresh_test_client, login


class IndexTests(unittest.TestCase):
    def test_every_experiment_listed_once(self):
        idx = experiment_index()
        files = {p.stem for p in EXPERIMENTS_DIR.glob("*.yaml")}
        testing, archived = set(idx["testing"]), set(idx["archived"])
        self.assertFalse(testing & archived, "a rule set is both testing and archived")
        self.assertEqual(len(idx["archived"]), len(archived), "archived list has duplicates")
        self.assertEqual(testing | archived, files, "update config/experiment_index.yaml")

    def test_testing_segments_exist(self):
        from backend.backtest.engine import SEGMENTS
        for name, v in experiment_index()["testing"].items():
            self.assertTrue(v.get("segments"), name)
            self.assertTrue(set(v["segments"]) <= set(SEGMENTS), name)
            self.assertTrue(v.get("note"), name)

    def test_list_is_short(self):
        testing = experiment_index()["testing"]
        for seg in ("stock_futures_proxy", "winner_dip", "cash_swing"):
            n = sum(1 for v in testing.values() if seg in v["segments"])
            self.assertLessEqual(n, 13, seg)   # 18 Dec 2026: 13 with the 0.5 ATR trail test


class ApiTests(IsolatedStateTestCase, unittest.TestCase):
    def test_rule_sets_route(self):
        with fresh_test_client() as client:
            login(client)
            body = client.get("/api/rule-backtests/rule-sets").json()
        self.assertEqual(set(body["rule_sets"]), set(available_rule_sets()))      # all still runnable
        names = {t["name"] for t in body["testing"]}
        self.assertIn("futures_stop_floor_050", names)
        self.assertNotIn("v1_baseline", names)
        self.assertIn("v1_baseline", body["archived"])
        self.assertNotIn("current", names)


if __name__ == "__main__":
    unittest.main()
