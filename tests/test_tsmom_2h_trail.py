"""2H trailing stop for the GOLDM / SILVERM time-series momentum book (live 11 Dec 2026)."""

from __future__ import annotations

import unittest
from datetime import date
from unittest import mock

TRAIL = {"timeframe": "2h", "atr_period": 14, "atr_mult": 3.0, "start_r": 1.0}


def _pos(entry=100.0, risk=10.0, direction="long", target=None):
    return {"direction": direction, "entry_price": entry, "stop": entry - risk if direction == "long" else entry + risk,
            "_risk_pts": risk, "target": target, "mfe_r": 0.0, "mae_r": 0.0, "extra": {}}


def _bar(ts, o, h, l, c, atr=2.0, complete=True):
    return {"ts": ts, "open": o, "high": h, "low": l, "close": c, "atr": atr, "complete": complete}


class TrailDayTests(unittest.TestCase):
    def test_no_trail_before_one_r(self):
        from backend.research.trend import trail_2h_day
        pos = _pos()
        hit, stop = trail_2h_day(pos, [_bar("2026-12-10T09:00:00", 100, 106, 99, 105)], 90.0, TRAIL)
        self.assertIsNone(hit)
        self.assertEqual(stop, 90.0)                       # +0.5R: the initial stop stands

    def test_trails_behind_completed_close_and_never_loosens(self):
        from backend.research.trend import trail_2h_day
        pos = _pos()
        bars = [_bar("2026-12-10T09:00:00", 100, 112, 100, 111),     # +1.1R → 111 - 6 = 105
                _bar("2026-12-10T11:00:00", 111, 111, 107, 108),     # 108 - 6 = 102 < 105: kept
                _bar("2026-12-10T13:00:00", 108, 120, 108, 119, complete=False)]   # forming: no move
        hit, stop = trail_2h_day(pos, bars, 90.0, TRAIL)
        self.assertIsNone(hit)
        self.assertEqual(stop, 105.0)
        self.assertEqual(pos["extra"]["stop_by"], "2h_trail")

    def test_stop_only_tested_after_it_moved(self):
        from backend.research.trend import trail_2h_day
        pos = _pos()
        # the low of 104 comes in the bar BEFORE the stop moves to 105 → no exit there;
        # the next bar trades through 105 → trailing stop.
        bars = [_bar("2026-12-10T09:00:00", 100, 112, 104, 111),
                _bar("2026-12-10T11:00:00", 111, 111, 103, 104)]
        hit, stop = trail_2h_day(pos, bars, 90.0, TRAIL)
        self.assertEqual(hit, (105.0, "trailing_stop"))

    def test_short_trails_down(self):
        from backend.research.trend import trail_2h_day
        pos = _pos(direction="short")
        hit, stop = trail_2h_day(pos, [_bar("2026-12-10T09:00:00", 100, 100, 88, 89)], 110.0, TRAIL)
        self.assertIsNone(hit)
        self.assertEqual(stop, 95.0)                       # 89 + 3 × 2


class TwoHourBarsTests(unittest.TestCase):
    def test_last_bar_forming_until_both_hours_are_in(self):
        from backend.research import trend
        hourly = [{"ts": f"2026-12-11T{h:02d}:00:00", "open": 100 + h, "high": 101 + h, "low": 99 + h,
                   "close": 100.5 + h, "volume": 1} for h in range(9, 14)]        # 09–13: 13:00 bucket half done
        with mock.patch("backend.research.intraday.hourly_bars", return_value=hourly):
            out = trend.bars_2h_by_day("GOLDM", TRAIL, today=date(2026, 12, 11))
        day = out["2026-12-11"]
        self.assertEqual([b["ts"][11:16] for b in day], ["09:00", "11:00", "13:00"])
        self.assertEqual([b["complete"] for b in day], [True, True, False])
        with mock.patch("backend.research.intraday.hourly_bars", return_value=hourly):
            out = trend.bars_2h_by_day("GOLDM", TRAIL, today=date(2026, 12, 12))
        self.assertTrue(out["2026-12-11"][-1]["complete"])                    # the day is over

    def test_live_config_has_the_trail_and_tsmom_keeps_the_daily_one(self):
        from backend.research import config as rcfg
        rcfg.set_override(None)
        strategies = rcfg.load()["strategies"]
        self.assertEqual(strategies["tsmom_metals"]["trail"]["timeframe"], "2h")
        self.assertNotIn("trail", strategies["tsmom"])


class SimulatorTests(unittest.TestCase):
    def _bars(self, n=200):
        from datetime import timedelta
        d0 = date(2026, 5, 1)
        bars, price = [], 100.0
        for i in range(n):
            price *= 1.004                                   # steady uptrend → long signal
            bars.append({"ts": (d0 + timedelta(days=i)).isoformat() + "T00:00:00", "open": price,
                         "high": price * 1.01, "low": price * 0.99, "close": price})
        return bars

    def test_2h_bars_take_over_the_day(self):
        from backend.research import config as rcfg
        from backend.research.trend import simulate_tsmom
        rcfg.set_override(None)
        p = dict(rcfg.load()["strategies"]["tsmom_metals"], warmup_bars=120)
        bars = self._bars(170)
        ctx = {"kind": "mcx", "pv": 0, "contract": None, "cost_bps": 0, "roll_bps": 0, "one_r": 10000}
        with mock.patch("backend.research.trend.is_rebalance", return_value=True):
            daily = simulate_tsmom(bars, {**p, "trail": None}, "GOLDM", ctx)
            last = bars[-1]["ts"][:10]
            # a 2H bar on the last day that crashes far below the daily low → only the 2H run exits there
            crash = {last: [_bar(last + "T09:00:00", bars[-1]["open"], bars[-1]["open"], 1.0, 1.0)]}
            two = simulate_tsmom(bars, p, "GOLDM", {**ctx, "bars_2h_by_day": crash})
        self.assertTrue(daily and daily[-1]["status"] == "open")
        self.assertEqual(two[-1]["status"], "closed")
        self.assertEqual(two[-1]["exit_date"], last)
        self.assertEqual(two[-1]["extra"]["trail_2h_days"], 1)


if __name__ == "__main__":
    unittest.main()
