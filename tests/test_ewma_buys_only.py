"""28 Dec 2026: the live EWMA book buys commodities only; the old rules (both sides, six markets) stay tracked."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from unittest import mock

from backend.research import config as rcfg
from tests._support import IsolatedStateTestCase


class EwmaBuysOnlyTests(IsolatedStateTestCase, unittest.TestCase):
    def test_the_old_rules_differ_only_in_sells_and_indices(self):
        live, old = rcfg.strategy("trend_ewma"), rcfg.strategy("ewma_both")
        own = {"label", "model", "compare_to", "alerts", "live"}
        diff = {k for k in (set(live) | set(old)) - own if live.get(k) != old.get(k)}
        self.assertEqual(diff, {"short_enabled", "instruments"})
        self.assertEqual(live["instruments"], ["GOLDM", "SILVERM", "CRUDEOILM", "NATGASMINI"])
        self.assertFalse(live["short_enabled"])
        self.assertTrue(old["alerts"]["enabled"] and old["live"]["enabled"])       # both live since 30 Dec 2026
        self.assertFalse(rcfg.strategy("ewma_long")["enabled"])

    def test_takes_the_buys_and_never_a_sell(self):
        from backend.marketdata import store
        from backend.research import trend
        from backend.research.alerts import ewma_decisions
        store.ensure_marketdata_tables()

        def bars(step):
            out, c, d = [], 100000.0, date(2023, 1, 2)
            while len(out) < 420:
                if d.weekday() < 5:
                    c2 = c * (1 + step)
                    out.append({"ts": f"{d.isoformat()}T00:00:00", "open": c, "high": max(c, c2) * 1.002,
                                "low": min(c, c2) * 0.998, "close": c2, "volume": 100})
                    c = c2
                d += timedelta(days=1)
            return out

        for key, step, sides in (("ewma_both", -0.002, {"short"}), ("trend_ewma", -0.002, set()),
                                 ("ewma_both", 0.002, {"long"}), ("trend_ewma", 0.002, {"long"})):
            p = {**rcfg.strategy(key), "instruments": ["GOLDM"]}
            trades, _ = trend.run_trades(key, p, bars_for=lambda s, b=bars(step): b)
            self.assertEqual({t["direction"] for t in trades}, sides, (key, step))
        live = {**rcfg.strategy("trend_ewma"), "instruments": ["GOLDM"]}
        self.assertEqual(ewma_decisions(live, lambda s: bars(-0.002), {}), [])          # no sell alert either
        self.assertEqual(ewma_decisions(live, lambda s: bars(0.002), {})[0]["want"], "long")

    def test_not_counted_as_a_second_bet(self):
        from backend.research import exposure
        from backend.research.alerts import also_held
        rows = [{"strategy": k, "symbol": "GOLDM", "direction": "long", "status": "open", "pnl_r": 1.0}
                for k in ("trend_ewma", "ewma_both")]
        with mock.patch("backend.research.journal.list_trades", return_value=rows):
            gold = exposure.current()["markets"][0]
        self.assertEqual((gold["books"], gold["overlap"], gold["open_r"]), (1, False, 1.0))
        self.assertIsNone(also_held("trend_ewma", "GOLDM", rows))


if __name__ == "__main__":
    unittest.main()
