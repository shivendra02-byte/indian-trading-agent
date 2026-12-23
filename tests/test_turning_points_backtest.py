"""Tops and bottoms backtest (23 Dec 2026): versions, mirror, point in time, trades, pass bar, wiring."""

import random
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.backtest import turning_points as tp
from tests._support import IsolatedStateTestCase
from tests.test_volume_reclaim_backtest import LAST, sessions


def walk(n, seed, drift=0.0, start=1000.0, vol=0.004):
    rng, p, out = random.Random(seed), start, []
    for d in sessions(n):
        path = [p]
        for _ in range(20):
            path.append(path[-1] * (1 + rng.gauss(drift, vol)))
        p = path[-1]
        out.append({"ts": f"{d}T00:00:00", "open": path[0], "high": max(path), "low": min(path), "close": p, "volume": 10**7})
    return out


def mirror(bars, about=2000.0):
    return [{**b, "open": about - b["open"], "high": about - b["low"], "low": about - b["high"], "close": about - b["close"]}
            for b in bars]


KEEP = ("version", "direction", "t", "stop")


def keys(sigs):
    return sorted((s["version"], s["direction"], s["t"], round(s["stop"], 6)) for s in sigs)


class SignalTests(unittest.TestCase):
    CFG = tp.settings()

    def test_versions_narrow_down_and_the_rules_hold(self):
        from backend.signals.indicators import adx
        seen = {v: 0 for v in tp.VERSIONS}
        for seed in range(12):
            bars = walk(700, seed)
            sigs, x = tp.find_signals(bars, "1h", self.CFG), adx(bars, 14)
            plain = {(s["direction"], s["t"]) for s in sigs if s["version"] == "div"}
            for s in sigs:
                seen[s["version"]] += 1
                t, side = s["t"], 1 if s["direction"] == "long" else -1
                if s["version"] == "div":
                    continue
                self.assertTrue(x[t - 2] > x[t - 1] > x[t] >= 20)
                if s["version"] == "div_adx":
                    self.assertIn((s["direction"], t), plain)
                else:
                    edge = [b["high"] for b in bars[t - 2:t]] if side > 0 else [-b["low"] for b in bars[t - 2:t]]
                    self.assertGreater(side * bars[t]["close"], max(edge))
                    self.assertTrue(2 <= s["bars_after_turn"] <= 7)
        self.assertGreater(seen["div"], seen["div_adx"])
        self.assertGreater(min(seen.values()), 0, seen)

    def test_tops_are_the_mirror_of_bottoms(self):
        flip = {"long": "short", "short": "long"}
        bars = walk(700, 3)
        a = [(s["version"], s["direction"], s["t"]) for s in tp.find_signals(bars, "1h", self.CFG)]
        # RSI and ATR are measured on price differences, so a mirrored chart gives mirrored signals
        b = [(s["version"], flip[s["direction"]], s["t"]) for s in tp.find_signals(mirror(bars, 5000), "1h", self.CFG)]
        self.assertTrue(a)
        self.assertEqual(sorted(a), sorted(b))

    def test_daily_needs_the_long_trend_against_it(self):
        from backend.signals.indicators import sma
        bars = walk(900, 5)
        ma = sma([b["close"] for b in bars], 200)
        sigs = tp.find_signals(bars, "day", self.CFG)
        self.assertTrue(sigs)
        for s in sigs:
            self.assertEqual(s["direction"] == "long", bars[s["t"]]["close"] < ma[s["t"]])
        self.assertLess(len(sigs), len(tp.find_signals(bars, "1h", self.CFG)))

    def test_later_bars_never_change_a_signal(self):
        bars = walk(700, 8)
        full = tp.find_signals(bars, "1h", self.CFG)
        for cut in (300, 451, 602):
            self.assertEqual(keys(s for s in full if s["t"] < cut), keys(tp.find_signals(bars[:cut], "1h", self.CFG)))


class TradeTests(unittest.TestCase):
    CFG = tp.settings()

    def trade(self, after, side="long", stop=95.0, tf="day", splits=(), hours=False):
        days = sessions(len(after) + 1)
        t0 = datetime(2026, 11, 2, 9, 15)
        ts = [(t0 + timedelta(hours=i)).isoformat() if hours else f"{d}T00:00:00" for i, d in enumerate(days)]
        bars = [{"ts": x, "open": o, "high": h, "low": lo, "close": c, "volume": 1}
                for x, (o, h, lo, c) in zip(ts, [(100, 101, 99, 100), *after])]
        sig = {"version": "div", "direction": side, "t": 0, "first": 0, "atr": 2.0, "stop": stop}
        return tp.make_trade("X", sig, bars, tf, 4.0, 4.0, self.CFG, splits)

    def test_target_stop_and_a_gap_through_the_stop(self):
        t, _ = self.trade([(100, 101, 99, 100), (101, 111, 100, 110)])
        self.assertEqual((t["exit_reason"], t["pnl_r_gross"], t["target"]), ("target", 2.0, 110.0))
        self.assertAlmostEqual(t["cost_r"], 8 / 1e4 * 100 / 5, places=4)
        t, _ = self.trade([(100, 101, 99, 100), (90, 91, 89, 90)])
        self.assertAlmostEqual(t["pnl_r_gross"], -2.0, places=2)           # opened at 90, not filled at 95
        t, _ = self.trade([(100, 101, 99, 100), (99, 100, 89, 90)], side="short", stop=105.0)
        self.assertEqual((t["exit_reason"], t["pnl_r_gross"]), ("target", 2.0))

    def test_skips(self):
        self.assertEqual(self.trade([(94, 95, 93, 94)])[1], "opened_beyond_the_stop")
        self.assertEqual(self.trade([(100, 101, 99, 100)], stop=91.0)[1], "stop_too_wide")
        self.assertEqual(self.trade([(100, 101, 99, 100)], splits=[1])[1], "split_or_bonus")
        self.assertEqual(self.trade([])[1], "no_next_bar")

    def test_time_exit_on_both_timeframes(self):
        quiet = (100, 101, 99, 100.5)
        t, _ = self.trade([quiet] * 25)
        self.assertEqual((t["status"], t["exit_reason"]), ("closed", "time_stop"))
        t, _ = self.trade([quiet] * 40, tf="1h", hours=True)
        self.assertEqual((t["status"], t["exit_reason"]), ("closed", "time_stop"))
        self.assertEqual(self.trade([quiet] * 5)[0]["status"], "open")

    def test_split_is_found_and_a_crash_is_not(self):
        def bars(o):
            return [{"open": 100, "close": 100}, {"open": o, "close": o}]
        self.assertEqual((tp.split_bars(bars(50)), tp.split_bars(bars(72))), ([1], []))


class SummaryTests(unittest.TestCase):
    @staticmethod
    def rows(version, r, n, months, direction="long"):
        return [{"setup": tp.name_of("day", version), "direction": direction, "status": "closed", "cost_r": 0.03,
                 "signal_ts": f"{months[i % len(months)]}-05T00:00:00", "pnl_r": r[i % len(r)]} for i in range(n)]

    def verdict(self, *groups):
        s = tp.summary([t for g in groups for t in g], "2025-06-01")
        return next(x for x in s["rows"] if x["name"] == "Daily bottoms: RSI divergence")

    def test_pass_bar(self):
        early, late = ["2024-10", "2024-11", "2024-12", "2025-01"], ["2025-07", "2025-08", "2025-09", "2025-10"]
        good, base = [1.0, 0.8, -0.5], [0.1, -0.1]
        control = self.rows(tp.CONTROL, base, 60, early) + self.rows(tp.CONTROL, base, 60, late)
        self.assertTrue(self.verdict(self.rows("div", good, 60, early), self.rows("div", good, 60, late), control)["passed"])
        bad = self.verdict(self.rows("div", good, 60, early), self.rows("div", [-1.0, 0.5], 60, late), control)
        self.assertIn("positive after costs in both periods", bad["failed"])
        few = self.verdict(self.rows("div", good, 30, early), self.rows("div", good, 60, late), control)
        self.assertEqual(few["failed"], ["at least 50 trades in each period"])
        self.assertIsNone(tp.summary(self.rows("div", good, 60, early))["rows"][0]["passed"])


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    def test_full_run(self):
        from backend.backtest import engine
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, LAST.isoformat()))
        for token, seed in ((256265, 99), (1, 1), (2, 2)):
            save_candles(token, "day", [{**b, "date": b["ts"][:10]} for b in walk(800, seed)])
        hourly = [{**b, "date": f"{d}T{9 + h:02d}:15:00"} for (d, h), b in
                  zip([(d, h) for d in sessions(140) for h in range(7)], walk(980, 4))]
        save_candles(1, "60minute", hourly)
        symbols = [{"symbol": "A", "spot_token": 1}, {"symbol": "B", "spot_token": 2}]
        split = date(2025, 6, 1)
        with mock.patch("backend.backtest.engine.fno_universe", return_value=symbols):
            run_id = engine.create_run("turning_points", "current", date(2024, 6, 1), LAST, split_date=split)
            s = engine.run_backtest(run_id, "turning_points", engine.available_rule_sets()["current"], date(2024, 6, 1), LAST,
                                    split_date=split)
        self.assertEqual(engine.get_run(run_id)["status"], "done")
        rows = {r["name"]: r for r in s["turning_points"]["rows"]}
        self.assertEqual(len(rows), 16)
        self.assertEqual(s["exit_mode"], "fixed")
        self.assertEqual(s["groups"]["shortlisted"]["n"], rows["Daily bottoms: RSI divergence"]["all"]["trades"])
        self.assertGreater(rows["1H tops: ordinary days (control)"]["all"]["trades"], 0)
        trades = engine.get_run(run_id, with_trades=True)["trades"]
        self.assertTrue(all(t["signal_ts"][:10] >= "2024-06-01" for t in trades))


class NoEdgeTests(unittest.TestCase):
    def test_random_prices_earn_nothing_before_costs(self):
        """A look-ahead bug would show up as profit on prices that have no pattern."""
        cfg, gross = tp.settings(), {}
        for seed in range(150):
            bars = walk(900, 1000 + seed)
            for sig in tp.find_signals(bars, "1h", cfg) + tp.control_signals(bars, "1h", str(seed), 60, cfg):
                t, _ = tp.make_trade("X", sig, bars, "day", 0.0, 0.0, cfg)
                if t and t["status"] == "closed":
                    gross.setdefault((sig["version"], sig["direction"]), []).append(t["pnl_r"])
        for k, rs in gross.items():
            avg = sum(rs) / len(rs)
            se = (sum((r - avg) ** 2 for r in rs) / len(rs) / len(rs)) ** 0.5
            self.assertLess(abs(avg), max(0.05, 3 * se), (k, len(rs), avg))


class WiringTests(unittest.TestCase):
    def test_backtest_only(self):
        from backend.backtest import batch, engine
        from backend.decision.config import get_config
        from backend.routers.rule_backtests import RunRequest
        self.assertIn("turning_points", engine.SEGMENTS)
        self.assertNotIn("turning_points", dict(batch.JOBS))
        self.assertNotIn("turning_points", get_config().instruments)
        RunRequest(segment="turning_points", rule_set="current", start_date="2024-01-01", end_date="2026-12-22")


if __name__ == "__main__":
    unittest.main()
