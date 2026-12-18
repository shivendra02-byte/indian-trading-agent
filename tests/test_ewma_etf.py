"""EWMA 20/250 trend book through gold / silver ETFs (research, 18 Dec 2026)."""

from __future__ import annotations

import math
import unittest
from datetime import date, timedelta

from unittest import mock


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


class EtfTermsTests(unittest.TestCase):
    P = {"etf": {"funds": {"GOLDM": "GOLDBEES"}, "expense_pct_year": 0.8, "max_position_pct": 25}}

    def trade(self, **kw):
        t = {"symbol": "GOLDM", "direction": "long", "entry_date": "2025-01-01", "entry_price": 100.0,
             "stop": 95.0, "exit_date": "2026-01-01", "status": "closed", "pnl_r": 2.0, "lots": None,
             "extra": {}}
        t.update(kw)
        return t

    def test_sized_to_one_percent_with_the_fee_taken_off(self):
        from backend.research import trend
        out = trend.etf_terms(self.trade(), self.P)
        x = out["extra"]
        self.assertEqual((x["fund"], x["stop_pct"], x["position_pct"], x["size_mult"]), ("GOLDBEES", 5.0, 20.0, 1.0))
        self.assertAlmostEqual(x["fee_r"], 0.16, places=3)          # 0.8% of 100 over a year ÷ 5 points
        self.assertAlmostEqual(out["pnl_r"], 1.84, places=3)
        self.assertEqual(out["pnl_rupees"], 18400)                   # book R × 1R (₹10,000)
        self.assertEqual(x["position_rupees"], 200000)

    def test_a_tight_stop_is_capped_and_sized_down(self):
        from backend.research import trend
        out = trend.etf_terms(self.trade(stop=98.0, exit_date="2025-01-01"), self.P)
        self.assertEqual(out["extra"]["position_pct"], 25.0)        # would be 50% at a 2% stop
        self.assertEqual(out["extra"]["size_mult"], 0.5)
        self.assertAlmostEqual(out["pnl_r"], 1.0, places=3)


class EtfBookTests(unittest.TestCase):
    def test_long_only_cash_costs_no_rolls(self):
        from backend.research import config as rcfg, trend
        p = rcfg.strategy("ewma_etf")
        bars = _bars()
        futures_ctx = {"kind": "mcx", "pv": 10.0, "contract": "X", "cost_bps": 3.0, "roll_bps": 4.0, "one_r": 10000.0}
        with mock.patch.object(trend, "_ctx", side_effect=lambda s: dict(futures_ctx)):   # ETF terms replace it
            trades, _ = trend.run_trades("ewma_etf", p, bars_for=lambda s: bars)
        self.assertTrue(trades)
        self.assertEqual({t["direction"] for t in trades}, {"long"})
        for t in trades:
            if t["status"] == "closed":
                self.assertEqual(t["extra"]["rolls"], 0)
            self.assertIn(t["extra"]["fund"], ("GOLDBEES", "SILVERBEES"))
            self.assertIsNone(t["lots"])
        table = trend.etf_table(trades)
        self.assertEqual(set(table), {"GOLDM", "SILVERM"})

    def test_config_and_registry(self):
        from backend.research import config as rcfg, registry
        p = rcfg.strategy("ewma_etf")
        self.assertEqual((p["model"], p["short_enabled"], p["instruments"]), ("trend_ewma", False, ["GOLDM", "SILVERM"]))
        self.assertFalse(p["alerts"]["enabled"])
        self.assertGreater(rcfg.cost_bps("etf"), 0)
        entry = registry.get("ewma_etf") if hasattr(registry, "get") else registry._entries()["ewma_etf"]
        self.assertTrue(any("ETF" in line for line in entry["limitations"]))


if __name__ == "__main__":
    unittest.main()
