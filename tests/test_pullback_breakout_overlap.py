"""3 Dec 2026 (RADICO 30 Nov): one bar passed as both a pullback and a breakout with identical
levels, both rows were journaled and tracked, and the 3R no-level target sat ~7 ATR away.

* a pullback whose signal bar closes beyond the prior lookback-bar extreme is rejected
  (``strategies.pullback.reject_new_extreme``);
* ``geometry(max_target_atr=)`` pulls a far target in, never below min R:R
  (``instruments.cash_swing.max_target_atr``);
* learning, the weekly post-mortem and the win model count one outcome per trade.
"""

import math
import unittest

from tests.test_signals import make_bars


def _strategy_with(st, **extra):
    """A copy of a strategy config with extra keys changed."""
    copy = st.model_copy(deep=True)
    copy.__pydantic_extra__.update(extra)
    return copy


def pullback_bars(new_high: bool):
    """Uptrend, a 3-bar dip to the fast EMA, then a strong close (optionally a new 20-bar high)."""
    closes = [100 * 1.004 ** i * (1 + 0.03 * math.sin((i + 18) / 3)) for i in range(280)]
    base = closes[-1]
    closes += [base * (1 - 0.03 * (i + 1) / 3) for i in range(3)]
    prior_high = None
    closes.append(closes[-1] * 1.03)
    bars = make_bars(closes, wiggle=0.005)
    if new_high:
        prior_high = max(b["high"] for b in bars[-21:-1])
        bars[-1]["close"] = prior_high * 1.005
    bars[-1].update(open=closes[-2], low=closes[-2] * 0.997, high=bars[-1]["close"] * 1.001)
    return bars


class PullbackNewExtremeTests(unittest.TestCase):
    def test_live_config_turns_the_guard_on(self):
        from backend.decision.config import get_config
        self.assertTrue(get_config().strategy("pullback").model_extra.get("reject_new_extreme"))

    def test_new_high_close_is_not_a_pullback(self):
        from backend.signals.setups import _context, _pullback
        bars = pullback_bars(new_high=True)
        ctx = _context(bars, "pullback")
        off = dict(ctx, strategy=_strategy_with(ctx["strategy"], reject_new_extreme=False))
        ok_off, why_off, _, _ = _pullback(bars, off, 1)
        self.assertTrue(ok_off, why_off)                 # the old rule let this bar through
        ok, why, _, _ = _pullback(bars, ctx, 1)
        self.assertFalse(ok)
        self.assertIn("breakout, not a pullback", why)

    def test_ordinary_pullback_still_passes(self):
        from backend.signals.setups import _context, _pullback
        bars = pullback_bars(new_high=False)
        ok, why, _, _ = _pullback(bars, _context(bars, "pullback"), 1)
        self.assertTrue(ok, why)

    def test_short_mirror(self):
        from backend.signals.setups import _context, _pullback
        bars = [{**b, "open": -b["open"], "close": -b["close"], "high": -b["low"], "low": -b["high"]}
                for b in pullback_bars(new_high=True)]
        bars = [{**b, **{k: b[k] + 1000 for k in ("open", "high", "low", "close")}} for b in bars]
        ok, why, _, _ = _pullback(bars, _context(bars, "pullback"), -1)
        self.assertFalse(ok)
        self.assertIn("low", why)


class TargetCapTests(unittest.TestCase):
    def setUp(self):
        from tests.test_signals import uptrend
        bars = make_bars(uptrend(260, step=0.004))
        top = max(b["high"] for b in bars) * 1.005        # close at a fresh high: no level ahead → no_level_rr (3R)
        bars[-1].update(close=top, high=top * 1.002)
        self.bars = bars

    def test_no_cap_keeps_3r(self):
        from backend.signals.setups import _context, geometry
        geo = geometry(self.bars, _context(self.bars), 1)
        self.assertTrue(geo["ok"])
        self.assertAlmostEqual(geo["rr"], 3.0, places=1)
        self.assertNotIn("target_type", geo)

    def test_cap_pulls_target_in_but_not_below_min_rr(self):
        from backend.signals.setups import _context, geometry
        ctx = _context(self.bars)
        a = ctx["atr"][-1]
        free = geometry(self.bars, ctx, 1)
        risk_atr = free["stop_atr"]
        cap = (2.0 * risk_atr + 3.0 * risk_atr) / 2      # between 2R and 3R
        geo = geometry(self.bars, ctx, 1, max_target_atr=cap)
        self.assertTrue(geo["ok"])
        self.assertAlmostEqual(geo["target"], round(geo["entry"] + cap * a, 2), places=1)
        self.assertLess(geo["rr"], 3.0)
        self.assertGreaterEqual(geo["rr"], 2.0)
        self.assertIn("capped", geo["target_type"])
        # A cap tighter than 2R: the target stays at the 2R minimum, the trade is not rejected.
        tight = geometry(self.bars, ctx, 1, max_target_atr=risk_atr)
        self.assertTrue(tight["ok"])
        self.assertAlmostEqual(tight["rr"], 2.0, places=1)

    def test_cash_swing_reads_the_cap(self):
        from backend.signals import cash_swing
        self.assertEqual(cash_swing.settings()["max_target_atr"], 5.0)


class DedupeTests(unittest.TestCase):
    def rec(self, **kw):
        base = {"segment": "cash_swing", "symbol": "RADICO", "signal_ts": "2026-11-30T00:00:00",
                "direction": "long", "entry": 4754.0, "stop": 4469.62, "target": 5607.14,
                "setup": "pullback", "decision": "rejected_panel", "pnl_r": 1.0}
        return {**base, **kw}

    def test_same_levels_count_once_keeping_the_reviewed_row(self):
        from backend.journal.dedupe import dedupe_same_trade
        rows = [self.rec(setup="breakout", decision="not_selected"), self.rec(),
                self.rec(symbol="MARICO", entry=939.9, stop=890.51, target=1088.06, setup="breakout",
                         decision="not_selected")]
        out = dedupe_same_trade(rows)
        self.assertEqual(len(out), 2)
        radico = next(r for r in out if r["symbol"] == "RADICO")
        self.assertEqual((radico["setup"], radico["decision"]), ("pullback", "rejected_panel"))
        self.assertEqual([r["symbol"] for r in out], ["RADICO", "MARICO"])   # order kept

    def test_different_levels_or_direction_stay_separate(self):
        from backend.journal.dedupe import dedupe_same_trade
        rows = [self.rec(), self.rec(setup="breakout", target=5300.0), self.rec(direction="short")]
        self.assertEqual(len(dedupe_same_trade(rows)), 3)


if __name__ == "__main__":
    unittest.main()
