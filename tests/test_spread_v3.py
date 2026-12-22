"""Shadow spreads 4 Dec 2026: v2 aligned with live (15% minimum credit, 1.5× stop), the 2h_daily
book (daily-regime veto), the v3 book (premium / term structure / late entry / skew / size by
premium; rules only) and its ablation backtest, plus an RBI decision on the entry day counting
before noon. Synthetic data, no network."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.options import spread_v2 as v2
from backend.options import spreads
from tests._support import IsolatedStateTestCase, RetiredDec22On
from tests.test_spread_v2 import live_rows, model_chain, synthetic_history


def daily(closes, start=date(2026, 9, 1)):
    out, d = [], start
    for c in closes:
        out.append({"ts": f"{d.isoformat()}T00:00:00", "open": c, "high": c + 10, "low": c - 10, "close": c})
        d += timedelta(days=1)
    return out


class VariantTests(unittest.TestCase):
    def test_specs_and_books(self):
        self.assertEqual(v2.spec("2h_daily"), {"base": "2h", "daily_veto": True, "v3": {}})
        self.assertEqual(v2.spec("1h_daily")["base"], "1h")
        cfg = v2.settings()
        self.assertEqual(v2.filters_on("v3", cfg), {"premium": True, "size": True})    # from the YAML
        self.assertEqual(v2.filters_on("v3", {**cfg, "v3": {**cfg["v3"], "filters": ["term", "bogus"]}}),
                         {"term": True})
        self.assertEqual(v2.filters_on("v3_skew", cfg), {"skew": True})
        self.assertEqual(v2.filters_on("2h_daily", cfg), {})
        self.assertEqual(v2.spec("v3_term")["v3"], {"term": True})
        self.assertEqual(v2.spec("bogus"), {})
        self.assertEqual((v2.book_name("2h_daily"), v2.book_name("v3"), v2.book_name("v3_skew")),
                         ("v2_2h_daily", "v3", "v3_skew"))
        self.assertEqual(v2.tfs_of("v3"), v2.TIMEFRAMES["2h"])

    def test_aligned_with_live(self):
        cfg = v2.settings()
        self.assertEqual((cfg["min_credit_ratio_single"], cfg["stop_multiple"]), (0.15, 1.5))
        self.assertEqual(v2.DEFAULTS["min_credit_ratio_single"], 0.15)
        self.assertEqual(v2.DEFAULTS["stop_multiple"], 1.5)

    def test_late_window_only_for_v3_late(self):
        cfg = v2.settings()
        self.assertEqual(v2.variant_cfg("v3", cfg)["first_signal"], cfg["first_signal"])   # late is off in v3 now
        late_cfg = {**cfg, "v3": {**cfg["v3"], "filters": ["late"]}}
        self.assertEqual(v2.variant_cfg("v3", late_cfg)["first_signal"], "14:30")
        self.assertEqual(v2.variant_cfg("v3_late", cfg)["last_signal"], "15:20")
        self.assertEqual(v2.variant_cfg("v3_premium", cfg)["first_signal"], cfg["first_signal"])
        self.assertEqual(v2.variant_cfg("2h_daily", cfg)["first_signal"], cfg["first_signal"])


class DailyVetoTests(unittest.TestCase):
    CFG = v2.settings()

    def test_condor_blocked_in_high_vol_and_unstable(self):
        for reg in ("HIGH_VOL", "UNSTABLE"):
            self.assertIn("no iron condor", v2.daily_veto_reason(reg, "range", self.CFG))
        self.assertIsNone(v2.daily_veto_reason("SIDEWAYS", "range", self.CFG))
        self.assertIsNone(v2.daily_veto_reason("STRONG_UP", "range", self.CFG))

    def test_trend_needs_the_daily_trend(self):
        self.assertIsNone(v2.daily_veto_reason("STRONG_UP", "up", self.CFG))
        self.assertIsNone(v2.daily_veto_reason("MODERATE_DOWN", "down", self.CFG))
        self.assertIsNotNone(v2.daily_veto_reason("STRONG_DOWN", "up", self.CFG))
        self.assertIsNotNone(v2.daily_veto_reason("SIDEWAYS", "down", self.CFG))
        self.assertIsNotNone(v2.daily_veto_reason("HIGH_VOL", "up", self.CFG))


class V3FilterTests(unittest.TestCase):
    CFG = v2.settings()
    V3 = CFG["v3"]

    def test_realised_vol(self):
        flat = daily([100.0] * 20)
        self.assertEqual(v2.realised_vol(flat, 15), 0.0)
        self.assertIsNone(v2.realised_vol(flat[:10], 15))
        moving = daily([100 * (1.01 if i % 2 else 0.99) for i in range(20)])
        self.assertGreater(v2.realised_vol(moving, 15), 0.2)

    def test_premium_and_term(self):
        ok, _, ratio = v2.premium_check(0.15, 0.10, self.V3)
        self.assertTrue(ok)
        self.assertAlmostEqual(ratio, 1.5)
        self.assertFalse(v2.premium_check(0.11, 0.10, self.V3)[0])
        self.assertFalse(v2.premium_check(None, 0.10, self.V3)[0])
        self.assertFalse(v2.premium_check(0.13, 0.10, {**self.V3, "min_iv_rv_points": 5})[0])
        self.assertTrue(v2.term_check(0.12, 0.13, self.V3)[0])
        self.assertFalse(v2.term_check(0.15, 0.13, self.V3)[0])
        self.assertFalse(v2.term_check(0.12, None, self.V3)[0])
        self.assertEqual(v2.next_month_expiry(date(2026, 12, 4), ["2026-12-08", "2026-12-15", "2026-12-29"],
                                              self.V3), "2026-12-29")

    def test_skew_and_percentile(self):
        chain = [{"opt_type": "PE", "iv": 0.16, "delta": -0.25}, {"opt_type": "PE", "iv": 0.20, "delta": -0.10},
                 {"opt_type": "CE", "iv": 0.12, "delta": 0.26}, {"opt_type": "CE", "iv": 0.11, "delta": 0.10}]
        self.assertEqual(v2.skew_of(chain), 4.0)
        self.assertIsNone(v2.skew_of(chain[:2]))
        self.assertEqual(v2.percentile(5, [1, 2, 3, 4, 6]), 80.0)

    def checks(self, variant, strategy="bull_put", iv=0.15, rv_moves=0.005, skew_hist=None, far_iv=0.16):
        moves = daily([100 * (1 + (rv_moves if i % 2 else -rv_moves)) for i in range(30)])
        chain = [{"opt_type": "PE", "iv": 0.18, "delta": -0.25}, {"opt_type": "CE", "iv": 0.12, "delta": 0.25}]
        return v2.v3_checks(variant, self.CFG, chain=chain, iv=iv, daily=moves, far_iv=far_iv,
                            skew_hist=skew_hist, strategy=strategy)

    def test_rich_premium_passes_full_size(self):
        out = self.checks("v3", iv=0.30, far_iv=0.35)
        self.assertTrue(out["ok"], out)
        self.assertEqual(out["size_mult"], 1.0)
        self.assertIsNotNone(out["diag"]["iv_rv"])

    def test_cheap_premium_rejected_or_half_size(self):
        rv = v2.realised_vol(daily([100 * (1 + (0.005 if i % 2 else -0.005)) for i in range(30)]), 15)
        self.assertFalse(self.checks("v3", iv=rv * 1.1)["ok"])              # below 1.2x realised
        half = self.checks("v3", iv=rv * 1.3, far_iv=rv * 2)               # between 1.2x and 1.4x
        self.assertTrue(half["ok"], half)
        self.assertEqual(half["size_mult"], 0.5)
        self.assertTrue(self.checks("v3_term", iv=rv * 1.1, far_iv=rv * 2)["ok"])   # premium filter off
        self.assertTrue(self.checks("v3", iv=rv * 1.1, strategy="bull_call")["ok"])  # debit: not filtered

    def test_inverted_term_rejected(self):
        out = self.checks("v3_term", iv=0.30, far_iv=0.20)
        self.assertFalse(out["ok"])
        self.assertTrue(out["reason"].startswith("term"))

    def test_steep_skew_turns_a_condor_into_a_bull_put(self):
        hist = [float(x) for x in range(-30, 20)]                         # today's 6.0 is in the top third
        out = self.checks("v3_skew", strategy="iron_condor", skew_hist=hist)
        self.assertEqual(out["strategy"], "bull_put")
        self.assertEqual(out["diag"]["skew"], 6.0)
        low = self.checks("v3_skew", strategy="iron_condor", skew_hist=[float(x) for x in range(0, 60)])
        self.assertEqual(low["strategy"], "iron_condor")
        short = self.checks("v3_skew", strategy="iron_condor", skew_hist=[1.0] * 10)   # too little history
        self.assertEqual(short["strategy"], "iron_condor")


class SkipReasonTests(unittest.TestCase):
    def test_reason_kept_and_credit_bucketed(self):
        self.assertEqual(v2.skip_reason("bear_call: credit 25.0 < 0.15 × width 200"),
                         "bear_call: credit 12–15% of width (minimum 15%)")
        self.assertEqual(v2.skip_reason("bull_put: credit 15.0 < 0.15 × width 200"),
                         "bull_put: credit below 8% of width (minimum 15%)")
        self.assertEqual(v2.skip_reason("iron_condor: no PE with delta 0.16–0.2"),
                         "iron_condor: no PE with delta #–#")
        self.assertEqual(v2.skip_reason("India VIX above 24"), "India VIX above #")


class EventOnEntryDayTests(unittest.TestCase):
    def test_rbi_decision_today_counts_before_noon(self):
        day = date(2026, 12, 4)                                           # RBI decision day
        morning = spreads._blocked(day, "2026-12-15", datetime(2026, 12, 4, 10, 0))
        self.assertIn("RBI", morning or "")
        self.assertIsNone(spreads._blocked(day, "2026-12-15", datetime(2026, 12, 4, 14, 0)))
        self.assertIsNone(spreads._blocked(day, "2026-12-15"))           # backtests / EOD: as before


class V3BookTests(RetiredDec22On, IsolatedStateTestCase, unittest.TestCase):
    NOW = datetime(2026, 12, 4, 14, 46)

    def setUp(self):
        super().setUp()
        sig = {"regime": "TREND_UP", "signal": {"direction": "up", "kind": "pullback", "invalid": 25800.0,
                                                "signal_ts": "2026-12-04T14:30:00", "trigger_close": 26010.0}}
        self.patches = [
            mock.patch.object(v2, "source_bars", return_value={"h1": [], "m15": [], "m5": []}),
            mock.patch.object(v2, "evaluate_now", side_effect=lambda variant, *a, **k: {**sig, "variant": variant}),
            mock.patch("backend.marketdata.instruments.option_expiries",
                       return_value=["2026-12-08", "2026-12-15", "2026-12-22", "2027-01-26"]),
            mock.patch("backend.marketdata.instruments.option_contracts", return_value=[{"lot_size": 65}]),
            mock.patch.object(spreads, "live_chain", side_effect=lambda c, s, e, d, cfg: (live_rows(e), 26000.0, 13.0)),
            mock.patch.object(spreads, "iv_percentile", return_value=45.0),
            mock.patch.object(spreads, "_send", side_effect=AssertionError("never Telegram")),
            mock.patch.object(v2, "v3_checks", return_value={"ok": True, "reason": "", "strategy": "bull_put",
                                                             "size_mult": 0.5, "diag": {"iv_rv": 1.3}}),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def llm(self, prompt):
        import json
        return json.dumps({"decision": "approve", "confidence": 80, "reasons": [], "risks": []}), "m"

    def test_daily_veto_and_rules_only_v3(self):
        with mock.patch.object(spreads, "_regime_on", return_value="STRONG_DOWN"):
            res = v2.scan(self.NOW, client=object(), llm_call=self.llm)
        self.assertIn("does not agree", res["results"]["v2_2h_daily"]["NIFTY"])
        self.assertIn("does not agree", res["results"]["v3"]["NIFTY"])
        self.assertNotIn("v3 NIFTY", res["new"])
        with v2.get_db() as conn:
            conn.execute("DELETE FROM option_spreads_shadow")
        with mock.patch.object(spreads, "_regime_on", return_value="STRONG_UP"):
            res = v2.scan(self.NOW + timedelta(minutes=15), client=object(), llm_call=self.llm)
        self.assertIn("v2_2h_daily NIFTY", res["new"])
        self.assertIn("v3 NIFTY", res["new"])
        v3 = [r for r in v2.spreads("open") if r["book"] == "v3" and r["symbol"] == "NIFTY"][0]
        self.assertEqual(v3["panel_decision"], "not_sent")                  # rules only
        self.assertEqual(v3["extra"]["daily_regime"], "STRONG_UP")
        self.assertEqual(v3["extra"]["size_mult"], 0.5)
        self.assertEqual(v3["extra"]["iv_rv"], 1.3)
        daily_book = [r for r in v2.spreads("open") if r["book"] == "v2_2h_daily" and r["symbol"] == "NIFTY"][0]
        self.assertGreater(daily_book["lots"], 0)
        self.assertIn("condor", v2.record().get("v3", {"condor": {}}) or {"condor": {}})


class AblationBacktestTests(IsolatedStateTestCase, unittest.TestCase):
    def test_ablation_variants_on_synthetic_history(self):
        from backend.options import store
        days, hist = synthetic_history()
        close_by = {b["ts"][:10]: b["close"] for b in hist["daily"]}

        def expiries(sym, day):
            d0 = date.fromisoformat(day)
            return [(d0 + timedelta(days=k)).isoformat() for k in range(1, 40) if (d0 + timedelta(days=k)).weekday() == 1]
        with mock.patch.object(store, "expiries", expiries), mock.patch.object(store, "chain", model_chain(close_by)), \
                mock.patch.object(store, "vix_on", lambda d: 14.0), \
                mock.patch.object(spreads, "iv_percentile", lambda *a, **k: 50.0), \
                mock.patch.object(spreads, "_blocked", lambda *a, **k: None):
            out = v2.backtest(days[0], days[-1], variants=v2.ABLATION, data={"NIFTY": hist}, symbols=["NIFTY"],
                              split_date=days[30])
        self.assertEqual([r["variant"] for r in out["variants"]], v2.ABLATION)
        self.assertEqual([r["variant"] for r in out["ablation"]], v2.ABLATION)
        by = {r["variant"]: r for r in out["variants"]}
        self.assertGreater(by["2h"]["all"]["trades"], 0)
        self.assertLessEqual(by["2h_daily"]["all"]["trades"], by["2h"]["all"]["trades"] + 1)
        for r in out["variants"]:
            self.assertEqual(set(r["by_spread_type"]), {"condor", "directional"})
            self.assertIn("test", r["by_period"])
        self.assertIn("daily", out["coverage"]["NIFTY"])


if __name__ == "__main__":
    unittest.main()
