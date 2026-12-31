"""The liquidity sweep's last test, on 2016-2021 prices (31 Dec 2026, backtest only)."""

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.backtest import sweep_2016 as sw
from backend.backtest import sweep_older as so
from tests._support import IsolatedStateTestCase
from tests.test_sweep_older import HOURS, Client, prices


def bars(*ohlc, first=0):
    """1H bars from 3 Mar 2025 on; ``first``: which hour of the day the first one is."""
    return [{"ts": f"2025-03-{3 + (first + i) // 7:02d}T{HOURS[(first + i) % 7]}:00", "open": o, "high": h, "low": lo, "close": c,
             "volume": 1000} for i, (o, h, lo, c) in enumerate(ohlc)]


def mirror(rows):
    return [{**b, "open": 200 - b["open"], "high": 200 - b["low"], "low": 200 - b["high"], "close": 200 - b["close"]} for b in rows]


# a swing high at 103 (bar 2), then a sweep to 97.5 (bar 6)
LEAD = [(100, 101, 99.5, 100.5), (100.5, 102, 100, 101.5), (101.5, 103, 101, 102), (102, 102.2, 100, 100.4),
        (100.4, 101, 99, 99.4), (99.4, 99.8, 98, 98.5), (98.5, 99, 97.5, 98.8)]


class BosTests(unittest.TestCase):
    def find(self, *after, s=1, n=8):
        rows = bars(*LEAD, *after)
        if s < 0:
            rows = mirror(rows)
        return sw.find_bos(rows, 6, s, 97.0 if s > 0 else 103.0, 97.5 if s > 0 else 102.5, 60, n)

    def test_a_close_beyond_the_last_swing_not_a_wick(self):
        wick, close = (98.8, 103.5, 98.5, 102.9), (102.9, 104, 102, 103.2)
        for s in (1, -1):
            self.assertEqual(self.find(wick, close, s=s), 8)
            self.assertIsNone(self.find(wick, s=s))
        self.assertIsNone(self.find(wick, close, n=1))                                  # too late

    def test_a_failed_sweep_ends_it(self):
        close = (98, 104, 98, 103.5)
        self.assertIsNone(self.find((98.8, 99, 97.0, 98), close))                       # traded at the stop
        self.assertIsNone(self.find((98.8, 99, 97.2, 97.4), close))                     # closed below the sweep's low
        self.assertEqual(self.find((98.8, 99, 97.2, 98), close), 8)

    def test_only_a_confirmed_swing_counts(self):
        rows = bars(*LEAD[:4], (98.5, 99, 97.5, 98.8), (98.8, 104, 98.5, 103.5))         # 103 has one bar after it, not two
        self.assertIsNone(sw.find_bos(rows, 4, 1, 97.0, 97.5, 60, 8))


class GapTests(unittest.TestCase):
    A = (98.5, 99, 97.5, 98.8)                       # the sweep bar

    def gap(self, *after, b, s=1, first=0):
        rows = bars(self.A, *after, first=first)
        got = sw.find_gap(rows if s > 0 else mirror(rows), 0, b, s)
        return got if got is None or s > 0 else (got[0], 200 - got[1])

    def test_a_gap_before_the_break_is_ordered_at_the_break(self):
        up = [(98.8, 101, 98.7, 100.9), (100.9, 102, 100.5, 101.8), (101.8, 103.5, 101.7, 103.2)]
        for s in (1, -1):
            self.assertEqual(self.gap(*up, b=3, s=s), (3, 100.5))                       # 99 to 100.5, not touched since
        self.assertIsNone(self.gap(*up[:2], (101.8, 103.5, 100.4, 103.2), b=3))        # price has already been back

    def test_the_break_bars_own_gap_is_known_one_bar_later(self):
        up = [(98.8, 99.5, 98.6, 99.2), (99.2, 103.6, 98.9, 103.4)]
        self.assertEqual(self.gap(*up, (103.4, 104, 102, 103.8), b=2), (3, 102))
        self.assertIsNone(self.gap(*up, b=2))                                           # the third candle hasn't closed
        self.assertIsNone(self.gap(*up, (103.4, 104, 99.4, 103.8), b=2))                # no gap after all

    def test_the_largest_candle_unless_the_first_order_filled(self):
        up = [(98.8, 101, 98.7, 100.9), (100.9, 102, 100.5, 101.8), (101.8, 105, 101.7, 104.8)]
        self.assertEqual(self.gap(*up, (104.8, 105.5, 103, 105), b=3), (4, 103))         # the break bar is larger
        self.assertEqual(self.gap(*up, (104.8, 105.5, 100.4, 101), b=3), (3, 100.5))     # the first order filled meanwhile

    def test_an_overnight_jump_is_not_a_gap(self):
        up = [(98.8, 101, 98.7, 100.9), (100.9, 102, 100.5, 101.8), (101.8, 103.5, 100.9, 103.2)]
        self.assertEqual(self.gap(*up, b=3), (3, 100.5))
        self.assertIsNone(self.gap(*up, b=3, first=6))
        self.assertIsNone(self.gap(*up[:2], b=2, first=5))


class OrderTests(unittest.TestCase):
    BUY = {"direction": "long", "entry": 100.0, "stop": 98.0, "target": 104.0}

    def until(self, *ohlc, n=3):
        rows = bars(*ohlc)
        got = sw.gap_until(rows, self.BUY, n)
        return next((i for i, b in enumerate(rows) if b["ts"] == got), got)

    def test_the_target_first_cancels_the_order(self):
        still = (102, 103, 101, 102)
        self.assertEqual(self.until(still, still, still, still), 3)                     # ten bars (here 3), then it ends
        self.assertEqual(self.until(still, (102, 104.5, 101, 104), still, still), 1)
        self.assertEqual(self.until(still, (102, 104.5, 99.9, 104), still, still), 1)   # both in one bar: no win assumed
        self.assertEqual(self.until(still, (102, 104.5, 97.9, 98), still, still), 3)    # ... but a loss is
        self.assertEqual(self.until((99.9, 104.5, 99, 104), still, still, still), 3)    # opened at the entry
        self.assertEqual(self.until((102, 103, 99.9, 103), (103, 105, 102, 104), still, still), 3)  # filled before


class StockTests(IsolatedStateTestCase, unittest.TestCase):
    def test_versions_against_todays_rules(self):
        from backend.backtest import engine
        from backend.signals import liquidity_sweep as ls
        p = ls.params({**engine._sweep_settings(), "min_stop_pct": 0.3, "volume_mult": 1.0})
        rule = ls.exit_rule("stock_futures", p)
        first, last = date(2024, 12, 2), date(2026, 9, 30)
        x = {**sw.settings(), "start": "2025-06-02", "end": "2026-09-15", "event_days": []}
        older = {**so.settings(), "start": x["start"], "end": x["end"], "event_days": []}
        nifty_daily, _ = prices(first, last, 9)
        days = [b["ts"][:10] for b in nifty_daily]
        labels = ["STRONG_UP" if i // 20 % 2 else "SIDEWAYS" for i in range(len(days))]
        seen = {v: 0 for v in sw.NAMES}
        with mock.patch("backend.signals.regime.regime_at", side_effect=lambda lab, i: lab[i] if lab is labels else "SIDEWAYS"):
            for seed in range(8):
                daily, hourly = prices(first, last, seed)
                args = ("A", hourly, daily, p)
                got = sw.stock_trades(*args, x, rule, 2, 4.0, (days, labels))
                by = {v: [t for t in got if t["setup"] == sw.setup_of(v)] for v in sw.NAMES}
                keys = ("signal_ts", "direction", "entry", "stop", "status", "exit_ts", "exit_reason", "pnl_r")
                base = [t for t in so.stock_trades(*args, older, rule, 2, 4.0, (days, labels)) if t["setup"] == "sweep_now"]
                self.assertEqual([[t[k] for k in keys] for t in by["now"]], [[t[k] for k in keys] for t in base])
                for t in by["buys"] + by["buys_day"]:
                    self.assertEqual((t["direction"], t["regime"]), ("long", "STRONG_UP"))
                for t in by["buys_day"]:
                    if t["exit_ts"]:
                        self.assertEqual(t["exit_ts"][:10], t["signal_ts"][:10])
                self.assertFalse(any(t["status"] in ("open", "pending") for t in by["buys_day"]))
                for v in ("fvg", "bos"):
                    self.assertEqual([t["shortlisted"] for t in by[v]], [False] * len(by[v]))
                    for t in by[v]:
                        risk = abs(t["entry"] - t["stop"])
                        self.assertGreaterEqual(100 * risk / t["entry"], 0.29)
                        self.assertAlmostEqual(abs(t["target"] - t["entry"]), 2 * risk, delta=0.03)
                for v in by:
                    done = [t for t in by[v] if t["status"] == "closed"]
                    seen[v] += len(done)
                    for a, b in zip(done, done[1:]):
                        self.assertLessEqual(a["exit_ts"], b["signal_ts"])              # one open trade per stock
        self.assertTrue(all(seen.values()), seen)

    def test_nothing_after_the_order_changes_it(self):
        """Cutting the prices off right after a gap order gives the same order."""
        from backend.backtest import engine
        from backend.signals import liquidity_sweep as ls
        p = ls.params({**engine._sweep_settings(), "min_stop_pct": 0.3, "volume_mult": 1.0})
        rule, x = ls.exit_rule("stock_futures", p), {**sw.settings(), "start": "2025-06-02", "end": "2026-09-15", "event_days": []}
        checked = 0
        with mock.patch("backend.signals.regime.regime_at", return_value="SIDEWAYS"):
            for seed in range(4):
                daily, hourly = prices(date(2024, 12, 2), date(2026, 9, 30), seed)
                full = [t for t in sw.stock_trades("A", hourly, daily, p, x, rule, 2, 4.0, ([], [])) if t["setup"] == "sweep16_fvg"]
                for t in full[:4]:
                    cut = next(i for i, b in enumerate(hourly) if b["ts"] == t["signal_ts"]) + 2
                    part = sw.stock_trades("A", hourly[:cut], daily, p, x, rule, 2, 4.0, ([], []))
                    self.assertIn((t["signal_ts"], t["entry"], t["stop"], t["target"]),
                                  [(u["signal_ts"], u["entry"], u["stop"], u["target"]) for u in part if u["setup"] == "sweep16_fvg"])
                    checked += 1
        self.assertGreater(checked, 3)


def rows(version, results, step=24):
    return [{"setup": sw.setup_of(version), "status": "closed", "pnl_r": r, "cost_r": 0.05, "exit_ts": f"{d}T12:15:00",
             "signal_ts": f"{d}T09:15:00"} for i, r in enumerate(results) for d in [date(2016, 1, 4) + timedelta(days=step * i)]]


class SummaryTests(unittest.TestCase):
    def verdicts(self, *parts):
        got = sw.summary([t for p in parts for t in p])
        return {v: got["verdicts"].get(n) for v, n in sw.NAMES.items()}, got

    def test_the_pass_mark(self):
        good, base = [1.2, 1.0, -0.4] * 30, [0.5, -0.4] * 45
        v, got = self.verdicts(rows("now", base), rows("buys", good), rows("buys_day", good[:60]), rows("fvg", good), rows("bos", base))
        self.assertEqual(v, {"now": False, "buys": True, "buys_day": False, "fvg": True, "bos": None})
        failed = [c["check"] for c in got["checks"] if c["check"].startswith(sw.NAMES["now"]) and not c["ok"]]
        self.assertEqual(failed, ["Today's rules: average clearly above luck"])
        self.assertEqual(len(got["groups"]), 15)

    def test_the_gap_must_beat_entering_at_the_break(self):
        good, base = [1.2, 1.0, -0.4] * 30, [0.5, -0.4] * 45
        self.assertFalse(self.verdicts(rows("now", base), rows("fvg", good), rows("bos", [1.5, 1.1, -0.4] * 30))[0]["fvg"])

    def test_five_lucky_trades_or_one_bad_half_fail(self):
        lucky = [-0.1] * 85 + [6.0] * 5
        half = [1.0, 0.8, -0.4] * 15 + [-0.1] * 45
        v, _ = self.verdicts(rows("now", [0.5, -0.4] * 45), rows("buys", lucky), rows("fvg", half), rows("bos", [-0.5] * 90))
        self.assertEqual((v["buys"], v["fvg"]), (False, False))


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    SYMBOLS = [{"symbol": "A", "spot_token": 1}, {"symbol": "B", "spot_token": 2}, {"symbol": "NEW", "spot_token": 3}]

    def setUp(self):
        super().setUp()
        from backend.backtest import data
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        before = dict(data.PROGRESS)
        self.addCleanup(lambda: (data.PROGRESS.clear(), data.PROGRESS.update(before)))
        ensure_marketdata_tables()
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-12-22"))
        self.series = {}
        with mock.patch("tests.test_sweep_older.is_trading_day", side_effect=lambda d: d.weekday() < 5):
            for token, first in ((256265, date(2015, 1, 1)), (1, date(2015, 1, 1)), (2, date(2015, 1, 1)), (3, date(2024, 1, 1))):
                daily, hourly = prices(first, date(2024, 6, 28) if token == 3 else date(2022, 3, 31), token)
                for interval, b in (("day", daily), ("60minute", hourly)):
                    self.series[token, interval] = [{**r, "date": datetime.fromisoformat(r["ts"])} for r in b]
        save_candles(256265, "day", self.series[256265, "day"][-600:])
        save_candles(1, "60minute", self.series[1, "60minute"][-50:])
        save_candles(1, "60minute_long", self.series[1, "60minute"][-40:])

    def download(self, client):
        from backend.backtest.data import download_older_hourly
        with mock.patch("backend.backtest.data.fno_universe", return_value=self.SYMBOLS):
            return download_older_hourly(client, now=datetime(2026, 12, 31, 12), sleep=lambda s: None, test="sweep_2016")

    def test_download_then_run(self):
        from backend.backtest import engine
        from backend.marketdata.candles import count_stored, get_candles
        start, end, rules = date(2016, 1, 1), date(2021, 12, 31), engine.available_rule_sets()["current"]
        with mock.patch("backend.backtest.engine.fno_universe", return_value=self.SYMBOLS):
            rid = engine.create_run("sweep_2016", "current", start, end)
            with self.assertRaisesRegex(RuntimeError, "Download 2016"):
                engine.run_backtest(rid, "sweep_2016", rules, start, end)
            client = Client(self.series)
            self.assertEqual(self.download(client)["errors"], [])
            self.assertEqual((count_stored(1, "60minute"), count_stored(1, "60minute_long")), (50, 40))    # other prices untouched
            self.assertNotIn((3, "60minute"), client.calls)                              # not listed yet
            stored = get_candles(1, sw.HOURLY)
            self.assertEqual((stored[0]["ts"][:10], stored[-1]["ts"][:10]), ("2015-09-01", "2022-01-19"))
            calls = len(client.calls)
            self.assertEqual((self.download(client)["already_there"], len(client.calls)), (4, calls))
            rid = engine.create_run("sweep_2016", "current", start, end)
            s = engine.run_backtest(rid, "sweep_2016", rules, start, end, split_date=date(2019, 1, 1))
        got = s["sweep_2016"]
        self.assertEqual((len(got["groups"]), len(got["verdicts"])), (15, 4))
        n = got["groups"][f"{sw.NAMES['now']} · whole period"]["trades"]
        self.assertGreater(n, 0)
        self.assertEqual(s["groups"]["shortlisted"]["n"], n)

    def test_missing_early_prices_stop_the_run(self):
        self.download(Client(self.series))
        with self.db.get_db() as conn:
            conn.execute("DELETE FROM candles WHERE interval = ? AND ts < '2017-01-01'", (sw.HOURLY,))
        with self.assertRaisesRegex(RuntimeError, "first half can't be judged"):
            sw.check_prices(self.SYMBOLS, sw.settings())

    def test_fixed_dates_and_current_rules_only(self):
        from backend.backtest import engine
        with self.assertRaisesRegex(ValueError, "fixed dates"):
            engine.start_backtest("sweep_2016", "current", date(2017, 1, 1), date(2021, 12, 31))
        other = next(k for k in engine.available_rule_sets() if k != "current")
        with self.assertRaisesRegex(ValueError, "current rules"):
            engine.start_backtest("sweep_2016", other, date(2016, 1, 1), date(2021, 12, 31))


class WiringTests(unittest.TestCase):
    def test_offered_alone_with_the_same_dates_on_the_page(self):
        from pathlib import Path
        from backend.backtest import batch, engine
        self.assertIn("sweep_2016", engine.SEGMENTS)
        self.assertNotIn("sweep_2016", dict(batch.JOBS))
        page = (Path(__file__).parents[1] / "frontend/src/app/rule-backtests/page.tsx").read_text()
        x = sw.settings()
        self.assertIn(f'start: "{x["start"]}", end: "{x["end"]}", split: "{x["split"]}"', page)

    def test_event_days_are_weekdays_or_the_2020_budget(self):
        days = sw.settings()["event_days"]
        self.assertEqual(days, sorted(set(days)))
        self.assertEqual([d for d in days if date.fromisoformat(d).weekday() > 4], ["2020-02-01"])


if __name__ == "__main__":
    unittest.main()
