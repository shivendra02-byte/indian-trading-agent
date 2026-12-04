"""NR7 book (4 Dec 2026): the daily NR7 shortlist, the 1H trigger on spot, levels carried to the stock
future, the watchlist states, and the live flow into the journal. Synthetic bars, no network."""

import unittest
from datetime import date, datetime

from backend.signals import nr7
from tests._support import IsolatedStateTestCase
from tests.test_fno_scan import FakeQuoteKite
from tests.test_signals import make_bars

CFG = {**nr7.settings(), "lookback": 7, "atr_period": 14, "ema_fast": 20, "ema_slow": 50, "volume_days": 20,
       "max_range_atr": 1.0, "tight_range_atr": 0.35, "loose_range_atr": 0.8, "min_turnover_cr": 50,
       "full_liquidity_cr": 500, "weights": dict(nr7.DEFAULT_WEIGHTS), "stop_buffer_atr": 0.1,
       "max_stop_atr": 1.5, "max_extension_atr": 0.75, "min_rr": 2.0}


def nr7_daily(end=date(2026, 11, 20), n=70, price=100.0, last_range=0.6, inside=True, trend_up=True,
              volume=50_000_000, last_volume=None):
    """Daily bars with a 3-point range; the last bar's range is ``last_range`` (an NR7 when < 3)."""
    closes = [price + (0.05 * i if trend_up else 0) for i in range(n)]
    bars = make_bars(closes, end=end, volume=volume)
    for b in bars:
        b.update(high=b["close"] + 1.5, low=b["close"] - 1.5, open=b["close"])
    last = bars[-1]
    c = last["close"]
    lo = c - last_range / 2 if inside else c - 2.0
    last.update(high=c + last_range / 2, low=lo)
    if last_volume is not None:
        last["volume"] = last_volume
    return bars


class FindNr7Tests(unittest.TestCase):
    def test_narrowest_range_is_an_nr7_and_scored(self):
        out = nr7.find_nr7(nr7_daily(last_volume=20_000_000), CFG, turnover_cr=600)
        self.assertTrue(out["nr7"], out)
        self.assertTrue(out["inside_bar"])
        self.assertEqual(out["trend"], "up")
        self.assertLess(out["range_atr"], 0.35)
        self.assertEqual(out["factors"]["tightness"], 30)
        self.assertEqual(out["factors"]["volume_dryup"], 15)      # 0.4× the 20-day average
        self.assertEqual(out["score"], 100.0)

    def test_not_the_narrowest_is_not_an_nr7(self):
        out = nr7.find_nr7(nr7_daily(last_range=3.5, inside=False), CFG)
        self.assertFalse(out["nr7"])
        self.assertIn("not the narrowest", out["reason"])

    def test_too_wide_for_a_squeeze(self):
        out = nr7.find_nr7(nr7_daily(last_range=2.9), {**CFG, "max_range_atr": 0.5}, turnover_cr=600)
        self.assertFalse(out["nr7"])
        self.assertIn("not a squeeze", out["reason"])
        self.assertIsNotNone(out["score"])

    def test_short_history(self):
        self.assertFalse(nr7.find_nr7(nr7_daily(n=30), CFG)["nr7"])


WATCH = {"id": 1, "high": 101.0, "low": 100.0, "atr": 3.0}


def h(ts, close):
    return {"ts": ts, "open": close, "high": close + 0.2, "low": close - 0.2, "close": close}


class TriggerTests(unittest.TestCase):
    def test_long_and_short_triggers(self):
        t = nr7.trigger(WATCH, h("2026-11-23T09:15:00", 101.5), [], CFG)
        self.assertEqual((t["status"], t["direction"]), ("trigger", "long"))
        self.assertAlmostEqual(t["stop_spot"], 100.0 - 0.3)       # other side − 0.1 ATR
        self.assertAlmostEqual(t["risk_pct"], (101.5 - 99.7) / 101.5)
        s = nr7.trigger(WATCH, h("2026-11-23T09:15:00", 99.6), [], CFG)
        self.assertEqual((s["status"], s["direction"], s["stop_spot"]), ("trigger", "short", 101.3))

    def test_inside_the_range_is_nothing(self):
        self.assertEqual(nr7.trigger(WATCH, h("2026-11-23T10:15:00", 100.5), [], CFG)["status"], "none")

    def test_chasing_and_earlier_breakouts(self):
        far = nr7.trigger(WATCH, h("2026-11-23T09:15:00", 103.5), [], CFG)       # 0.83 ATR beyond the high
        self.assertEqual(far["status"], "reject")
        self.assertIn("chasing", far["reason"])
        old = nr7.trigger(WATCH, h("2026-11-23T11:15:00", 101.5), [h("2026-11-23T09:15:00", 99.5)], CFG)
        self.assertEqual(old["status"], "expired")

    def test_stop_too_wide(self):
        out = nr7.trigger({**WATCH, "low": 96.0}, h("2026-11-23T09:15:00", 101.5), [], CFG)
        self.assertEqual(out["status"], "reject")
        self.assertIn("ATR away", out["reason"])

    def test_futures_levels_keep_the_percentage_risk(self):
        lv = nr7.futures_levels("long", 102.0, 0.02, 2.0)
        self.assertEqual((lv["entry"], lv["stop"], lv["target"]), (102.0, 99.96, 106.08))
        sh = nr7.futures_levels("short", 100.0, 0.01, 2.0)
        self.assertEqual((sh["stop"], sh["target"]), (101.0, 98.0))


class Nr7LiveTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from unittest import mock as _mock
        _real = nr7.settings
        _p = _mock.patch.object(nr7, "settings", lambda: {**_real(), "enabled": True})   # retired live 4 Dec 2026
        _p.start()
        self.addCleanup(_p.stop)
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        from backend.marketdata.instruments import refresh_ban_list
        ensure_marketdata_tables()
        with self.db.get_db() as conn:
            conn.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-11-20"),
                (501, "NSE", "NSE", "LIQ", "LIQ", "EQ", None, 0, 1, 0.05, "2026-11-20"),
                (601, "NFO", "NFO-FUT", "LIQ26DECFUT", "LIQ", "FUT", "2026-12-29", 0, 500, 0.05, "2026-11-20")])
        self.daily = nr7_daily(last_volume=20_000_000)
        save_candles(501, "day", [{**b, "date": b["ts"]} for b in self.daily])
        save_candles(256265, "day", [{**b, "date": b["ts"]} for b in make_bars([20000.0] * 300)])
        refresh_ban_list(fetch=lambda: "Securities in Ban For Trade Date 23-NOV-2026:\n")

    def test_shortlist_then_1h_trigger_journals_a_futures_trade(self):
        from backend.journal.store import list_records
        from backend.marketdata.candles import save_candles
        out = nr7.run_shortlist(now=datetime(2026, 11, 20, 15, 50), notify=False)
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["detail"]["shortlisted"] if "detail" in out else out["shortlisted"], ["LIQ"])
        w = nr7.watchlist()[0]
        self.assertEqual((w["symbol"], w["status"], w["watch_until"]), ("LIQ", "watching", "2026-11-25"))   # 24 Nov was an NSE holiday
        self.assertEqual(len(nr7.watchlist(date(2026, 11, 23))), 1)
        self.assertEqual(nr7.watchlist(date(2026, 11, 20)), [])          # not watched on its own NR7 day

        hi = w["high"]
        save_candles(501, "60minute", [{**h("2026-11-23T09:15:00", hi + 0.5), "volume": 1000, "date": "2026-11-23T09:15:00"}])
        save_candles(601, "60minute", [{**h(f"2026-11-{d}T{t}:00", 104.0), "volume": 1000, "oi": 1,
                                        "date": f"2026-11-{d}T{t}:00"}
                                       for d in ("19", "20") for t in ("09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15")]
                    + [{**h("2026-11-23T09:15:00", 104.6), "volume": 1000, "oi": 1, "date": "2026-11-23T09:15:00"}])
        res = nr7.run_trigger(now=datetime(2026, 11, 23, 10, 20), client=FakeQuoteKite(spread=0.05))
        self.assertEqual(res["status"], "ok", res)
        self.assertEqual(res["triggers"], ["LIQ"], res)
        rec = list_records("setup = 'nr7'")[0]
        self.assertEqual((rec["segment"], rec["direction"], rec["decision"]), ("stock_futures", "long", "shortlisted"))
        self.assertEqual(rec["entry"], 104.6)
        self.assertLess(rec["stop"], rec["entry"])
        self.assertAlmostEqual(rec["target"] - rec["entry"], 2 * (rec["entry"] - rec["stop"]), places=1)
        self.assertEqual(rec["extra"]["nr7_signal_date"], "2026-11-20")
        self.assertEqual(rec["fill_until"], "2026-11-23T12:15:00")
        w = nr7.watchlist()[0]
        self.assertEqual((w["status"], w["direction"]), ("triggered", "long"))
        again = nr7.run_trigger(now=datetime(2026, 11, 23, 11, 20), client=FakeQuoteKite(spread=0.05), force=True)
        self.assertEqual(again["status"], "skipped")                       # nothing left to watch

    def test_expired_after_the_window(self):
        nr7.run_shortlist(now=datetime(2026, 11, 20, 15, 50), notify=False)
        self.assertEqual(nr7.expire_old(date(2026, 11, 26)), 1)
        self.assertEqual(nr7.watchlist()[0]["status"], "expired")

    def test_watchlist_alert_text(self):
        text = nr7.build_watchlist_alert(
            [{"rank": 1, "symbol": "LIQ", "inside_bar": True, "trend": "up", "high": 101, "low": 100,
              "range_atr": 0.2, "score": 90}], date(2026, 11, 20), [date(2026, 11, 23), date(2026, 11, 24)])
        self.assertIn("NR7-ID", text)
        self.assertIn("long above 101 / short below 100", text)


if __name__ == "__main__":
    unittest.main()
