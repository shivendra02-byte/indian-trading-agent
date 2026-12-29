"""EWMA 20/250 trend book on MCX daily, gold / silver micro contracts (research, 18 Dec 2026)."""

from __future__ import annotations

import math
import unittest
from datetime import date, timedelta
from unittest import mock

from tests._support import IsolatedStateTestCase


def _bars(n: int = 900) -> list[dict]:
    """A long rise, a long fall, then a rise again (daily bars, weekdays only)."""
    out, d, price = [], date(2018, 1, 1), 1000.0
    i = 0
    while len(out) < n:
        if d.weekday() < 5:
            phase = len(out) // 300
            drift = 0.004 if phase % 2 == 0 else -0.004
            price *= math.exp(drift + 0.01 * math.sin(i / 3.0))
            out.append({"ts": d.isoformat() + "T00:00:00", "open": price, "high": price * 1.01,
                        "low": price * 0.99, "close": price, "volume": 0})
            i += 1
        d += timedelta(days=1)
    return out


P = {"micro": {"contracts": {"GOLDM": {"name": "GOLDPETAL", "value_per_point": 0.1}}, "max_lot_risk_pct": 2.0}}


def _trade(**kw):
    t = {"symbol": "GOLDM", "direction": "short", "entry_date": "2025-01-01", "entry_price": 100.0,
         "stop": 95.0, "exit_date": "2026-01-01", "status": "closed", "pnl_r": 2.0, "pnl_rupees": 30000.0,
         "lots": 3, "extra": {"lot_risk_rupees": 3000.0}}
    t.update(kw)
    return t


class MicroTermsTests(unittest.TestCase):
    def test_book_r_is_rupees_over_one_percent(self):
        from backend.research import trend
        out = trend.micro_terms(_trade(), P)
        self.assertEqual(out["pnl_r"], 3.0)                       # ₹30,000 ÷ ₹10,000
        self.assertEqual(out["extra"]["trade_r"], 2.0)
        self.assertEqual((out["extra"]["contract"], out["extra"]["risk_pct_of_capital"]), ("GOLDPETAL", 0.9))

    def test_one_lot_over_1r_taken_up_to_the_cap_else_skipped(self):
        from backend.research import trend
        one = trend.micro_terms(_trade(lots=0, pnl_rupees=15000.0, extra={"lot_risk_rupees": 15000.0,
                                                                          "size_note": "x"}), P)
        self.assertEqual((one["lots"], one["pnl_r"], one["extra"]["risk_pct_of_capital"]), (1, 1.5, 1.5))
        self.assertNotIn("size_note", one["extra"])
        self.assertIsNone(trend.micro_terms(_trade(lots=0, extra={"lot_risk_rupees": 25000.0}), P))


class MicroBookTests(IsolatedStateTestCase, unittest.TestCase):
    def test_long_and_short_in_micro_lots_with_mcx_costs(self):
        from backend.research import config as rcfg, trend
        p = rcfg.strategy("ewma_micro")
        bars = _bars()
        mini_ctx = {"kind": "mcx", "pv": 10.0, "contract": "X", "cost_bps": 3.0, "roll_bps": 4.0, "one_r": 10000.0}
        with mock.patch.object(trend, "_ctx", side_effect=lambda s: dict(mini_ctx)):
            trades, _ = trend.run_trades("ewma_micro", p, bars_for=lambda s: bars)
        self.assertEqual({t["direction"] for t in trades}, {"long", "short"})
        for t in trades:
            self.assertIn(t["extra"]["contract"], ("GOLDPETAL", "SILVERMIC"))
            self.assertGreaterEqual(t["lots"], 1)
            self.assertLessEqual(t["extra"]["risk_pct_of_capital"], 2.0)
            if t["status"] == "closed":
                self.assertGreater(t["extra"]["cost_r"], 0)       # MCX costs kept
        table = trend.micro_table(trades)
        self.assertEqual(set(table), {"GOLDM", "SILVERM"})

    def test_config_and_registry(self):
        from backend.research import config as rcfg, registry
        p = rcfg.strategy("ewma_micro")
        self.assertEqual((p["model"], p["long_enabled"], p["short_enabled"]), ("trend_ewma", True, True))
        self.assertEqual(set(p["micro"]["contracts"]), {"GOLDM", "SILVERM"})
        self.assertEqual((p["alerts"]["enabled"], p["compare_to"]), (False, "trend_ewma"))
        entry = registry._entries()["ewma_micro"]
        self.assertTrue(any("GOLDPETAL" in line for line in entry["limitations"]))


if __name__ == "__main__":
    unittest.main()
