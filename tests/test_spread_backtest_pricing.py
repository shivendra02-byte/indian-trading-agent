"""v2 spread backtest pricing repair (4 Dec 2026): untraded strikes at settlement, unpriced strikes from
the neighbours' IV, the wing at the nearest listed strike, clearer wing reasons, and the minimum-credit
option. Synthetic chains, no network."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from unittest import mock

from backend.options import black76, spread_v2 as v2, spreads
from tests._support import IsolatedStateTestCase
from tests.test_spread_v2 import model_chain, synthetic_history

F, T_DAYS, R, IV = 26000.0, 10, 0.065, 0.13


def row(strike, t, close=None, settle=None, volume=100, oi=5000, iv=None, delta=None):
    return {"strike": float(strike), "opt_type": t, "close": close, "settle": settle, "volume": volume, "oi": oi,
            "iv": iv, "delta": delta, "forward": F, "days_to_expiry": T_DAYS, "underlying": F}


def bs(strike, t, iv=IV):
    return round(black76.price(F, strike, T_DAYS / 365, R, iv, t), 2)


class RepairChainTests(unittest.TestCase):
    def test_untraded_uses_settlement_and_reprices_iv(self):
        stale = row(25500, "PE", close=99.0, settle=bs(25500, "PE"), volume=0)
        out = v2.repair_chain([stale], R)[0]
        self.assertEqual(out["priced_by"], "settle")
        self.assertEqual(out["close"], bs(25500, "PE"))
        self.assertAlmostEqual(out["iv"], IV, places=3)
        self.assertLess(out["delta"], 0)

    def test_unpriced_strike_gets_a_model_price_between_neighbours(self):
        chain = [row(25400, "PE", close=bs(25400, "PE")), row(25500, "PE"), row(25600, "PE", close=bs(25600, "PE"))]
        chain[0]["iv"], chain[2]["iv"] = IV, IV
        out = {r["strike"]: r for r in v2.repair_chain(chain, R)}
        mid = out[25500.0]
        self.assertEqual(mid["priced_by"], "model")
        self.assertAlmostEqual(mid["close"], bs(25500, "PE"), delta=0.05)
        self.assertIsNotNone(mid["delta"])

    def test_traded_rows_untouched_and_missing_volume_counts_as_traded(self):
        r0 = row(26000, "CE", close=150.0, volume=None, iv=0.12, delta=0.5)
        out = v2.repair_chain([r0], R)[0]
        self.assertEqual((out["priced_by"], out["close"], out["iv"]), ("trade", 150.0, 0.12))


class NearestWingTests(unittest.TestCase):
    CFG = {"short_delta": [0.15, 0.25], "min_oi": 0, "min_credit_ratio": 0.05, "min_credit_ratio_single": 0.05}

    def chain(self):
        # 50-point strikes near the money, only 100-point strikes further out (as listed by the exchange)
        out = []
        for k in [25300, 25400, 25500, 25550, 25600, 25650, 25700]:
            p = bs(k, "PE")
            out.append(row(k, "PE", close=p, iv=IV, delta=black76.greeks(F, k, T_DAYS / 365, R, IV, "PE")["delta"]))
        return out

    def test_missing_wing_strike_is_named(self):
        built, why = spreads.build(self.chain(), "bull_put", {"wing": 200}, self.CFG)
        short = spreads.pick_short(self.chain(), "PE", self.CFG["short_delta"], 0)
        if (short["strike"] - 200) % 100:          # a 50-point short: its 200-point wing is not listed
            self.assertIsNone(built)
            self.assertIn("strike not listed", why)

    def test_nearest_listed_wing_is_used_with_its_real_width(self):
        chain = self.chain()
        built, why = spreads.build(chain, "bull_put", {"wing": 200, "nearest_wing": True}, self.CFG)
        self.assertIsNotNone(built, why)
        short, long = built["legs"][0]["strike"], built["legs"][1]["strike"]
        self.assertEqual(built["width"], short - long)
        self.assertTrue(100 <= built["width"] <= 300)

    def test_live_build_unchanged_without_the_flag(self):
        chain = self.chain() + [row(25350, "PE", close=bs(25350, "PE")), row(25450, "PE", close=bs(25450, "PE"))]
        built, _ = spreads.build(chain, "bull_put", {"wing": 200}, self.CFG)
        self.assertEqual(built["width"], 200.0)


class SkipAndPricingTests(unittest.TestCase):
    def test_skip_reason_keeps_the_kind_of_wing_problem(self):
        self.assertEqual(v2.skip_reason("bull_put: no PE 25300 for the wing (strike not listed)"),
                         "bull_put: no PE # for the wing (strike not listed)")
        self.assertEqual(v2.skip_reason("iron_condor: no priced CE 26800 for the wing (no price)"),
                         "iron_condor: no priced CE # for the wing (no price)")

    def test_pricing_counts(self):
        trades = [{"legs": [{"priced_by": "trade"}, {"priced_by": "trade"}]},
                  {"legs": [{"priced_by": "trade"}, {"priced_by": "settle"}]},
                  {"legs": [{"priced_by": "model"}, {"priced_by": "settle"}]}]
        self.assertEqual(v2.pricing_counts(trades), {"all_traded": 1, "with_settle_leg": 1, "with_model_leg": 1})


class BacktestOptionTests(IsolatedStateTestCase, unittest.TestCase):
    def run_bt(self, **kw):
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
            return v2.backtest(days[0], days[-1], variants=["2h"], data={"NIFTY": hist}, symbols=["NIFTY"], **kw)

    def test_settings_reported_and_min_credit_applied(self):
        res = self.run_bt(min_credit_ratio_single=0.10, repair_prices=False)
        self.assertEqual(res["settings"], {"min_credit_ratio_single": 0.10, "repair_prices": False})
        self.assertIn("pricing", res["variants"][0])
        self.assertTrue(any("as stored" in x for x in res["limitations"]))
        res2 = self.run_bt()
        self.assertEqual(res2["settings"]["min_credit_ratio_single"], v2.settings()["min_credit_ratio_single"])
        self.assertTrue(res2["settings"]["repair_prices"])
        self.assertGreaterEqual(res2["variants"][0]["all"]["trades"], res["variants"][0]["all"]["trades"] - 1)


if __name__ == "__main__":
    unittest.main()
