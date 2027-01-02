"""The daily sweep a stock makes alone, 2016-2025 (1 Jan 2027, backtest only)."""

import random
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from backend.backtest import daily_sweep as ds
from tests._support import IsolatedStateTestCase

X = ds.settings()


def series(first, last, seed, market=None):
    """Daily bars; ``market`` (day -> move) is shared by the stocks of a sector."""
    rnd, px, d, out = random.Random(seed), 500.0, first, []
    while d <= last:
        if d.weekday() < 5:
            o = px
            px = o * (1 + (market[d] if market else 0) + rnd.gauss(0, .009))
            out.append({"ts": f"{d}T00:00:00", "date": datetime(d.year, d.month, d.day), "open": o, "high": max(o, px) * (1 + abs(rnd.gauss(0, .006))),
                        "low": min(o, px) * (1 - abs(rnd.gauss(0, .006))), "close": px, "volume": int(5e6 * rnd.uniform(.6, 1.5))})
        d += timedelta(days=1)
    return out


def flat(n=70):
    d = date(2018, 1, 1)
    return [{"ts": f"{d + timedelta(days=i)}T00:00:00", "open": 100.0, "high": 102.0, "low": 98.0, "close": 100.0, "volume": 1000}
            for i in range(n)]


def kinds(bars, sector=(False, False), t=65):
    return [(s["kind"], s["direction"]) for s in ds.find_sweeps(bars, [sector] * len(bars), X) if s["t"] == t]


class SweepTests(unittest.TestCase):
    def bars(self, low_at=58, **sweep):
        b = flat()
        b[low_at]["low"] = 96.0
        b[65].update({"low": 95.0, "close": 97.0, **sweep})
        return b

    def test_the_rule(self):
        self.assertEqual(kinds(self.bars()), [("alone", "long")])
        self.assertEqual(kinds(self.bars(), (True, False)), [("sector", "long")])
        self.assertEqual(kinds(self.bars(close=95.5)), [])                  # closed below the level
        self.assertEqual(kinds(self.bars(low=96.5)), [])                    # never traded through it
        self.assertEqual(kinds(self.bars(low_at=62)), [])                   # the low is only 3 days old
        self.assertEqual(kinds(self.bars(low_at=61)), [("alone", "long")])
        self.assertEqual(kinds(self.bars(open=96.9)), [])                   # opened 3.1% lower
        self.assertEqual(kinds(self.bars(volume=3000)), [])
        self.assertEqual(ds.find_sweeps(self.bars(), [None] * 70, X), [])   # no sector to compare with

    def test_sells_are_the_mirror(self):
        b = flat()
        b[58]["high"] = 104.0
        b[65].update(high=105.0, close=103.0)
        self.assertEqual(kinds(b), [("alone", "short")])
        self.assertEqual(kinds(b, (True, False)), [("alone", "short")])     # a falling sector is not its break
        self.assertEqual(kinds(b, (False, True)), [("sector", "short")])

    def test_later_bars_never_change_a_signal(self):
        bars = series(date(2016, 1, 1), date(2020, 1, 1), 3)
        sector = [(False, False)] * len(bars)
        full = ds.find_sweeps(bars, sector, X)
        self.assertGreater(len(full), 10)
        for cut in (400, 633, 811):
            self.assertEqual([s for s in full if s["t"] < cut], ds.find_sweeps(bars[:cut], sector, X))


class SectorTests(unittest.TestCase):
    def test_the_stock_itself_is_left_out(self):
        quiet = [flat() for _ in range(4)]
        own = flat()
        own[65].update(low=80.0, close=97.0)
        total = {}
        for b in (*quiet, own):
            ds.add_moves(total, ds.moves(b))
        self.assertEqual(ds.sector_breaks(own, ds.moves(own), total, X)[65], (False, False))
        for b in quiet:
            b[65].update(low=90.0, close=95.0)
        total = {}
        for b in (*quiet, own):
            ds.add_moves(total, ds.moves(b))
        self.assertEqual(ds.sector_breaks(own, ds.moves(own), total, X)[65], (True, False))
        few = {}
        for b in (*quiet[:3], own):
            ds.add_moves(few, ds.moves(b))
        self.assertIsNone(ds.sector_breaks(own, ds.moves(own), few, X)[65])


class TradeTests(unittest.TestCase):
    COSTS = {"cash": 12.0, "futures": 4.0, "roll": 4.0}

    def trade(self, side, after, stop):
        b = flat(30)
        for bar, (o, h, lo, c) in zip(b[20:], after):
            bar.update(open=o, high=h, low=lo, close=c)
        sig = {"kind": "alone", "direction": side, "t": 19, "first": 0, "atr": 2.0, "stop": stop}
        return ds.make_trade("X", sig, b, X, self.COSTS, {}, [])[0]

    def test_exit_and_costs(self):
        up = [(100 + i, 101.5 + i, 99.5 + i, 101 + i) for i in range(10)]
        t = self.trade("long", up, 96.0)
        self.assertEqual((t["exit_reason"], t["exit_ts"][:10], t["pnl_r_gross"]), ("time_stop", "2018-01-30", 2.5))    # 10th close, 110
        self.assertAlmostEqual(t["cost_r"], .0024 * 100 / 4, places=4)
        t = self.trade("short", up, 104.0)
        self.assertEqual((t["exit_reason"], t["pnl_r_gross"]), ("stop", -1.0))
        self.assertAlmostEqual(t["cost_r"], .0008 * 100 / 4, places=4)      # same month: no roll
        self.assertEqual(self.trade("long", up, 99.5)["stop"], 97.0)        # never closer than 1.5 ATR
        self.assertIsNone(self.trade("long", up, 91.0))                     # wider than 4 ATR


    def test_random_prices_earn_nothing_before_costs(self):
        rs = {}
        for seed in range(60):
            bars = series(date(2016, 1, 1), date(2021, 1, 1), 700 + seed)
            for sig in ds.find_sweeps(bars, [(False, False)] * len(bars), X) + ds.ordinary(bars, str(seed), 60, X):
                t, _ = ds.make_trade("X", sig, bars, X, self.COSTS, {"long": 2.0, "short": 2.0}, [])
                if t and t["status"] == "closed":
                    rs.setdefault((sig["kind"], sig["direction"]), []).append(t["pnl_r_gross"])
        self.assertEqual(len(rs), 4)
        for k, r in rs.items():
            avg = sum(r) / len(r)
            se = (sum((v - avg) ** 2 for v in r) / len(r) / len(r)) ** .5
            self.assertLess(abs(avg), 3.3 * se, (k, len(r), avg))


class SummaryTests(unittest.TestCase):
    @staticmethod
    def rows(kind, results, side="long"):
        return [{"setup": ds.setup_of(kind, side), "status": "closed", "pnl_r": r, "cost_r": .05,
                 "signal_ts": f"{date(2016, 1, 4) + timedelta(days=9 * i)}T00:00:00"} for i, r in enumerate(results)]

    def verdict(self, mine, other=(.1, -.1) * 200, sector=(.1, -.1) * 200):
        got = ds.summary(self.rows("alone", mine) + self.rows("ordinary", other) + self.rows("sector", sector))
        return got["verdicts"]["Buys, the stock alone"], [c["ok"] for c in got["checks"] if c["check"].startswith("Buys")]

    def test_the_pass_mark(self):
        good = [1.0, -.5, .4, -.3] * 100
        self.assertEqual(self.verdict(good), (True, [True] * 5))
        self.assertEqual(self.verdict(good[:300])[1][0], False)
        self.assertEqual(self.verdict([.5, -.4] * 105 + [.4, -.5] * 95)[1][1], False)
        self.assertEqual(self.verdict([3.0, -2.9] * 200)[1][2], False)
        self.assertEqual(self.verdict(good, sector=(2.0,) * 400)[1][3], False)
        self.assertEqual(self.verdict(good, other=(2.0,) * 400)[1][4], False)
        self.assertEqual(set(ds.summary([])["verdicts"].values()), {False})


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    def test_a_full_run(self):
        from backend.backtest import engine
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        from backend.marketdata.cash_universe import INDEX, ensure_tables
        ensure_marketdata_tables()
        ensure_tables()
        first, last = date(2015, 1, 1), date(2026, 3, 1)
        rnd = random.Random(1)
        market = {first + timedelta(days=i): rnd.gauss(0, .006) for i in range((last - first).days + 1)}
        nifty = series(first, last, 99)
        symbols = [{"symbol": f"S{i}", "spot_token": i} for i in range(1, 9)]
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-12-22"))
        save_candles(256265, "day", nifty[-400:])
        start, end, rules = date(2016, 1, 1), date(2025, 12, 31), engine.available_rule_sets()["current"]

        def go():
            rid = engine.create_run("daily_sweep", "current", start, end)
            with mock.patch("backend.backtest.engine.fno_universe", return_value=symbols):
                return engine.run_backtest(rid, "daily_sweep", rules, start, end, split_date=date(2021, 1, 1))
        with self.assertRaisesRegex(RuntimeError, "Download older daily prices"):
            go()
        save_candles(256265, "day_long", nifty)
        for s in symbols:
            save_candles(s["spot_token"], "day_long", series(first, last, s["spot_token"], market))
        with self.assertRaisesRegex(RuntimeError, "industry"):
            go()
        with self.db.get_db() as conn:
            for i in range(1, 8):                                            # S8 has no industry
                conn.execute("INSERT INTO index_constituents (index_name, symbol, company, industry, series, isin, refreshed_on) "
                             "VALUES (?, ?, ?, 'Power', 'EQ', 'x', '2026-12-22')", (INDEX, f"S{i}", f"S{i}"))
        s = go()
        got = s["daily_sweep"]
        self.assertEqual((len(got["verdicts"]), len(got["groups"]), len(got["checks"])), (2, 18, 10))
        for name in ("Buys", "Sells"):
            for kind in ds.KINDS.values():
                self.assertGreater(got["groups"][f"{name}, {kind} · whole period"]["trades"], 10)
        self.assertEqual(s["groups"]["shortlisted"]["n"],
                         sum(got["groups"][f"{n}, the stock alone · whole period"]["trades"] for n in ("Buys", "Sells")))


class WiringTests(unittest.TestCase):
    def test_offered_with_fixed_dates(self):
        from backend.backtest import batch, engine
        self.assertIn("daily_sweep", engine.SEGMENTS)
        self.assertNotIn("daily_sweep", dict(batch.JOBS))
        page = (Path(__file__).parents[1] / "frontend/src/app/rule-backtests/page.tsx").read_text()
        self.assertIn(f'segment: "daily_sweep", start: "{X["start"]}", end: "{X["end"]}", split: "{X["split"]}"', page)
        with self.assertRaisesRegex(ValueError, "fixed dates"):
            engine.start_backtest("daily_sweep", "current", date(2020, 1, 1), date(2025, 12, 31))
        other = next(k for k in engine.available_rule_sets() if k != "current")
        with self.assertRaisesRegex(ValueError, "current rules"):
            engine.start_backtest("daily_sweep", other, date(2016, 1, 1), date(2025, 12, 31))


if __name__ == "__main__":
    unittest.main()
