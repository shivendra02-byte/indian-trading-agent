"""Copper, zinc and zinc mini for My futures trades (asked 30 Nov 2026): kept in the instrument
master with their ₹ per point. COPPER and ZINC are never scanned; ZINCMINI is scanned like the other
MCX minis from 3 Dec 2026."""

import unittest
from unittest import mock

from tests._support import IsolatedStateTestCase


def _mcx(name, token, lot=1):
    return {"segment": "MCX-FUT", "exchange": "MCX", "name": name, "tradingsymbol": f"{name}26DECFUT",
            "instrument_token": token, "instrument_type": "FUT", "expiry": "2026-12-31", "lot_size": lot}


class McxMetalsTests(IsolatedStateTestCase, unittest.TestCase):
    def test_master_keeps_copper_and_zinc(self):
        from backend.marketdata.instruments import select_rows
        nfo = [{"segment": "NFO-FUT", "name": f"S{i}", "instrument_token": i} for i in range(120)]
        mcx = [_mcx(n, 500 + i) for i, n in enumerate(["GOLDM", "COPPER", "ZINC", "ZINCMINI", "LEAD"])]
        kept = {r["name"] for r in select_rows(nfo, [], mcx) if r["segment"] == "MCX-FUT"}
        self.assertEqual(kept, {"GOLDM", "COPPER", "ZINC", "ZINCMINI"})

    def test_point_values(self):
        from backend.my_trades import _point_value
        self.assertEqual(_point_value("MCX", "COPPER", 1), 2500.0)    # 2,500 kg a lot
        self.assertEqual(_point_value("MCX", "ZINC", 1), 5000.0)      # 5 MT
        self.assertEqual(_point_value("MCX", "ZINCMINI", 1), 1000.0)  # 1 MT

    def test_contracts_listed_for_my_trades(self):
        from backend import my_trades
        rows = [_mcx("ZINCMINI", 777)]
        with mock.patch("backend.marketdata.instruments.futures_for", return_value=rows), \
                mock.patch("backend.marketdata.instruments.active_future", return_value=rows[0]):
            out = my_trades.contracts("zincmini", "MCX")
        self.assertEqual((out[0]["contract"], out[0]["point_value"], out[0]["active"]),
                         ("ZINCMINI26DECFUT", 1000.0, True))

    def test_copper_and_big_zinc_not_scanned_zincmini_is(self):
        from backend.marketdata.store import MCX_MY_TRADES_ONLY, MCX_UNDERLYINGS
        self.assertFalse(set(MCX_MY_TRADES_ONLY) & set(MCX_UNDERLYINGS))
        self.assertIn("ZINCMINI", MCX_UNDERLYINGS)
        self.assertNotIn("ZINC", MCX_UNDERLYINGS)
        self.assertNotIn("COPPER", MCX_UNDERLYINGS)
        from datetime import date
        from backend.signals import fno
        with mock.patch.object(fno, "active_future", side_effect=lambda name, **k: _mcx(name, 1)):
            symbols = {t["symbol"] for t in fno._instruments("mcx", date(2026, 12, 1))}
        self.assertEqual(symbols, set(MCX_UNDERLYINGS))
        self.assertIn("ZINCMINI", symbols)


class ZincMiniScanTests(IsolatedStateTestCase, unittest.TestCase):
    """3 Dec 2026: ZINCMINI gets the same data and rules as the other MCX minis."""

    def test_sync_plan_pulls_hourly_and_continuous_daily(self):
        from datetime import date
        from backend.marketdata import jobs
        fut = _mcx("ZINCMINI", 4242)

        def active(name, segment=None, today=None):
            return fut if name == "ZINCMINI" else None

        with mock.patch.object(jobs, "active_future", side_effect=active), \
                mock.patch.object(jobs, "spot_instrument", return_value=None), \
                mock.patch.object(jobs, "fno_universe", return_value=[]):
            plan = jobs.build_sync_plan(date(2026, 12, 3))
        zinc = {(p["interval"], bool(p.get("continuous"))) for p in plan if p.get("token") == 4242}
        self.assertIn(("60minute", False), zinc)
        self.assertIn(("day", True), zinc)

    def test_sizing_uses_one_mt_lot(self):
        from backend.decision.config import get_config
        self.assertEqual(get_config().instrument("mcx").model_extra["value_per_point"]["ZINCMINI"], 1000)

    def test_no_us_event_window(self):
        from datetime import datetime
        from backend.signals.events import mcx_event_block
        # a Wednesday evening (crude's EIA window) and a US CPI-style evening: zinc is never blocked
        self.assertEqual(mcx_event_block("ZINCMINI", datetime(2026, 12, 2, 20, 0)), (False, ""))
        self.assertTrue(mcx_event_block("CRUDEOILM", datetime(2026, 12, 2, 20, 0))[0])


if __name__ == "__main__":
    unittest.main()
