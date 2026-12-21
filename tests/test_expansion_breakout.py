"""MCX expansion breakout in an UNSTABLE regime (live, 18 Dec 2026) and the clearer
higher-timeframe reasons."""

from __future__ import annotations

from tests._support import LineUpBeforeDec21
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from backend.signals import expansion


def _bars(n_trend: int = 20, coil=(100.0, 101.0), last=None, volume=1000, last_volume=3000) -> list[dict]:
    """Hourly MCX bars: ``n_trend`` bars ranging 98–103, then a 4-bar coil, then the signal bar."""
    out, t = [], datetime(2026, 12, 1, 9, 0)
    for i in range(n_trend):
        mid = 100.5 + (0.5 if i % 2 else -0.5)
        out.append({"ts": t.isoformat(), "open": mid, "high": mid + 0.75, "low": mid - 0.75, "close": mid,
                    "volume": volume})
        t += timedelta(hours=1)
    lo, hi = coil
    for _ in range(4):
        out.append({"ts": t.isoformat(), "open": lo + 0.3, "high": hi, "low": lo, "close": hi - 0.3, "volume": volume})
        t += timedelta(hours=1)
    o, h, low, c = last or (101.0, 102.6, 100.9, 102.5)
    out.append({"ts": t.isoformat(), "open": o, "high": h, "low": low, "close": c, "volume": last_volume})
    return out


P = expansion.params({})


class ExpansionSetupTests(unittest.TestCase):
    def long_row(self, bars=None, regime="UNSTABLE", p=P):
        return expansion.build(bars or _bars(), "long", p, own_regime=regime)

    def test_coil_breakout_on_volume_is_valid(self):
        r = self.long_row()
        self.assertTrue(r["valid"], r.get("reject_reason"))
        self.assertEqual(r["setup"], "expansion_breakout")
        # stop under the coil low (100) minus 0.25 ATR, target 2R
        self.assertLess(r["stop"], 100.0)
        self.assertAlmostEqual(r["target"] - r["entry"], 2 * (r["entry"] - r["stop"]), places=1)
        self.assertEqual(r["pattern"]["box_low"], 100.0)
        self.assertGreaterEqual(r["score"], 0)

    def test_only_in_the_listed_regimes(self):
        self.assertEqual(expansion.candidates(_bars(), P, own_regime="SIDEWAYS"), [])
        self.assertEqual(len(expansion.candidates(_bars(), P, own_regime="UNSTABLE", directions=("long",))), 1)

    def test_no_breakout_is_quiet(self):
        bars = _bars(last=(100.5, 101.0, 100.2, 100.8))
        self.assertEqual(expansion.candidates(bars, P, own_regime="UNSTABLE"), [])

    def test_wide_box_is_not_a_coil(self):
        r = self.long_row(_bars(coil=(98.0, 102.5), last=(102.6, 103.5, 102.5, 103.4)))
        self.assertFalse(r["valid"])
        self.assertIn("no coil", r["reject_reason"])

    def test_chasing_far_beyond_the_coil_is_rejected(self):
        r = self.long_row(_bars(last=(101.0, 106.1, 100.9, 106.0)))
        self.assertFalse(r["valid"])
        self.assertIn("chasing", r["reject_reason"])

    def test_weak_close_and_low_volume(self):
        weak = self.long_row(_bars(last=(101.0, 104.0, 100.9, 102.2)))
        self.assertIn("close in the top", weak["reject_reason"])
        quiet = self.long_row(_bars(last_volume=1000))
        self.assertIn("volume", quiet["reject_reason"])

    def test_short_mirror(self):
        bars = _bars(coil=(99.0, 100.0), last=(99.8, 99.9, 98.3, 98.4))
        r = expansion.build(bars, "short", P, own_regime="UNSTABLE")
        self.assertTrue(r["valid"], r.get("reject_reason"))
        self.assertGreater(r["stop"], 100.0)

    def test_blocked_setups_reach_it(self):
        from backend.signals.setups import apply_blocked_setups
        rows = expansion.candidates(_bars(), P, own_regime="UNSTABLE", directions=("long",))
        apply_blocked_setups(rows, [{"setup": "expansion_breakout", "directions": ["long"]}], "UNSTABLE", "GOLDM")
        self.assertFalse(rows[0]["valid"])

    def test_bad_settings(self):
        with self.assertRaises(ValueError):
            expansion.params({"box_bars": 12, "breakout_lookback": 10})
        with self.assertRaises(ValueError):
            expansion.params({"close_position": 1.0})


class LiveRulesTests(LineUpBeforeDec21, unittest.TestCase):
    def test_live_on_mcx_and_baseline_off(self):
        from backend.decision.config import get_config, use_config
        self.assertEqual(expansion.config_for(get_config().instrument("mcx").model_extra)["regimes"], ["UNSTABLE"])
        self.assertIsNone(expansion.config_for(get_config().instrument("stock_futures").model_extra))
        self.assertFalse(get_config().global_.is_shadow("mcx", "expansion_breakout"))
        with use_config(Path("config/experiments/mcx_before_expansion.yaml")):
            self.assertIsNone(expansion.config_for(get_config().instrument("mcx").model_extra))

    def test_labels(self):
        from backend.journal.panel import SETUP_LABEL
        self.assertIn("expansion_breakout", SETUP_LABEL)

    def test_auto_tune_can_leave_it_out(self):
        from backend.autotune import spec as S
        keys = {v["key"] for v in S.STRATEGIES["mcx_1h"]["variants"]}
        self.assertTrue({"no_expansion", "expansion_vol_12"} <= keys)
        self.assertEqual(S.check_change("mcx_1h", {"skip": [{"setup": "expansion_breakout", "regime": "UNSTABLE"}]}),
                         {"skip": [{"setup": "expansion_breakout", "regime": "UNSTABLE"}]})


class ClearerReasonTests(unittest.TestCase):
    def test_higher_timeframe_reason_names_the_timeframe_and_its_direction(self):
        from backend.signals.setups import evaluate
        from tests import test_signals, test_two_stage_and_cup
        bars = test_signals.SetupTests.breakout_bars(test_signals.SetupTests())
        weekly = test_two_stage_and_cup.downtrend_weekly()
        plain = next(c for c in evaluate(bars, weekly, "STRONG_UP", directions=("long",)) if c["setup"] == "breakout")
        named = next(c for c in evaluate(bars, weekly, "STRONG_UP", directions=("long",), htf_label="week")
                     if c["setup"] == "breakout")
        self.assertEqual(plain["reject_reason"], "higher-timeframe trend does not agree")
        self.assertRegex(named["reject_reason"], r"^higher-timeframe trend does not agree \(weekly (down|leaning down|flat)\)$")

    def test_words(self):
        from backend.signals.setups import tf_name, trend_word
        self.assertEqual((tf_name("4h"), tf_name("day"), tf_name("week")), ("4H", "daily", "weekly"))
        self.assertEqual((trend_word(1.0), trend_word(-0.5), trend_word(None)), ("up", "leaning down", "unknown"))


if __name__ == "__main__":
    unittest.main()
