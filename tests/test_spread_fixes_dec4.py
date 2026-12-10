"""4 Dec 2026 option spread changes.

Live: minimum credit for bull put / bear call back to 15%, stop at 1.5x the credit, no NIFTY bear call in
STRONG_DOWN. Built switched off: HIGH_VOL split (trend / cooling / expanding) and MODERATE_UP credit
only. Backtest fixes: costs, 1H re-priced stop checks, stale quotes, R on the real worst case.
"""

import unittest
from datetime import date, datetime

from backend.options import hourly_marks, spreads


def _bars(n, start=100.0, step=0.0, rng=1.0, atr_shrink=False):
    out = []
    for i in range(n):
        width = rng * (0.97 ** i if atr_shrink else 1.0)
        c = start + step * i
        out.append({"ts": f"2026-11-{1 + i // 7:02d}T{9 + i % 7:02d}:15:00", "open": c, "high": c + width,
                    "low": c - width, "close": c})
    return out


class LiveRuleTests(unittest.TestCase):
    def test_live_values(self):
        cfg = spreads.settings()
        self.assertEqual(cfg["min_credit_ratio_single"], 0.15)
        self.assertEqual(cfg["stop_multiple"], 1.5)
        self.assertFalse(cfg["high_vol_rules"]["enabled"])
        self.assertTrue(cfg["moderate_up_credit_only"])

    def test_nifty_bear_call_blocked_in_strong_down_only(self):
        cfg = spreads.settings()
        self.assertIn("not traded", spreads.blocked_strategy("NIFTY", "STRONG_DOWN", "bear_call", cfg))
        self.assertIsNone(spreads.blocked_strategy("NIFTY", "MODERATE_DOWN", "bear_call", cfg))
        self.assertIsNone(spreads.blocked_strategy("NIFTY", "STRONG_DOWN", "bear_put", cfg))
        self.assertIsNone(spreads.blocked_strategy("SENSEX", "STRONG_DOWN", "bear_call", cfg))

    def test_moderate_up_credit_only(self):
        on = {"moderate_up_credit_only": True}
        self.assertIsNone(spreads.moderate_up_rule("MODERATE_UP", "bull_call", on))
        self.assertEqual(spreads.moderate_up_rule("MODERATE_UP", "bull_put", on), "bull_put")
        self.assertEqual(spreads.moderate_up_rule("STRONG_UP", "bull_call", on), "bull_call")
        self.assertEqual(spreads.moderate_up_rule("MODERATE_UP", "bull_call", {}), "bull_call")


class ModerateUpLiveTests(unittest.TestCase):
    def test_candidate_skips_bull_call_in_moderate_up(self):
        cfg = spreads.settings()
        sym = next(iter(cfg["symbols"]))
        low_vix = (cfg.get("debit_below_vix") or 11) - 1
        day = __import__("datetime").date(2026, 12, 10)
        far = [(day + __import__("datetime").timedelta(days=d)).isoformat() for d in range(1, 40)]
        out = spreads.candidate(sym, day, cfg, lambda *_: [], lambda *_: far, "MODERATE_UP", low_vix)
        if out.get("reason") == "outside the entry window":
            self.skipTest("no expiry inside the window for this symbol")
        self.assertFalse(out["ok"])
        self.assertIn("no spread", out["reason"])


class HighVolStateTests(unittest.TestCase):
    cfg = {"high_vol_rules": {"enabled": True}}

    def test_event_or_rising_vix_is_expanding(self):
        self.assertEqual(spreads.high_vol_state("up", _bars(40), 14, 13, "RBI 2026-12-04", self.cfg)[0], "expanding")
        self.assertEqual(spreads.high_vol_state("up", _bars(40), 15, 13, None, self.cfg)[0], "expanding")

    def test_trend(self):
        self.assertEqual(spreads.high_vol_state("down", _bars(40), 12, 13, None, self.cfg)[0], "trend_down")

    def test_cooling_needs_low_vix(self):
        bars = _bars(60, atr_shrink=True)
        self.assertEqual(spreads.high_vol_state(None, bars, 12.5, 13, None, self.cfg)[0], "cooling")
        state, why = spreads.high_vol_state(None, bars, 13.5, 14, None, self.cfg)
        self.assertEqual(state, "none")
        self.assertIn("13", why)

    def test_not_cooling_when_atr_flat(self):
        self.assertEqual(spreads.high_vol_state(None, _bars(60), 12, 13, None, self.cfg)[0], "none")

    def test_sizing(self):
        cfg = {**spreads.settings(), "high_vol_rules": {"enabled": True}}
        o = spreads.high_vol_sizing("cooling", cfg)
        self.assertEqual(o["risk_per_trade_pct"], cfg["risk_per_trade_pct"] * 0.5)
        self.assertEqual(o["short_delta"], [0.10, 0.15])
        self.assertEqual(spreads.HIGH_VOL_EFFECTIVE["cooling"], "SIDEWAYS")


class BacktestHelperTests(unittest.TestCase):
    legs = [{"strike": 25500, "type": "PE", "side": "short", "price": 40.0},
            {"strike": 25300, "type": "PE", "side": "long", "price": 7.0}]

    def test_stale_quote(self):
        sp = {"legs": self.legs}
        chain = [{"strike": 25500, "opt_type": "PE", "close": 0.05, "volume": 0},
                 {"strike": 25300, "opt_type": "PE", "close": 0.05, "volume": 0}]
        self.assertIn("no trades", spreads.stale_quote(sp, chain))
        chain[0]["volume"] = 120
        self.assertIsNone(spreads.stale_quote(sp, chain))
        self.assertIn("no price", spreads.stale_quote(sp, chain[:1]))

    def test_risk_points(self):
        self.assertEqual(spreads.risk_points({"strategy": "bull_put", "credit": 33, "width": 200}), 167)
        self.assertEqual(spreads.risk_points({"strategy": "bull_call", "credit": 80, "width": 200}), 80)

    def test_lot_size_from_chain(self):
        chain = [{"strike": 25500, "opt_type": "PE", "close": 40.0, "delta": -0.17, "oi": 1, "lot_size": 75},
                 {"strike": 25300, "opt_type": "PE", "close": 7.0, "delta": -0.08, "oi": 1, "lot_size": 75}]
        cfg = {**spreads.settings(), "lot_size_from_chain": True, "capital": 1e7}
        rule = {"wing": 200, "lot_size": 65}
        c = spreads._finish({"symbol": "NIFTY"}, chain, "bull_put", rule, cfg, "2025-01-30")
        self.assertTrue(c["ok"], c.get("reason"))
        self.assertEqual(c["lot_size"], 75)


class FakeHourly:
    def __init__(self, bars, prev_close):
        self._b, self._p = bars, prev_close

    def bars(self, symbol, day):
        return self._b, self._p


class HourlyMarkTests(unittest.TestCase):
    sp = {"symbol": "NIFTY", "expiry": "2026-12-08", "width": 200.0, "credit": 30.0, "strategy": "bull_put",
          "legs": [{"strike": 25500, "type": "PE", "side": "short", "price": 40.0},
                   {"strike": 25300, "type": "PE", "side": "long", "price": 10.0}]}
    prev = [{"strike": 25500, "opt_type": "PE", "iv": 0.14, "forward": 26000.0},
            {"strike": 25300, "opt_type": "PE", "iv": 0.15, "forward": 26000.0}]

    def test_intraday_fall_hits_the_stop_before_the_close(self):
        bars = [{"ts": "2026-12-02T09:15:00", "open": 26000, "high": 26010, "low": 25700, "close": 25720},
                {"ts": "2026-12-02T10:15:00", "open": 25720, "high": 25730, "low": 25400, "close": 25420},
                {"ts": "2026-12-02T11:15:00", "open": 25420, "high": 26100, "low": 25400, "close": 26050}]
        stop = lambda v: v >= 45.0
        hit = hourly_marks.first_hit(self.sp, "2026-12-02", self.prev, FakeHourly(bars, 26000), 0.065, stop)
        self.assertIsNotNone(hit)
        self.assertLessEqual(hit[0], "2026-12-02T11:15")     # by the 2nd bar's close, before the recovery
        self.assertGreaterEqual(hit[1], 45.0)
        self.assertLessEqual(hit[1], 200.0)

    def test_quiet_day_no_hit(self):
        bars = [{"ts": "2026-12-02T09:15:00", "open": 26000, "high": 26050, "low": 25980, "close": 26020}]
        hit = hourly_marks.first_hit(self.sp, "2026-12-02", self.prev, FakeHourly(bars, 26000), 0.065,
                                     lambda v: v >= 45.0)
        self.assertIsNone(hit)

    def test_missing_iv_or_bars_skips(self):
        self.assertIsNone(hourly_marks.first_hit(self.sp, "2026-12-02", self.prev[:1], FakeHourly([], 26000),
                                                 0.065, lambda v: True))

    def test_years_to_expiry_shrinks(self):
        a = hourly_marks._years_to_expiry(datetime(2026, 12, 2, 10), "2026-12-08")
        b = hourly_marks._years_to_expiry(datetime(2026, 12, 7, 15), "2026-12-08")
        self.assertGreater(a, b)
        self.assertGreater(b, 0)


class WidthCompareTests(unittest.TestCase):
    def test_default_widths(self):
        from backend.options.spread_research import DEFAULT_WIDTHS
        self.assertEqual(DEFAULT_WIDTHS["NIFTY"], [200, 300, 400])


if __name__ == "__main__":
    unittest.main()
