"""Liquidity sweep with RSI divergence / falling ADX (28 Dec 2026, backtest only)."""

import random
import unittest
from datetime import datetime, timedelta
from unittest import mock

from backend.backtest import sweep_momentum as sm


def bars_from(closes, wick=0.2):
    t0 = datetime(2026, 1, 1, 9, 15)
    return [{"ts": (t0 + timedelta(hours=i)).isoformat(), "open": c, "high": c + wick, "low": c - wick, "close": c,
             "volume": 1000} for i, c in enumerate(closes)]


def tired_low():
    """A steep fall to a first low, a bounce, then a slow slide to a slightly lower low (the last bar)."""
    closes = [100 + 0.1 * (i % 2) for i in range(30)]
    closes += [100 - 1.5 * i for i in range(1, 9)]            # 88
    closes += [88 + 0.8 * i for i in range(1, 8)]             # 93.6
    closes += [93.6 - 0.6 * i for i in range(1, 11)]          # 87.6
    return bars_from(closes)


def flip(bars):
    return [{**b, "open": 200 - b["open"], "high": 200 - b["low"], "low": 200 - b["high"], "close": 200 - b["close"]}
            for b in bars]


def trade(day, r, div=False, adx=False, symbol="A", days=0, stop=98.0):
    start = datetime(2026, 1, 1, 10, 15) + timedelta(days=day)
    return {"symbol": symbol, "signal_ts": start.isoformat(), "exit_ts": (start + timedelta(days=days, hours=2)).isoformat(),
            "setup": "sweep_range", "direction": "long", "book": f"sweep_range:{symbol}", "score": 50, "status": "closed",
            "entry": 100.0, "stop": stop, "pnl_r": r, "rsi_divergence": div, "adx_falling": adx}


class ReadingTests(unittest.TestCase):
    def test_divergence_both_sides(self):
        bars = tired_low()
        last = len(bars) - 1
        self.assertTrue(sm.Momentum(bars).divergence(last, last, "long"))
        self.assertTrue(sm.Momentum(flip(bars)).divergence(last, last, "short"))
        self.assertFalse(sm.Momentum(bars).divergence(last, last, "short"))

    def test_no_divergence_without_a_lower_low_or_a_better_rsi(self):
        bars = tired_low()
        last = len(bars) - 1
        higher = bars[:-1] + [{**bars[-1], "low": 88.5, "close": 88.7}]
        self.assertFalse(sm.Momentum(higher).divergence(last, last, "long"))
        m = sm.Momentum(bars)
        m.rsi[last] = min(r for r in m.rsi if r is not None) + 1.0        # under the 2-point gap
        self.assertFalse(m.divergence(last, last, "long"))

    def test_falling_adx(self):
        m = sm.Momentum(tired_low())
        for adx, want in (([30, 28, 26], True), ([30, 31, 26], False), ([22, 20, 19], False), ([None, 28, 26], False)):
            m.adx = adx
            self.assertEqual(m.fading(2), want, adx)

    def test_only_bars_up_to_the_reclaim_are_used(self):
        rnd = random.Random(3)
        closes = [100.0]
        for _ in range(300):
            closes.append(closes[-1] + rnd.gauss(0, 1))
        bars = bars_from(closes)
        full, found = sm.Momentum(bars), 0
        for r in range(60, 299, 3):
            pat = {"sweep_ts": bars[r - 1]["ts"][:16], "reclaim_ts": bars[r]["ts"][:16]}
            for side in ("long", "short"):
                got = full.tags(r + 1, pat, side)             # entry one bar after the reclaim
                self.assertEqual(got, sm.Momentum(bars[:r + 1]).tags(r, pat, side))
                found += got["rsi_divergence"] + got["adx_falling"]
        self.assertGreater(found, 0)


class SummaryTests(unittest.TestCase):
    def test_a_filter_that_works_passes_and_the_others_do_not(self):
        rows = [trade(2 * i, 1.0 if i % 3 else -0.5, div=True) for i in range(110)]
        rows += [trade(2 * i, -0.5, adx=True, symbol="B") for i in range(110)]
        got = sm.summary(rows, "2026-04-20")
        self.assertEqual(got["verdicts"], {"Sweep + RSI divergence": True, "Sweep + falling ADX": False, "Sweep + both": False})
        self.assertEqual(len(got["checks"]), 9)
        self.assertEqual(sum(b["trades"] for n, b in got["groups"].items() if n.startswith(sm.BASE)), 220)

    def test_too_few_trades_do_not_pass(self):
        rows = [trade(2 * i, 1.0, div=True) for i in range(99)] + [trade(2 * i, -0.5, symbol="B") for i in range(99)]
        self.assertFalse(sm.summary(rows, "2026-04-20")["verdicts"]["Sweep + RSI divergence"])

    def test_costs_are_taken_off_once(self):
        with mock.patch("backend.research.config.cost_bps", return_value=10):
            got = sm.summary([trade(0, 1.0, div=True)])
        self.assertAlmostEqual(got["groups"][sm.BASE]["avg_r"], 0.9)      # 2 x 0.1% of 100 on a 2-point risk
        self.assertEqual(got["checks"], [])                               # no split date: nothing is judged

    def test_a_filter_frees_the_stock_for_a_later_signal(self):
        rows = [trade(0, -1.0, days=5), trade(2, 1.0, div=True)]          # the second falls inside the first
        got = sm.summary(rows)["groups"]
        self.assertEqual(got[sm.BASE]["trades"], 1)
        self.assertEqual(got["Sweep + RSI divergence"]["trades"], 1)

    def test_older_runs_have_no_comparison(self):
        old = {k: v for k, v in trade(0, 1.0).items() if k not in ("rsi_divergence", "adx_falling")}
        self.assertIsNone(sm.summary([old]))

    def test_shown_in_the_run_and_the_live_rule_is_untouched(self):
        from backend.backtest import engine
        from backend.signals import liquidity_sweep
        s = engine.summarize([{**trade(0, 1.0, div=True), "regime": "SIDEWAYS", "decision": "passed", "shortlisted": True,
                               "exit_reason": "target"}], "sweep_proxy", "2026-06-01")
        self.assertIn("Sweep + both", s["sweep_momentum"]["verdicts"])
        self.assertEqual(s["after_costs"]["groups"]["All shortlisted"]["n"], 1)
        self.assertFalse([k for k in liquidity_sweep.DEFAULTS if "rsi" in k or "adx" in k])


if __name__ == "__main__":
    unittest.main()
