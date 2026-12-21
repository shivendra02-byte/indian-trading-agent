"""Breakout study (asked 21 Dec 2026): Donchian channel rules vs the QuantConnect TTM squeeze, backtest only."""

import math
import unittest
from datetime import date, timedelta

from backend.research import breakout_study as bs
from backend.research import config as rcfg
from backend.research.registry import all_entries

CTX = {"kind": "mcx", "pv": 10.0, "contract": "TESTM", "cost_bps": 0.0, "roll_bps": 0.0, "one_r": 10_000.0}


def _days(n: int, start: date = date(2024, 1, 1)) -> list[str]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def make(rows: list[tuple[float, float, float, float]]) -> list[dict]:
    return [{"ts": f"{d}T00:00:00", "open": o, "high": h, "low": l, "close": c, "volume": 1}
            for d, (o, h, l, c) in zip(_days(len(rows)), rows)]


def noisy(n: int, level: float = 100.0, width: float = 2.0) -> list[tuple]:
    return [(level, level + width, level - width, level + (0.5 if i % 2 else -0.5)) for i in range(n)]


def P(**over) -> dict:
    return {**rcfg.strategy("breakout_study"), **over}


class IndicatorTests(unittest.TestCase):
    def test_linear_regression_projects_one_bar_ahead(self):
        self.assertAlmostEqual(bs.linreg_next([1, 2, 3, 4], 4), 5.0)
        self.assertAlmostEqual(bs.linreg_next([3, 3, 3], 3), 3.0)

    def test_squeeze_is_on_in_a_quiet_stretch_and_off_after_a_burst(self):
        rows = noisy(60) + [(100, 100.2, 99.8, 100.0 + (0.05 if i % 2 else -0.05)) for i in range(25)]
        rows += [(100, 109, 99.9, 108.5)]
        sq = bs.squeeze_on(make(rows), P())
        self.assertTrue(sq[-2])
        self.assertFalse(sq[-1])

    def test_momentum_is_positive_in_a_rise(self):
        rows = [(100 + i, 101 + i, 99 + i, 100.5 + i) for i in range(60)]
        mom = bs.momentum(make(rows), 20)
        self.assertGreater(mom[-1], 0)
        self.assertTrue(all(m is None for m in mom[:38]))


class DonchianTests(unittest.TestCase):
    def test_turtle_one_enters_on_a_twenty_day_break_and_leaves_on_the_ten_day_low(self):
        rows = noisy(260) + [(100, 106, 99.8, 105.5), (105.6, 107, 105, 106.5), (106.5, 107, 105, 106)]
        rows += [(106, 106.2, 95.5, 96)] + [(96, 97, 95, 96)] * 2
        trades = bs.simulate("donchian_20_10", make(rows), P(), "TESTM", dict(CTX))
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual((t["direction"], t["entry_price"]), ("long", 105.6))
        self.assertAlmostEqual(t["entry_price"] - t["stop"], 2 * t["extra"]["n"], places=1)
        self.assertIn(t["exit_reason"], ("stop", "channel_exit"))

    def test_always_in_reverses_and_has_no_stop(self):
        rows = noisy(260) + [(100, 106, 99.8, 105.5), (105.6, 106, 105, 105.5)]
        rows += [(105, 105.2, 90, 91), (91, 92, 90, 91)]
        trades = bs.simulate("donchian_20_always", make(rows), P(), "TESTM", dict(CTX))
        self.assertEqual([t["direction"] for t in trades], ["long", "short"])
        self.assertEqual(trades[0]["exit_reason"], "reverse")
        self.assertIsNone(trades[0]["stop"])
        self.assertEqual(trades[1]["entry_price"], 91)

    def test_squeeze_version_needs_a_squeeze_before_the_break(self):
        wavy = [(100 + 8 * math.sin(i / 5), 100.6 + 8 * math.sin(i / 5), 99.4 + 8 * math.sin(i / 5),
                 100 + 8 * math.sin(i / 5)) for i in range(260)]
        plain = wavy + [(108, 116, 107.8, 115.5), (115.6, 116, 115, 115.8)]
        self.assertEqual(bs.simulate("donchian_20_squeeze", make(plain), P(), "TESTM", dict(CTX)), [])
        quiet = noisy(240) + [(100, 100.2, 99.8, 100.0 + (0.05 if i % 2 else -0.05)) for i in range(25)]
        quiet += [(100, 106, 99.8, 105.5), (105.6, 106, 105, 105.8)]
        self.assertEqual(len(bs.simulate("donchian_20_squeeze", make(quiet), P(), "TESTM", dict(CTX))), 1)


class TtmTests(unittest.TestCase):
    def rising_squeeze(self) -> list[tuple]:
        rows = [(80 + 0.1 * i, 81 + 0.1 * i, 79 + 0.1 * i, 80 + 0.1 * i) for i in range(240)]
        top = rows[-1][3]
        rows += [(top, top + 0.15, top - 0.15, top + (0.03 if i % 2 else -0.03)) for i in range(25)]
        rows += [(top, top + 6, top - 0.1, top + 5.5)]
        return rows

    def test_squeeze_fires_long_above_the_trend_average_with_stop_and_target(self):
        rows = self.rising_squeeze() + [(110, 110.5, 109.5, 110)]
        trades = bs.simulate("ttm_squeeze", make(rows), P(), "TESTM", dict(CTX))
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual(t["direction"], "long")
        atr = t["extra"]["atr"]
        self.assertAlmostEqual(t["entry_price"] - t["stop"], 3.5 * atr, places=1)
        self.assertAlmostEqual(t["target"] - t["entry_price"], 8 * atr, places=1)

    def test_no_trade_below_the_trend_average_for_a_long(self):
        rows = self.rising_squeeze()
        self.assertEqual(bs.simulate("ttm_squeeze", make(rows), P(trend_sma=200, long_enabled=False),
                                     "TESTM", dict(CTX)), [])


class BacktestTests(unittest.TestCase):
    def test_backtest_reports_every_rule_and_buy_and_hold(self):
        rows = []
        for i in range(700):
            c = 100 + 15 * math.sin(i / 15)
            rows.append((c, c + 0.4, c - 0.4, c + 0.3))
        series = make(rows)

        def bars_for(sym: str, tf: str) -> list[dict]:
            return series

        orig = bs._ctx
        bs._ctx = lambda sym: dict(CTX)
        self.addCleanup(setattr, bs, "_ctx", orig)

        out = bs.backtest({"start_date": "2024-06-01", "end_date": "2027-12-31", "split_date": "2025-06-01",
                           "overrides": {"instruments": ["TESTM"], "hourly_instruments": ["TESTM"]}},
                          bars_for=bars_for)
        ex = out["extra"]
        self.assertEqual(set(ex["variants"]), set(bs.VARIANTS))
        self.assertIn("TESTM", ex["buy_hold"])
        self.assertIn("test", ex["variants"]["donchian_20_10"])
        self.assertIn("all", ex["hourly"])
        self.assertGreater(ex["variants"]["donchian_20_always"]["all"]["n"], 0)

    def test_registered_as_backtest_only(self):
        e = all_entries()["breakout_study"]
        self.assertFalse(e["enabled"])
        self.assertEqual(e["live"]()["status"], "skipped")


if __name__ == "__main__":
    unittest.main()
