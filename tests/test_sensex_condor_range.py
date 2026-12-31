"""31 Dec 2026: a SENSEX condor's strikes are checked against the NIFTY range on SENSEX's own scale."""

from __future__ import annotations

import unittest
from datetime import date
from types import SimpleNamespace
from unittest import mock

from tests._support import IsolatedStateTestCase

RANGE = {"below": 25300.0, "above": 25900.0}
SIGNAL = {"direction": "range", "kind": "range_rejection", "invalid": RANGE, "signal_ts": "2026-12-21T10:15:00",
          "trigger_close": 25600.0}
CFG = {"regime_source": {"SENSEX": "NIFTY"}}


def condor(put: float, call: float) -> dict:
    return {"legs": [{"type": "PE", "side": "short", "strike": put}, {"type": "CE", "side": "short", "strike": call}]}


class SensexCondorRangeTests(IsolatedStateTestCase, unittest.TestCase):
    def check(self, symbol: str, spot: float, put: float, call: float) -> str:
        from backend.options import spread_v2 as v2, spreads
        with mock.patch.object(spreads, "build", return_value=(condor(put, call), "")), \
                mock.patch.object(v2, "wing_points", return_value=500):
            return v2.build([], "iron_condor", spot, CFG, v2.strike_range(symbol, SIGNAL, spot, CFG))[1]

    def test_nifty_is_unchanged(self):
        from backend.options.spread_v2 import strike_range
        self.assertIs(strike_range("NIFTY", SIGNAL, 25650.0, CFG), RANGE)
        self.assertEqual(self.check("NIFTY", 25600.0, 25100, 26300), "")
        self.assertIn("inside the range", self.check("NIFTY", 25600.0, 25400, 26300))

    def test_sensex_range_is_converted(self):       # 84,480 / 25,600 = 3.3 → 83,490–85,470
        self.assertEqual(self.check("SENSEX", 84480.0, 82800, 86200), "")
        self.assertIn("inside the range 83490–85470", self.check("SENSEX", 84480.0, 83600, 86200))
        self.assertIn("inside the range", self.check("SENSEX", 84480.0, 82800, 85400))
        self.assertEqual(SIGNAL["invalid"], {"below": 25300.0, "above": 25900.0})    # exits keep the NIFTY level

    def test_only_range_signals_have_a_range(self):
        from backend.options.spread_v2 import strike_range
        self.assertIsNone(strike_range("SENSEX", {"direction": "up", "invalid": 25300.0}, 84480.0, CFG))

    def test_range_signal_carries_its_close(self):
        from datetime import datetime
        from backend.options import spread_mtf, spread_v2 as v2
        bars = [{"ts": "2026-12-21T10:15:00", "open": 1.0, "high": 1.0, "low": 1.0, "close": 25600.0}]
        with mock.patch.object(spread_mtf, "range_rejection", return_value=({"kind": "range_rejection", "invalid": RANGE}, "")):
            out = v2.evaluate("2h_daily", "RANGE", bars, bars, bars, datetime(2026, 12, 21, 11, 16), v2.settings())
        self.assertEqual(out["signal"]["trigger_close"], 25600.0)

    def test_backtest_uses_the_days_close(self):
        from backend.options import spread_v2 as v2
        chain = [{"underlying": 84480.0, "lot_size": 20}]
        store = SimpleNamespace(expiries=lambda *a: ["2026-12-31"], chain=lambda *a: chain, vix_on=lambda *a: 12.0)
        live = SimpleNamespace(iv_percentile=lambda *a: 50.0, atm_iv=lambda *a: 0.12, is_debit=lambda s: False,
                               _blocked=lambda *a: None)
        seen = {}

        def build(chain, strategy, spot, cfg, rng=None):
            seen.update(rng)
            return None, "stop here"
        with mock.patch.object(v2, "build", side_effect=build):
            v2._backtest_candidate("SENSEX", date(2026, 12, 21), SIGNAL, "RANGE", v2.settings(), store, live,
                                   variant="2h_daily", ref_close=25344.0)
        self.assertAlmostEqual(seen["below"], 25300 * 84480 / 25344, places=2)
        self.assertAlmostEqual(seen["above"], 25900 * 84480 / 25344, places=2)


if __name__ == "__main__":
    unittest.main()
