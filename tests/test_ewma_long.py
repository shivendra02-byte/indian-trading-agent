"""EWMA 20/250 longs only (22 Dec 2026): the live EWMA rules without shorts, as a shadow research book."""

from __future__ import annotations

import unittest
from unittest import mock

from backend.research import config as rcfg
from tests._support import IsolatedStateTestCase


class EwmaLongTests(IsolatedStateTestCase, unittest.TestCase):
    def test_same_rules_as_the_live_book_but_no_shorts(self):
        live, long_only = rcfg.strategy("trend_ewma"), rcfg.strategy("ewma_long")
        own = {"label", "model", "compare_to", "alerts", "live"}
        diff = {k for k in (set(live) | set(long_only)) - own if live.get(k) != long_only.get(k)}
        self.assertEqual(diff, {"short_enabled"})
        self.assertFalse(long_only["alerts"]["enabled"])
        self.assertNotIn("live", long_only)

    def test_takes_the_longs_and_never_a_short(self):
        from datetime import date, timedelta
        from backend.marketdata import store
        from backend.research import trend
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

        for key, step, sides in (("trend_ewma", -0.002, {"short"}), ("ewma_long", -0.002, set()),
                                 ("trend_ewma", 0.002, {"long"}), ("ewma_long", 0.002, {"long"})):
            p = {**rcfg.strategy(key), "instruments": ["GOLDM"]}
            trades, _ = trend.run_trades(key, p, bars_for=lambda s, b=bars(step): b)
            self.assertEqual({t["direction"] for t in trades}, sides, (key, step))

    def test_not_counted_as_a_second_bet(self):
        from backend.research import exposure
        from backend.research.alerts import also_held
        rows = [{"strategy": k, "symbol": "GOLDM", "direction": "long", "status": "open", "pnl_r": 1.0}
                for k in ("trend_ewma", "ewma_long")]
        with mock.patch("backend.research.journal.list_trades", return_value=rows):
            gold = exposure.current()["markets"][0]
        self.assertEqual((gold["books"], gold["overlap"], gold["open_r"]), (1, False, 1.0))
        self.assertIsNone(also_held("trend_ewma", "GOLDM", rows))


if __name__ == "__main__":
    unittest.main()
