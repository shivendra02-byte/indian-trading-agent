"""High-volume candle reclaim (17 Dec 2026): signals, trades, control, point in time, pass bar, wiring."""

import random
import unittest
from datetime import date, timedelta
from unittest import mock

from backend.backtest import volume_reclaim as vr
from tests._support import IsolatedStateTestCase
from tradingagents.utils.market_calendar import is_trading_day

LAST = date(2026, 11, 20)


def sessions(n, last=LAST):
    out, d = [], last
    while len(out) < n:
        if is_trading_day(d):
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out[::-1]


def bars_of(tail, flat=70, volume=1000):
    """``flat`` quiet bars around 100, then rows of (open, high, low, close, volume)."""
    rows = [(100, 101, 99, 100, volume)] * flat + list(tail)
    return [{"ts": f"{d}T00:00:00", "open": o, "high": h, "low": lo, "close": c, "volume": v}
            for d, (o, h, lo, c, v) in zip(sessions(len(rows)), rows)]


RED = (100, 100.5, 97, 98, 2500)            # 2.5x volume, high 100.5
PAUSE = (98, 99, 96.5, 98, 900)
RECLAIM = (98, 101.5, 97.8, 101, 1200)      # first close above 100.5
NEXT = (101, 102, 100.5, 101.5, 1000)


def cfg(**kw):
    return {**vr.settings(), **kw}


class SignalTests(unittest.TestCase):
    def test_reclaim_of_a_heavy_red_day(self):
        got = vr.find_signals(bars_of([RED, PAUSE, RECLAIM, NEXT]), cfg(), 70)
        self.assertEqual([(s["setup"], s["t"], s["k"], s["level"], s["low"], s["candle_volume"]) for s in got],
                         [(vr.VOLUME, 72, 70, 100.5, 96.5, 2.5)])

    def test_normal_volume_is_the_control(self):
        light = (*RED[:4], 1900)
        self.assertEqual([s["setup"] for s in vr.find_signals(bars_of([light, PAUSE, RECLAIM]), cfg(), 70)], [vr.CONTROL])

    def test_a_bar_that_reclaims_both_kinds_counts_once_as_high_volume(self):
        small_red = (98, 99, 96.5, 97.5, 900)
        got = vr.find_signals(bars_of([RED, small_red, RECLAIM]), cfg(), 70)
        self.assertEqual([(s["setup"], s["k"]) for s in got], [(vr.VOLUME, 70)])

    def test_only_red_days_wicks_do_not_count_and_only_the_first_close(self):
        green = (97, 100.5, 96.8, 98, 2500)
        self.assertEqual(vr.find_signals(bars_of([green, PAUSE, RECLAIM]), cfg(), 70), [])
        wick = (98, 103, 97.8, 100.4, 1200)
        self.assertEqual(vr.find_signals(bars_of([RED, PAUSE, wick]), cfg(), 70), [])
        dip = (101, 101, 98, 99.5, 1000)           # closes back below, then above again: not a first close
        again = [s for s in vr.find_signals(bars_of([RED, PAUSE, RECLAIM, dip, (99, 100.9, 99, 100.8, 1000)]), cfg(), 70)]
        self.assertEqual([s["t"] for s in again if s["k"] == 70], [72])

    def test_lookback_limit(self):
        def found(pauses):
            return [s for s in vr.find_signals(bars_of([RED] + [(98, 99, 97, 98, 900)] * pauses + [RECLAIM]), cfg(), 70)]
        self.assertEqual(len(found(9)), 1)          # 10 sessions after the candle
        self.assertEqual(found(10), [])

    def test_volume_average_uses_only_earlier_bars(self):
        bars = [{"volume": v} for v in [100] * 50 + [1000, 100]]
        r = vr.volume_ratios(bars, 50)
        self.assertEqual((r[49], r[50]), (None, 10.0))
        self.assertAlmostEqual(r[51], 100 / ((49 * 100 + 1000) / 50))


class TradeTests(unittest.TestCase):
    def trade(self, after, atr=2.0, **kw):
        bars = bars_of([RED, PAUSE, RECLAIM, *after])
        return vr.make_trade("X", vr.find_signals(bars, cfg(), 70)[0], bars, atr, 12.0, cfg(**kw))

    def test_entry_stop_target_and_costs(self):
        t, _ = self.trade([NEXT, (102, 120, 101.5, 119, 1000)])
        self.assertEqual((t["entry"], t["stop"], t["target"]), (101, 96.0, 113.5))      # low 96.5 - 0.25 x 2
        self.assertEqual((t["exit_reason"], t["pnl_r_gross"]), ("target", 2.5))
        self.assertAlmostEqual(t["cost_r"], 2 * 12 / 1e4 * 101 / 5, places=4)
        self.assertAlmostEqual(t["pnl_r"], 2.5 - t["cost_r"], places=4)
        self.assertEqual(self.trade([NEXT, (101, 101, 90, 91, 1000)])[0]["pnl_r_gross"], -1.0)

    def test_stop_limits(self):
        wide, why = self.trade([NEXT], atr=20.0)
        self.assertEqual((wide, why), (None, "stop_too_wide"))
        t, _ = self.trade([(97, 98, 96.8, 97.5, 1000)])            # opens just above the low
        self.assertEqual((t["stop"], t["stop_type"]), (95, "1 ATR minimum"))
        self.assertEqual(self.trade([(95, 96, 94, 95, 1000)])[1], "opened_below_the_stop")

    def test_no_next_session_or_a_hole(self):
        self.assertEqual(self.trade([])[1], "no_next_session")
        bars = bars_of([RED, PAUSE, RECLAIM, NEXT])
        sig = vr.find_signals(bars, cfg(), 70)[0]
        bars[-1]["ts"] = "2027-01-20T00:00:00"
        self.assertEqual(vr.make_trade("X", sig, bars, 2.0, 12.0, cfg())[1], "hole_in_the_price_history")

    def test_open_at_the_end_of_the_data_and_the_safety_exit(self):
        quiet = (101, 102, 100.5, 101.5, 1000)
        t, _ = self.trade([quiet] * 5)
        self.assertEqual((t["status"], t["pnl_r"]), ("open", None))
        t, _ = self.trade([quiet] * 5, max_hold_bars=3)
        self.assertEqual((t["status"], t["exit_reason"]), ("closed", "time_stop"))


class SummaryTests(unittest.TestCase):
    @staticmethod
    def rows(setup, rs, day="2025-03-03"):
        return [{"setup": setup, "status": "closed", "signal_ts": f"{day}T00:00:00", "pnl_r": r, "cost_r": 0.05} for r in rs]

    def test_pass_bar_reads_only_the_period_after_the_split(self):
        good = self.rows(vr.VOLUME, [1.0, -0.5] * 50)
        control = self.rows(vr.CONTROL, [0.1, -0.1] * 50)
        early = self.rows(vr.VOLUME, [-1.0] * 300, "2024-03-01")
        s = vr.reclaim_summary(good + control + early, "2025-01-01")
        self.assertTrue(s["passed"], s["checks"])
        after = s["groups"]["High-volume candle, after the split"]
        self.assertEqual((after["trades"], after["avg_r"], after["profit_factor"]), (100, 0.25, 2.0))

        def failed(rows):
            return [c["check"] for c in vr.reclaim_summary(rows, "2025-01-01")["checks"] if not c["ok"]]
        self.assertEqual(failed(good[:98] + control), ["At least 100 trades"])
        self.assertEqual(failed(good + self.rows(vr.CONTROL, [0.5])), ["Better than the control"])
        self.assertEqual(failed(self.rows(vr.VOLUME, [1.0, -0.9] * 50) + control), ["Profit factor above 1.2"])
        self.assertEqual(len(failed(early)), 4)

    def test_no_verdict_without_a_split(self):
        self.assertIsNone(vr.reclaim_summary(self.rows(vr.VOLUME, [1.0]))["passed"])

    def test_a_month_of_signals_is_one_bet(self):
        same = vr._block(self.rows(vr.VOLUME, [1.0] * 10) + self.rows(vr.VOLUME, [-1.0] * 10, "2025-04-01"))
        mixed = vr._block(self.rows(vr.VOLUME, [1.0, -1.0] * 5) + self.rows(vr.VOLUME, [1.0, -1.0] * 5, "2025-04-01"))
        self.assertGreater(same["margin_r"], 1.0)
        self.assertEqual(mixed["margin_r"], 0.0)
        self.assertIsNone(vr._block(self.rows(vr.VOLUME, [1.0]))["margin_r"])


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        self.save = save_candles
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, LAST.isoformat()))
        lakh = 100_000_000                   # enough turnover at a price of 100
        tail = [RED, PAUSE, RECLAIM, NEXT, (102, 120, 101.5, 119, 1000), (119, 120, 118, 119, 1000)]
        light = [(*RED[:4], 1500), *tail[1:]]
        for token, rows, mult in ((256265, tail, 0), (1, tail, lakh / 1000), (2, light, lakh / 1000), (3, tail, 1)):
            bars = bars_of(rows, flat=340)
            save_candles(token, "day", [{**b, "date": b["ts"][:10], "volume": int(b["volume"] * mult)} for b in bars])
        self.days = [b["ts"][:10] for b in bars]
        self.symbols = [{"symbol": n, "spot_token": t, "fno": True} for n, t in (("A", 1), ("B", 2), ("C", 3))]

    def run_it(self, end=LAST):
        from backend.backtest.engine import Funnel
        from backend.marketdata.candles import get_candles
        funnel = Funnel()
        return vr.run(date(2026, 10, 1), end, self.symbols, get_candles(256265, "day", limit=5000), funnel=funnel), funnel

    def test_version_control_and_turnover(self):
        trades, funnel = self.run_it()
        self.assertEqual([(t["symbol"], t["setup"], t["shortlisted"]) for t in trades],
                         [("B", vr.CONTROL, False), ("A", vr.VOLUME, True)])
        self.assertEqual(funnel.counts["vol_reclaim_dropped_turnover"], 1)
        self.assertEqual(funnel.counts["stocks_tested_from_the_start"], 3)
        self.assertEqual(self.run_it(end=date.fromisoformat(self.days[-5]))[0], [])     # signal is after the end date

    def test_overlapping_control_signals_are_left_out_as_the_engine_would(self):
        from backend.backtest import engine
        light = [(*RED[:4], 1000), PAUSE, RECLAIM, (101, 101.2, 100, 100.5, 1000), (100.5, 102, 100.4, 101.8, 1000),
                 (101.8, 102, 101, 101.5, 1000)]
        bars = bars_of(light, flat=340)
        self.save(2, "day", [{**b, "date": b["ts"][:10], "volume": int(b["volume"] * 100_000)} for b in bars])
        self.assertEqual([s["t"] for s in vr.find_signals(bars, cfg(), 300)], [342, 344])
        trades, funnel = self.run_it()
        self.assertEqual(sum(t["symbol"] == "B" for t in trades), 1)
        self.assertEqual(funnel.counts["any_reclaim_skipped_already_in_a_trade"], 1)
        self.assertEqual(engine.apply_position_books(trades, 1000)["all_trackable"], 0)

    def test_later_bars_never_change_a_signal_or_its_levels(self):
        before, _ = self.run_it()
        for token in (1, 2):
            self.save(token, "day", [{"date": self.days[-1], "open": 1, "high": 999, "low": 1, "close": 5, "volume": 10**9}])
        keep = ("symbol", "setup", "signal_ts", "entry", "stop", "target", "vol_ratio")
        self.assertEqual([[t[k] for k in keep] for t in before], [[t[k] for k in keep] for t in self.run_it()[0]])

    def test_full_run_keeps_the_control_out_of_the_headline(self):
        from backend.backtest import engine
        split = date(2026, 10, 15)
        with mock.patch("backend.marketdata.cash_universe.cash_universe", return_value=self.symbols):
            run_id = engine.create_run("volume_reclaim", "current", date(2026, 10, 1), LAST, split_date=split)
            s = engine.run_backtest(run_id, "volume_reclaim", engine.available_rule_sets()["current"],
                                    date(2026, 10, 1), LAST, split_date=split)
        self.assertEqual((s["groups"]["shortlisted"]["n"], s["groups"]["shadow_setups"]["n"]), (1, 1))
        self.assertEqual(s["exit_mode"], "breakeven_trail")
        self.assertEqual(s["volume_reclaim"]["groups"]["High-volume candle, after the split"]["trades"], 1)
        self.assertFalse(s["volume_reclaim"]["passed"])            # one trade is not a hundred
        self.assertEqual(engine.get_run(run_id)["status"], "done")


class NoEdgeTests(unittest.TestCase):
    def test_random_prices_give_about_zero_before_costs(self):
        """A look-ahead bug would show up as profit on prices that have no pattern."""
        rng = random.Random(7)
        gross = {vr.VOLUME: [], vr.CONTROL: []}
        days = sessions(900)
        for _ in range(60):
            p, bars = 1000.0, []
            for d in days:
                path = [p]
                for _ in range(30):
                    path.append(path[-1] * (1 + rng.gauss(0, 0.003)))
                p = path[-1]
                bars.append({"ts": f"{d}T00:00:00", "open": path[0], "high": max(path), "low": min(path), "close": p,
                             "volume": 1000 * rng.lognormvariate(0, 0.6)})
            from backend.signals.indicators import atr
            a = atr(bars, 14)
            for sig in vr.find_signals(bars, cfg(), 60):
                t, _ = vr.make_trade("X", sig, bars, a[sig["t"]], 0.0, cfg())
                if t and t["status"] == "closed":
                    gross[sig["setup"]].append(t["pnl_r"])
        for setup, rs in gross.items():
            self.assertGreater(len(rs), 300)
            self.assertLess(abs(sum(rs) / len(rs)), 0.1, (setup, len(rs)))


class WiringTests(unittest.TestCase):
    def test_backtest_only(self):
        from backend.backtest import batch, engine
        from backend.decision.config import get_config
        from backend.routers.rule_backtests import RunRequest
        self.assertIn("volume_reclaim", engine.SEGMENTS)
        self.assertNotIn("volume_reclaim", dict(batch.JOBS))
        self.assertNotIn("volume_reclaim", get_config().instruments)
        RunRequest(segment="volume_reclaim", rule_set="current", start_date="2023-01-01", end_date="2026-12-15")


if __name__ == "__main__":
    unittest.main()
