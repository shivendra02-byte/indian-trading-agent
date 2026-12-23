"""23 Dec 2026: a contract roll must not look like a price move in the hourly research series."""

import unittest
from datetime import datetime, timedelta
from unittest import mock

from tests._support import IsolatedStateTestCase

OLD, NEW = "NATGASMINI26DECFUT", "NATGASMINI27JANFUT"


class RollGapTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.db import ensure_db, get_db
        from backend.marketdata.store import ensure_marketdata_tables
        from backend.research import intraday
        ensure_db()
        ensure_marketdata_tables()
        intraday.ensure_table()
        self.get_db, self.intraday = get_db, intraday
        with get_db() as conn:
            for token, sym, exp in ((1, OLD, "2026-12-28"), (2, NEW, "2027-01-26")):
                conn.execute("INSERT INTO mcx_contracts (instrument_token, name, tradingsymbol, expiry, first_seen) "
                             "VALUES (?, 'NATGASMINI', ?, ?, '2026-11-01')", (token, sym, exp))

    def store(self, per_contract=600, tail=30, overlap=True):
        """A calm market: the old contract around 335, then the new one 32 lower."""
        ts, bars = datetime(2026, 11, 2, 9), []
        while len(bars) < per_contract + tail:
            if ts.weekday() < 5 and 9 <= ts.hour <= 22:
                bars.append(ts.isoformat())
            ts += timedelta(hours=1)
        def row(i, base):
            c = base + (1.0 if i % 2 else -1.0)
            return (c - 0.5, c + 2, c - 2, c)
        with self.get_db() as conn:
            for i, t in enumerate(bars):
                new = i >= per_contract
                o, h, l, c = row(i, 303.0 if new else 335.0)
                conn.execute("INSERT INTO research_hourly_bars VALUES ('NATGASMINI', ?, ?, ?, ?, ?, 10, ?)",
                             (t, o, h, l, c, NEW if new else OLD))
        if overlap:
            from backend.marketdata.candles import save_candles
            t = datetime.fromisoformat(bars[per_contract - 1])
            for token, base in ((1, 335.0), (2, 303.0)):
                o, h, l, c = row(per_contract - 1, base)
                save_candles(token, "60minute", [{"date": t, "open": o, "high": h, "low": l, "close": c, "volume": 1}])
        return bars

    def test_older_bars_move_to_the_new_contract(self):
        self.store()
        bars = self.intraday.hourly_bars("NATGASMINI")
        self.assertAlmostEqual(bars[-1]["close"], 304.0)                   # the active contract: unchanged
        self.assertTrue(all(300 < b["close"] < 306 for b in bars))         # no jump anywhere
        rolls = self.intraday.roll_adjust(self.intraday._recorded("NATGASMINI", 6000))[1]
        self.assertEqual([(r["from"], r["to"], r["shift"], r["measured"]) for r in rolls], [(OLD, NEW, -32.0, True)])

    def test_no_common_hour_still_removes_the_gap(self):
        self.store(overlap=False)
        self.assertTrue(all(298 < b["close"] < 308 for b in self.intraday.hourly_bars("NATGASMINI")))

    def test_a_roll_opens_no_short(self):
        self.store()
        from backend.research import config as rcfg
        p = rcfg.strategy("trend_4h")
        with mock.patch.object(self.intraday, "roll_adjust", side_effect=lambda rows: (rows, [])):
            before = self.intraday.run_symbol("trend_4h", "NATGASMINI", p)[0]
        fixed = self.intraday.run_symbol("trend_4h", "NATGASMINI", p)[0]
        self.assertTrue([t for t in before if t["direction"] == "short"], "the old series should show the bug")
        self.assertEqual([t for t in fixed if t["direction"] == "short"], [])

    def test_stop_alert_compares_in_the_new_contracts_prices(self):
        from backend.research import alerts
        alerts.ensure_table()
        with self.get_db() as conn:
            conn.execute("INSERT INTO research_alerts (strategy, ref, kind, level, text, sent_at) "
                         "VALUES ('trend_4h', 'k', 'stop', 345.0, '', '2026-12-18 10:00:00')")
            conn.execute("INSERT INTO research_alerts (strategy, ref, kind, level, text, sent_at) "
                         "VALUES ('trend_4h', 'k', 'entry', NULL, '', '2026-12-17 10:00:00')")
        def notify(stop_now):
            t = {"symbol": "NATGASMINI", "direction": "short", "entry_date": "2026-12-21", "entry_price": 320.0,
                 "stop": 330.0, "status": "open", "pnl_r": 1.0, "key": "k",
                 "extra": {"stop_now": stop_now, "last_close": 300.0,
                           "rolls": [{"ts": "2026-12-22T09:00:00", "from": OLD, "to": NEW, "shift": -32.0}]}}
            return alerts.notify("trend_4h", {"instruments": ["NATGASMINI"], "alerts": {"from": "2026-12-21"}},
                                 trades=[t], ctx_for=lambda s: {"pv": 250, "contract": NEW}, bars_for=lambda s: [],
                                 send=lambda text: self.texts.append(text) or "sent", open_elsewhere=[])
        self.texts = []
        self.assertEqual(notify(313.0)["sent"], 0)        # 345 - 32: only the contract changed
        self.assertEqual(notify(309.0)["sent"], 1)
        self.assertIn("313.00 → 309.00", self.texts[0])
        self.assertIn(NEW, self.texts[0])


if __name__ == "__main__":
    unittest.main()
