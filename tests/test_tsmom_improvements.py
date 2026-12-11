"""Time-series momentum improvement tests (11 Dec 2026): blended lookbacks, size by signal strength,
short size / long only, breakeven, sizing table, per-instrument train/test. Synthetic bars."""

from __future__ import annotations

import math
import random
import unittest
from unittest import mock

from backend.research import config as rcfg
from tests.test_research import CTX, bars_from


def wave(n=900, seed=3):
    rnd = random.Random(seed)
    closes, c = [], 100.0
    for i in range(n):
        c *= math.exp(0.004 * math.sin(i / 60) + rnd.gauss(0, 0.008))
        closes.append(c)
    return bars_from(closes)


def P(**over):
    p = dict(rcfg.strategy("tsmom"))
    p.update(over)
    return p


class TsmomOptionTests(unittest.TestCase):
    def setUp(self):
        rcfg.set_override(None)
        self.bars = wave()

    def sim(self, **over):
        from backend.research.trend import simulate_tsmom
        return simulate_tsmom(self.bars, P(**over), "GOLDM", CTX)

    def test_defaults_unchanged(self):
        from backend.research.trend import signal_series, tsmom_signals
        closes = [b["close"] for b in self.bars]
        self.assertEqual(signal_series(closes, P()), tsmom_signals(closes, 10, 10, 33))
        base = self.sim()
        self.assertTrue(base)
        self.assertTrue(all(t["extra"]["size_mult"] == 1.0 for t in base))
        self.assertTrue(all(t["extra"]["lot_risk_rupees"] > 0 for t in base))

    def test_blend_averages_lookbacks(self):
        from backend.research.trend import signal_series, tsmom_signals
        closes = [b["close"] for b in self.bars]
        blend = signal_series(closes, P(lookback_blend=[5, 10, 20]))
        parts = [tsmom_signals(closes, 10, n, 33) for n in (5, 10, 20)]
        i = len(closes) - 1
        self.assertAlmostEqual(blend[i], sum(s[i] for s in parts) / 3)
        self.assertIsNone(blend[150])              # 20-day blocks not ready yet

    def test_daily_entries_enter_on_any_weekday(self):
        from datetime import date
        weekly = self.sim(entry_days="weekly")
        daily = self.sim(entry_days="daily")
        self.assertTrue(weekly and daily)
        days = lambda ts: {date.fromisoformat(t["extra"]["signal_date"]).weekday() for t in ts}
        self.assertEqual(days(weekly), {4})                     # synthetic bars have no holidays
        self.assertGreater(len(days(daily)), 1)
        self.assertGreaterEqual(len(daily), len(weekly))
        self.assertEqual(self.sim(), weekly)                    # six-instrument book stays weekly

    def test_long_only_and_half_shorts(self):
        base = self.sim()
        self.assertTrue(any(t["direction"] == "short" for t in base))
        self.assertFalse(any(t["direction"] == "short" for t in self.sim(short_size_mult=0.0)))
        half = self.sim(short_size_mult=0.5)
        b = {(t["entry_date"], t["direction"]): t for t in base}
        for t in half:
            if t["direction"] == "short":
                self.assertAlmostEqual(t["pnl_r"], round(b[(t["entry_date"], "short")]["pnl_r"] * 0.5, 3), places=3)

    def test_size_by_signal_strength(self):
        from backend.research.trend import size_mult
        p = P(strength_sizing={"full_at": 0.4, "partial_mult": 0.5})
        self.assertEqual(size_mult(0.6, "long", p), 1.0)
        self.assertEqual(size_mult(0.2, "long", p), 0.5)
        self.assertEqual(size_mult(-0.3, "short", {**p, "short_size_mult": 0.5}), 0.25)

    def test_breakeven_never_loses_after_1r(self):
        for t in self.sim(breakeven_at_r=1.0, target_r=None):
            if t["status"] == "closed" and t.get("mfe_r", 0) >= 1.0 and t["exit_reason"] == "trailing_stop":
                self.assertGreaterEqual(t["extra"]["gross_r"], -1e-6)

    def test_no_target(self):
        self.assertTrue(all(t.get("target") is None for t in self.sim(target_r=None)))
        self.assertTrue(all(t.get("target") is None for t in self.sim(target_r=0)))


class BacktestTests(unittest.TestCase):
    def setUp(self):
        rcfg.set_override(None)

    def test_improvement_rows_sizing_and_symbol_split(self):
        from backend.research import trend
        bars = {"GOLDM": wave(seed=1), "SILVERM": wave(seed=2)}
        with mock.patch.object(trend, "daily_bars", side_effect=lambda s: bars[s]), \
                mock.patch.object(trend, "_ctx", return_value=CTX):
            out = trend.backtest("tsmom_metals", {"preset": "improvements", "split_date": "2020-06-01"})
        names = [r["name"] for r in out["extra"]["improvements"]]
        self.assertEqual(names, list(trend.IMPROVEMENT_TESTS))
        live = out["extra"]["improvements"][0]
        self.assertEqual(live["all"]["n"], len([t for t in out["trades"] if t["status"] == "closed"]))
        self.assertIn("GOLDM", live["by_symbol"])
        self.assertIn("test", live["by_symbol"]["GOLDM"])
        self.assertIn("GOLDM", out["extra"]["sizing"])
        self.assertGreater(out["extra"]["sizing"]["GOLDM"]["capital_for_1_lot"], 0)
        from backend.research.stats import summary
        s = summary(out["trades"], "2020-06-01")
        self.assertEqual(set(s["by_symbol_period"]), {"GOLDM", "SILVERM"})

    def test_preset_accepted_by_api_model(self):
        from backend.routers.research import BacktestRequest
        r = BacktestRequest(strategy="tsmom", start_date="2018-01-01", end_date="2026-01-01", preset="improvements")
        self.assertEqual(r.preset, "improvements")


if __name__ == "__main__":
    unittest.main()
