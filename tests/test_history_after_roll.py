"""29 Dec 2026: after a contract change a commodity's new contract had too few daily bars for the trend books."""

import unittest
from datetime import datetime, timedelta
from unittest import mock

from tests._support import IsolatedStateTestCase
from tests.test_mcx_daily_repair import DailyKite

NOW = datetime(2026, 12, 29, 9, 0)
TOKENS = {"GOLDM": 1, "NATGASMINI": 2, "ZINCMINI": 3}


def _rows(days):
    return [{"date": (NOW - timedelta(days=i)).replace(hour=0), "open": 1, "high": 1, "low": 1, "close": 1}
            for i in range(1, days) if (NOW - timedelta(days=i)).weekday() < 5]


class HistoryAfterRollTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.marketdata.candles import save_candles
        from backend.marketdata.store import ensure_marketdata_tables
        ensure_marketdata_tables()
        save_candles(1, "day", _rows(3650))
        save_candles(2, "day", _rows(400))

    def _run(self, kite):
        from backend.research import data
        with mock.patch.object(data, "MCX_RESEARCH", tuple(TOKENS)), \
                mock.patch.object(data, "series_token", side_effect=lambda s: (TOKENS[s], True, "MCX")):
            return data.extend_after_roll(kite, now=NOW, sleep=lambda s: None)

    def test_only_short_contracts_are_downloaded(self):
        from backend.marketdata.candles import count_stored
        self.assertLess(count_stored(2, "day"), 305)
        out = self._run(DailyKite())
        self.assertEqual(set(out), {"NATGASMINI", "ZINCMINI"})
        self.assertGreater(count_stored(2, "day"), 2000)
        self.assertGreater(count_stored(3, "day"), 2000)
        kite = DailyKite()
        self.assertEqual(self._run(kite), {})                  # nothing left to do the next morning
        self.assertEqual(kite.calls, [])

    def test_one_market_failing_does_not_stop_the_rest(self):
        class Broken(DailyKite):
            def historical_data(self, token, *a, **k):
                if token == 2:
                    raise ValueError("no data")
                return super().historical_data(token, *a, **k)
        out = self._run(Broken())
        self.assertEqual(out["NATGASMINI"], "error: ValueError")
        self.assertGreater(out["ZINCMINI"], 2000)

    def test_auto_tune_names_the_market_instead_of_leaving_it_out(self):
        from datetime import date

        from backend.autotune import runner
        note = {"NATGASMINI": {"note": "275 daily bars stored — download research history"}, "GOLDM": {}}
        with mock.patch("backend.research.trend.run_trades", return_value=([], note)), \
                mock.patch("backend.research.trend.daily_bars", return_value=[1]):
            out = runner._trend("trend_ewma", [{}], date(2018, 1, 1), date(2026, 12, 28), lambda *_: None)
        self.assertIsInstance(out[0], RuntimeError)
        self.assertIn("NATGASMINI (275 daily bars)", str(out[0]))


if __name__ == "__main__":
    unittest.main()
