"""A new MCX contract gets its long daily history by itself, and a market without enough history never loses its
open trade (24 Dec 2026: NATGASMINI dropped out of the EWMA book at its contract change)."""

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from tests._support import IsolatedStateTestCase

NOW = datetime(2026, 12, 24, 9, 0)
NEW = 777


class Kite:
    def __init__(self, fail=0):
        self.calls, self.fail = [], fail

    def historical_data(self, token, start, stop, interval, continuous=False, oi=False):
        self.calls.append((token, start, stop, continuous))
        if self.fail:
            self.fail -= 1
            raise RuntimeError("timeout")
        rows, d = [], start.replace(hour=0, minute=0, second=0, microsecond=0)
        while d < stop:
            if d.weekday() < 5:
                px = 100 + (d - datetime(2016, 1, 1)).days * 0.05
                rows.append({"date": d, "open": px, "high": px + 1, "low": px - 1, "close": px, "volume": 10})
            d += timedelta(days=1)
        return rows


class Base(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.marketdata.candles import sync_candles
        from backend.marketdata.store import ensure_marketdata_tables
        from backend.research import data
        ensure_marketdata_tables()
        data._LONG_TRIED.clear()
        self.addCleanup(data._LONG_TRIED.clear)
        for p in (mock.patch.object(data, "series_token",
                                    side_effect=lambda s: (NEW if s == "NATGASMINI" else None, True, "MCX")),
                  mock.patch.object(data._time, "sleep")):
            p.start()
            self.addCleanup(p.stop)
        self.data = data
        # what the live sync gives a contract that has just become the active one
        sync_candles(Kite(), NEW, "day", "MCX", 400, now=NOW, continuous=True, sleep=lambda s: None)


class FillTests(Base):
    def test_the_live_sync_alone_is_too_short_and_the_fill_mends_it(self):
        from backend.research import config as rcfg
        need = rcfg.strategy("trend_ewma").get("warmup_bars", 300) + 5
        self.assertLess(len(self.data.daily_bars("NATGASMINI")), need)
        kite = Kite()
        got = self.data.ensure_long_history(kite, now=NOW, sleep=lambda s: None)
        bars = self.data.daily_bars("NATGASMINI")
        self.assertGreater(got["filled"]["NATGASMINI"], 2000)
        self.assertTrue(all(c[3] for c in kite.calls))                         # continuous series
        self.assertLess(bars[0]["ts"][:10], "2017-02-01")
        self.assertEqual(len(bars), len({b["ts"] for b in bars}))
        self.assertEqual(len(self.data.segments(bars, 10)), 1)                 # joined without a hole
        kite.calls.clear()
        self.data._LONG_TRIED.clear()
        self.assertEqual(self.data.ensure_long_history(kite, now=NOW)["filled"], {})
        self.assertEqual(kite.calls, [])                                       # long enough: nothing asked again

    def test_a_failed_download_is_tried_again(self):
        kite = Kite(fail=1)
        self.assertEqual(self.data.ensure_long_history(kite, now=NOW)["errors"], ["NATGASMINI: RuntimeError"])
        self.assertIn("NATGASMINI", self.data.ensure_long_history(kite, now=NOW)["filled"])

    def test_it_runs_with_the_mcx_sync_only(self):
        from backend.marketdata import jobs
        with mock.patch.object(jobs, "build_sync_plan", return_value=[]):
            self.assertNotIn("long_history", jobs.candle_sync(Kite(), exchanges=("NSE",), now=NOW))
            got = jobs.candle_sync(Kite(), exchanges=("MCX",), now=NOW)
        self.assertIn("NATGASMINI", got["long_history"]["filled"])


class OpenTradeTests(Base):
    def test_an_open_trade_stays_and_you_are_told_once(self):
        from backend.research import journal, trend
        journal.sync("trend_ewma", [{"symbol": "NATGASMINI", "direction": "long", "entry_date": "2026-12-18",
                                     "entry_price": 280.0, "stop": 250.0, "status": "open"}], "2026-11-27")
        sent = []
        with mock.patch("backend.journal.panel._send", side_effect=lambda t: sent.append(t) or "sent"), \
                mock.patch("backend.research.alerts.notify", return_value={}):
            for _ in range(2):
                got = trend.live("trend_ewma", date(2026, 12, 24), "mcx")
        self.assertIn("NATGASMINI", got["short_history"])
        self.assertEqual([t["symbol"] for t in journal.list_trades("trend_ewma")], ["NATGASMINI"])
        self.assertEqual(len(sent), 1)
        self.assertIn("NATGASMINI", sent[0])

    def test_with_the_history_filled_the_book_follows_it_again(self):
        from backend.research import trend
        self.data.ensure_long_history(Kite(), now=NOW)
        _, states = trend.run_trades("trend_ewma", __import__("backend.research.config", fromlist=["x"]).strategy(
            "trend_ewma"), symbols=["NATGASMINI"])
        self.assertNotIn("short_history", states["NATGASMINI"])


if __name__ == "__main__":
    unittest.main()
