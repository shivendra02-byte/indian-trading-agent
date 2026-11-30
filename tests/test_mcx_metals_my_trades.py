"""Copper, zinc and zinc mini for My futures trades (asked 30 Nov 2026): kept in the instrument
master with their ₹ per point, never scanned."""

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

    def test_not_scanned(self):
        from backend.marketdata.store import MCX_MY_TRADES_ONLY, MCX_UNDERLYINGS
        self.assertFalse(set(MCX_MY_TRADES_ONLY) & set(MCX_UNDERLYINGS))
        from datetime import date
        from backend.signals import fno
        with mock.patch.object(fno, "active_future", side_effect=lambda name, **k: _mcx(name, 1)):
            symbols = {t["symbol"] for t in fno._instruments("mcx", date(2026, 12, 1))}
        self.assertEqual(symbols, set(MCX_UNDERLYINGS))

if __name__ == "__main__":
    unittest.main()
