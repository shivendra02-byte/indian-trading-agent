"""4 Dec 2026 Swing Scan fixes (AUROPHARMA, 3 Dec scan):

* the same order found by two setups (pullback + breakout, identical entry/stop/target) is listed
  and journaled once (``setups.drop_duplicate_levels``);
* the breakout volume minimum is hard in every mode (``strategies.breakout.volume_hard``) — it fired
  at 1.28x in scored cash swing;
* a setup the regime does not permit (regime fit 0/10) is never shortlisted, even in scored mode
  (per-book ``shortlist_requires_permission``).
"""

import unittest

from tests import test_signals, test_two_stage_and_cup


def _breakout(regime, volume_scale=1.0, **kw):
    from backend.signals.setups import evaluate
    bars = test_signals.SetupTests.breakout_bars(test_signals.SetupTests())
    if volume_scale != 1.0:
        avg = sum(b["volume"] for b in bars[-21:-1]) / 20
        bars[-1]["volume"] = avg * volume_scale
    return next(c for c in evaluate(bars, test_two_stage_and_cup.downtrend_weekly(), regime,
                                    directions=("long",), **kw) if c["setup"] == "breakout")


class DuplicateLevelTests(unittest.TestCase):
    def _cand(self, setup, score, entry=1877.0, stop=1777.04, target=2176.87):
        return {"setup": setup, "direction": "long", "valid": True, "trackable": True, "score": score,
                "entry": entry, "stop": stop, "target": target, "stages": []}

    def test_same_levels_keep_one(self):
        from backend.signals.setups import drop_duplicate_levels
        pull, brk = self._cand("pullback", 74), self._cand("breakout", 74)
        drop_duplicate_levels([brk, pull])
        self.assertTrue(pull["valid"])                       # tie → pullback kept
        self.assertFalse(brk["valid"])
        self.assertFalse(brk["trackable"])                   # not journaled twice
        self.assertIn("same trade as the pullback", brk["reject_reason"])

    def test_higher_score_wins(self):
        from backend.signals.setups import drop_duplicate_levels
        pull, brk = self._cand("pullback", 70), self._cand("breakout", 80)
        drop_duplicate_levels([pull, brk])
        self.assertTrue(brk["valid"])
        self.assertFalse(pull["valid"])

    def test_soft_rejected_duplicates_journaled_once(self):
        # 11 Dec 2026: CRUDEOILM breakdown + 10-bar breakdown, both soft-rejected, same order
        from backend.signals.setups import drop_duplicate_levels
        base = {**self._cand("breakout", 88), "valid": False, "reject_reason": "volume"}
        var = {**self._cand("breakout_10", 88), "valid": False, "reject_reason": "volume"}
        drop_duplicate_levels([var, base])
        self.assertTrue(base["trackable"])                   # base setup kept on a tie
        self.assertEqual(base["reject_reason"], "volume")    # its own reason stays
        self.assertFalse(var["trackable"])
        self.assertIn("same trade as the breakout", var["reject_reason"])

    def test_valid_beats_soft_rejected_twin(self):
        from backend.signals.setups import drop_duplicate_levels
        soft = {**self._cand("pullback", 90), "valid": False}
        good = self._cand("breakout", 70)
        drop_duplicate_levels([soft, good])
        self.assertTrue(good["valid"])
        self.assertFalse(soft["trackable"])

    def test_different_levels_untouched(self):
        from backend.signals.setups import drop_duplicate_levels
        a, b = self._cand("pullback", 70), self._cand("breakout", 80, stop=1790.0)
        drop_duplicate_levels([a, b])
        self.assertTrue(a["valid"] and b["valid"])


class BreakoutVolumeHardTests(unittest.TestCase):
    def test_live_switch_on(self):
        from backend.decision.config import get_config
        self.assertTrue(get_config().strategy("breakout").model_extra.get("volume_hard"))

    def test_low_volume_breakout_not_valid_in_scored_mode(self):
        full = _breakout("STRONG_UP", selection_mode="scored")
        self.assertTrue(full["valid"], full.get("reject_reason"))
        thin = _breakout("STRONG_UP", volume_scale=1.28, selection_mode="scored")
        self.assertTrue(thin["trackable"])                   # still shadow-tracked
        self.assertFalse(thin["valid"])
        self.assertIn("volume", thin["reject_reason"])


class RegimePermissionTests(unittest.TestCase):
    def test_scored_books_require_permission(self):
        from backend.decision.config import get_config
        from backend.signals import cash_swing
        cfg = get_config()
        self.assertTrue(cash_swing.settings()["require_permission"])
        for seg in ("stock_futures", "index_futures"):
            self.assertTrue((cfg.instrument(seg).model_extra or {}).get("shortlist_requires_permission"), seg)

    def test_regime_fit_zero_not_valid(self):
        # HIGH_VOL permits pullbacks only: a breakout scores regime fit 0
        loose = _breakout("HIGH_VOL", selection_mode="scored")
        self.assertTrue(loose["valid"], loose.get("reject_reason"))
        self.assertEqual(loose["factors"]["regime_fit"], 0)
        strict = _breakout("HIGH_VOL", selection_mode="scored", require_permission=True)
        self.assertFalse(strict["valid"])
        self.assertTrue(strict["trackable"])
        self.assertIn("regime fit 0", strict["reject_reason"])


if __name__ == "__main__":
    unittest.main()
