"""Watchlist add/list: no blocking Yahoo lookup on add, names from the instrument master, prices from
stored daily candles, clear errors for symbols that aren't NSE trading symbols. No network."""

from __future__ import annotations

import unittest
from unittest import mock

from tests._support import IsolatedStateTestCase, csrf_headers, fresh_test_client, login


def _seed_master():
    from backend.db import get_db
    from backend.marketdata.store import ensure_marketdata_tables
    ensure_marketdata_tables()
    with get_db() as conn:
        conn.execute("INSERT INTO instruments (instrument_token, exchange, segment, tradingsymbol, name, "
                     "instrument_type, lot_size, tick_size, refreshed_on) VALUES "
                     "(738561, 'NSE', 'NSE', 'RELIANCE', 'RELIANCE INDUSTRIES', 'EQ', 1, 0.05, '2026-12-08')")
        for ts, close in (("2026-12-04T00:00:00", 1500.0), ("2026-12-07T00:00:00", 1530.0)):
            conn.execute("INSERT INTO candles (instrument_token, interval, ts, open, high, low, close, volume, oi) "
                         "VALUES (738561, 'day', ?, ?, ?, ?, ?, 1000, 0)", (ts, close, close, close, close))


class WatchlistTests(IsolatedStateTestCase, unittest.TestCase):
    def _post(self, client, ticker):
        return client.post("/api/watchlist", json={"ticker": ticker}, headers=csrf_headers(client))

    def test_add_never_calls_yahoo_and_uses_master_name_and_stored_price(self):
        with fresh_test_client() as client:
            login(client)
            _seed_master()
            with mock.patch("yfinance.Ticker", side_effect=AssertionError("no Yahoo")):
                r = self._post(client, " reliance ")
                self.assertEqual(r.status_code, 200, r.text)
                self.assertEqual(r.json()["ticker"], "RELIANCE")
                self.assertEqual(r.json()["name"], "RELIANCE INDUSTRIES")
                items = client.get("/api/watchlist").json()
            self.assertEqual(items[0]["price"], 1530.0)
            self.assertEqual(items[0]["change_percent"], 2.0)

    def test_unknown_symbol_is_rejected_with_a_reason_once_the_master_is_loaded(self):
        with fresh_test_client() as client:
            login(client)
            _seed_master()
            r = self._post(client, "RELIANSE")
            self.assertEqual(r.status_code, 400)
            self.assertIn("not an NSE trading symbol", r.json()["detail"])
            r = self._post(client, "tata motors")
            self.assertEqual(r.status_code, 400)
            self.assertIn("without spaces", r.json()["detail"])

    def test_add_works_before_kite_ever_logged_in(self):
        with fresh_test_client() as client:
            login(client)
            with mock.patch("backend.routers.watchlist._yahoo_price", return_value=None):
                r = self._post(client, "INFY")
                self.assertEqual(r.status_code, 200, r.text)
                items = client.get("/api/watchlist").json()
            self.assertEqual(items[0]["ticker"], "INFY")
            self.assertIsNone(items[0]["price"])


if __name__ == "__main__":
    unittest.main()
