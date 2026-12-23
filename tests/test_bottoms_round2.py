"""Daily bottoms, round 2 (23 Dec 2026): versions, exits, controls, pass bar, the separate older prices, wiring."""

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.backtest import bottoms_round2 as b2
from backend.backtest import turning_points as tp
from tests._support import IsolatedStateTestCase
from tests.test_turning_points_backtest import walk
from tests.test_volume_reclaim_backtest import LAST

BASE, X = b2.base_cfg(), b2.settings()


def pick(sigs, version):
    return [(s["t"], round(s["stop"], 6)) for s in sigs if s["version"] == version]


class SignalTests(unittest.TestCase):
    def test_current_is_exactly_round_one(self):
        n = 0
        for seed in range(8):
            bars = walk(900, seed)
            one = [(s["t"], round(s["stop"], 6)) for s in tp.find_signals(bars, "day", BASE)
                   if s["version"] == "div_adx" and s["direction"] == "long"]
            sigs = b2.find_signals(bars, BASE, X)
            self.assertEqual(pick(sigs, "current"), one)
            self.assertEqual(pick(sigs, "trail"), one)
            self.assertEqual(pick(sigs, "hold40"), one)
            n += len(one)
        self.assertGreater(n, 0)

    def test_each_version_changes_one_thing(self):
        from backend.signals.indicators import adx, sma
        seen = dict.fromkeys(b2.VERSIONS, 0)
        for seed in range(30):
            bars = walk(900, seed)
            ax, ma = adx(bars, 14), sma([b["close"] for b in bars], 200)
            sigs = b2.find_signals(bars, BASE, X)
            current = set(pick(sigs, "current"))
            self.assertLessEqual(set(pick(sigs, "adx25")), current)
            for s in sigs:
                t, v = s["t"], s["version"]
                seen[v] += 1
                self.assertLess(bars[t]["close"], ma[t])
                self.assertTrue(ax[t - 2] > ax[t - 1] > ax[t] >= (25 if v == "adx25" else 20))
                if v == "close2":
                    self.assertGreater(bars[t]["close"], max(b["high"] for b in bars[t - 2:t]))
        self.assertGreater(min(seen.values()), 0, seen)
        self.assertLess(seen["rsi30"], seen["current"])

    def test_later_bars_never_change_a_signal(self):
        bars = walk(900, 4)
        full = b2.find_signals(bars, BASE, X)
        self.assertTrue(full)
        for cut in (400, 633, 811):
            self.assertEqual(sorted((s["version"], s["t"]) for s in full if s["t"] < cut),
                             sorted((s["version"], s["t"]) for s in b2.find_signals(bars[:cut], BASE, X)))


class ExitTests(unittest.TestCase):
    CFGS = {v: b2.exit_cfg(v, BASE, X) for v in (*b2.VERSIONS, *b2.CONTROLS)}

    def trade(self, version, after):
        t0 = date(2018, 1, 1)
        bars = [{"ts": f"{t0 + timedelta(days=i)}T00:00:00", "open": o, "high": h, "low": lo, "close": c, "volume": 1}
                for i, (o, h, lo, c) in enumerate([(100, 101, 99, 100), *after])]
        sig = {"version": version, "direction": "long", "t": 0, "first": 0, "atr": 2.0, "stop": 95.0}
        return b2.make_trade("X", sig, bars, 0.0, 0.0, self.CFGS, [])[0]

    def test_a_big_winner(self):
        up = [(100 + i, 101.5 + i, 99.5 + i, 101 + i) for i in range(18)] + [(112, 112, 108, 109)]
        fixed, trail = self.trade("current", up), self.trade("trail", up)
        self.assertEqual((fixed["exit_reason"], fixed["pnl_r"], fixed["setup"]), ("target", 2.0, "b2_current"))
        self.assertGreater(trail["pnl_r"], 2.0)
        self.assertEqual((trail["target"], trail["rr"]), (None, None))

    def test_time_limits(self):
        quiet = [(100, 101, 99, 100.5)] * 45
        days = {v: (date.fromisoformat(self.trade(v, quiet)["exit_ts"][:10]) - date(2018, 1, 1)).days
                for v in ("current", "trail", "hold40", "ordinary", "ordinary_hold40")}
        self.assertEqual(days, {"current": 20, "trail": 20, "hold40": 40, "ordinary": 20, "ordinary_hold40": 40})

    def test_random_prices_earn_nothing_before_costs(self):
        rs = {}
        for seed in range(120):
            bars = walk(900, 5000 + seed)
            for sig in b2.find_signals(bars, BASE, X) + b2.control_signals(bars, str(seed), 200, BASE):
                t, _ = b2.make_trade("X", sig, bars, 0.0, 0.0, self.CFGS, [])
                if t and t["status"] == "closed":
                    rs.setdefault(sig["version"], []).append(t["pnl_r"])
        self.assertEqual(set(rs), {*b2.VERSIONS, *b2.CONTROLS})
        for v, r in rs.items():
            avg = sum(r) / len(r)
            se = (sum((x - avg) ** 2 for x in r) / len(r) / len(r)) ** 0.5
            self.assertLess(abs(avg), max(0.05, 3.3 * se), (v, len(r), avg))


class PassBarTests(unittest.TestCase):
    @staticmethod
    def rows(version, r, year, n=72):
        return [{"setup": b2.name_of(version), "status": "closed", "cost_r": 0.02, "pnl_r": r[i % len(r)],
                 "signal_ts": f"{year + i % 3}-{i % 12 + 1:02d}-05T00:00:00"} for i in range(n)]

    def verdict(self, first, second, recent, version="current", control="ordinary"):
        base = [t for y in (2016, 2020, 2024) for t in self.rows(control, [0.1, -0.1], y)]
        s = b2.summary(self.rows(version, first, 2016) + self.rows(version, second, 2020)
                       + self.rows(version, recent, 2024) + base)
        return next(x for x in s["rows"] if x["name"] == b2.VERSIONS[version])

    def test_pass_and_each_failure(self):
        good, bad = [1.0, 0.9, 0.8, -0.5, 0.7], [-1.0, 0.5]
        self.assertTrue(self.verdict(good, good, good)["passed"])
        self.assertIn("profitable after costs in both halves", self.verdict(good, bad, good)["failed"])
        self.assertEqual(self.verdict(good, good, bad)["failed"], ["profitable since 2024"])
        noisy = self.verdict([2.0, -1.0, -1.0, 0.4], [2.0, -1.0, -1.0, 0.4], good)
        self.assertIn("2016-2023 average above the luck margin", noisy["failed"])

    def test_exit_versions_use_their_own_ordinary_days(self):
        good = [1.0, 0.9, 0.8, -0.5, 0.7]
        self.assertTrue(self.verdict(good, good, good, "trail", "ordinary_trail")["passed"])
        self.assertIn("better than ordinary days in both halves", self.verdict(good, good, good, "trail")["failed"])

    def test_margin_is_wider_than_round_one(self):
        rows = self.rows("current", [1.0, -0.5, 0.2], 2016)
        self.assertAlmostEqual(tp._block(rows, 7, 2.64)["margin_r"] / tp._block(rows, 7)["margin_r"], 1.32, delta=0.02)


class Client:
    def __init__(self, series):
        self.series, self.calls = series, 0

    def historical_data(self, token, start, stop, interval, continuous=False, oi=False):
        self.calls += 1
        return [b for b in self.series.get(token, []) if start <= b["date"] <= stop]


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    SYMBOLS = [{"symbol": "A", "spot_token": 1}, {"symbol": "B", "spot_token": 2}, {"symbol": "NEW", "spot_token": 3}]

    def setUp(self):
        super().setUp()
        from backend.backtest import data
        before = dict(data.PROGRESS)
        self.addCleanup(lambda: (data.PROGRESS.clear(), data.PROGRESS.update(before)))
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-12-22"))
        self.series = {}
        for token, seed, n in ((256265, 99, 2950), (1, 1, 2950), (2, 2, 2950), (3, 3, 100)):
            self.series[token] = [{**b, "date": datetime.fromisoformat(b["ts"])} for b in walk(n, seed)]
        save_candles(256265, "day", self.series[256265][-600:])
        save_candles(1, "day", self.series[1][-600:])

    def download(self, client):
        from backend.backtest.data import download_older_daily
        with mock.patch("backend.backtest.data.fno_universe", return_value=self.SYMBOLS):
            return download_older_daily(client, now=datetime.combine(LAST, datetime.min.time()) + timedelta(days=1, hours=1), sleep=lambda s: None)

    def test_download_is_kept_apart_and_resumes(self):
        from backend.marketdata.candles import count_stored, get_candles
        client = Client(self.series)
        out = self.download(client)
        self.assertEqual((out["series"], out["errors"], out["already_there"]), (4, [], 0))
        self.assertEqual(count_stored(1, "day"), 600)                       # the live series is untouched
        self.assertLess(get_candles(1, "day_long")[0]["ts"], "2016")
        calls = client.calls
        self.assertEqual((self.download(client)["already_there"], client.calls), (4, calls))   # nothing fetched twice

    def test_full_run(self):
        from backend.backtest import engine
        start, end, rules = date(2016, 1, 1), date(2026, 12, 22), engine.available_rule_sets()["current"]
        with mock.patch("backend.backtest.engine.fno_universe", return_value=self.SYMBOLS):
            rid = engine.create_run("bottoms_round2", "current", start, end)
            with self.assertRaisesRegex(RuntimeError, "Download older daily prices"):
                engine.run_backtest(rid, "bottoms_round2", rules, start, end)
            self.download(Client(self.series))
            rid = engine.create_run("bottoms_round2", "current", start, end)
            s = engine.run_backtest(rid, "bottoms_round2", rules, start, end, split_date=date(2020, 1, 1))
        rows = s["bottoms_round2"]["rows"]
        self.assertEqual([r["control"] for r in rows], [False] * 6 + [True] * 3)
        self.assertGreater(rows[6]["first"]["trades"], 0)
        self.assertGreater(rows[6]["recent"]["trades"], 0)
        self.assertEqual(s["groups"]["shortlisted"]["n"], rows[0]["old"]["trades"] + rows[0]["recent"]["trades"])


class WiringTests(unittest.TestCase):
    def test_backtest_only_with_fixed_dates(self):
        from backend.backtest import batch, engine
        from backend.routers.rule_backtests import RunRequest
        self.assertNotIn("bottoms_round2", dict(batch.JOBS))
        RunRequest(segment="bottoms_round2", rule_set="current", start_date="2016-01-01", end_date="2026-12-22")
        with self.assertRaisesRegex(ValueError, "fixed dates"):
            engine.start_backtest("bottoms_round2", "current", date(2024, 1, 1), date(2026, 12, 22))


if __name__ == "__main__":
    unittest.main()
