"""The sweep entered after the break of structure, on 2022-2025 prices (1 Jan 2027, backtest only)."""

import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from backend.backtest import sweep_2016, sweep_bos as sb, sweep_older as so
from tests._support import IsolatedStateTestCase
from tests.test_sweep_older import prices


def rows(results, setup=sb.MAIN, **kw):
    return [{"setup": setup, "status": "closed", "pnl_r": r, "cost_r": .05, "direction": "short" if i % 3 else "long", "lot_fits": i % 2 == 0,
             "signal_ts": f"{date(2022, 1, 3) + timedelta(days=23 * i)}T10:15:00", **kw} for i, r in enumerate(results)]


class SummaryTests(unittest.TestCase):
    def ok(self, results):
        got = sb.summary(rows(results) + rows([.1] * 9, sb.BASE))
        return got["verdicts"][sb.NAMES[sb.MAIN]], [c["ok"] for c in got["checks"]], got

    def test_the_pass_mark(self):
        good = [1.0, -.5] * 30
        self.assertEqual(self.ok(good)[:2], (True, [True] * 3))
        self.assertEqual(self.ok(good[:48])[1], [False, True, True])                       # too few
        self.assertEqual(self.ok([1.0, -.5] * 16 + [-.1] * 28)[1], [True, False, True])    # one bad half
        self.assertEqual(self.ok(([-.1] * 11 + [8.0]) * 5)[1], [True, True, False])        # five lucky trades
        self.assertFalse(sb.summary([])["verdicts"][sb.NAMES[sb.MAIN]])

    def test_lots_that_fit_are_shown_not_judged(self):
        ok, _, got = self.ok([-.5, 1.0] * 30)                                              # every trade that fits loses
        self.assertTrue(ok)
        self.assertEqual(got["groups"][f"{sb.NAMES[sb.MAIN]} · one lot fits your risk limit"]["avg_r"], -.5)
        self.assertTrue(any("in 30 of 60 trades" in n for n in got["notes"]))


class TradesTests(IsolatedStateTestCase, unittest.TestCase):
    def test_exactly_the_2016_rules(self):
        from backend.backtest import engine
        from backend.signals import liquidity_sweep as ls
        p = ls.params({**engine._sweep_settings(), "min_stop_pct": .3, "volume_mult": 1.0})
        x = {**sb.settings(), "start": "2025-06-02", "end": "2026-09-15", "event_days": []}
        n = 0
        with mock.patch("backend.signals.regime.regime_at", return_value="SIDEWAYS"):
            for seed in range(4):
                daily, hourly = prices(date(2024, 12, 2), date(2026, 9, 30), seed)
                args = (p, x, ls.exit_rule("stock_futures", p), 2, 4.0, ([], []))
                old = [t for t in sweep_2016.stock_trades("A", hourly, daily, *args) if t["setup"] == "sweep16_bos"]
                got = sb.stock_trades({"symbol": "A", "lot_size": 500}, hourly, daily, 1000.0, *args)
                new = [t for t in got if t["setup"] == sb.MAIN]
                keys = ("signal_ts", "direction", "entry", "stop", "target", "status", "pnl_r")
                self.assertEqual([[t[k] for k in keys] for t in new], [[t[k] for k in keys] for t in old])
                self.assertEqual({t["setup"] for t in got} - {sb.MAIN, sb.BASE}, set())
                for t in got:
                    self.assertEqual(t["shortlisted"], t["setup"] == sb.MAIN)
                    self.assertAlmostEqual(t["lot_risk_today"], abs(t["entry"] - t["stop"]) / t["entry"] * 500_000, delta=1)
                    self.assertEqual(t["lot_fits"], t["lot_risk_today"] <= 10_000)
                n += len(new)
        self.assertGreater(n, 0)

    def test_unknown_lot_size(self):
        self.assertIsNone(sb.lot_risk({"entry": 100, "stop": 98}, None, 100))


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    SYMBOLS = [{"symbol": "A", "spot_token": 1, "lot_size": 100}, {"symbol": "B", "spot_token": 2, "lot_size": 100}]

    def test_needs_prices_then_runs(self):
        from backend.backtest import engine
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-12-22"))
        with mock.patch("tests.test_sweep_older.is_trading_day", side_effect=lambda d: d.weekday() < 5):
            short, _ = prices(date(2023, 1, 2), date(2025, 12, 12), 7)
        save_candles(256265, "day", [{**r, "date": datetime.fromisoformat(r["ts"])} for r in short])
        start, end, rules = date(2022, 1, 1), date(2025, 11, 30), engine.available_rule_sets()["current"]
        with mock.patch("backend.backtest.engine.fno_universe", return_value=self.SYMBOLS):
            rid = engine.create_run("sweep_bos", "current", start, end)
            with self.assertRaisesRegex(RuntimeError, "Download older"):
                engine.run_backtest(rid, "sweep_bos", rules, start, end)
            with mock.patch("tests.test_sweep_older.is_trading_day", side_effect=lambda d: d.weekday() < 5):
                for token in (256265, 1, 2):
                    daily, hourly = prices(date(2020, 6, 1), date(2025, 12, 12), token)
                    for interval, b in ((so.DAILY, daily), (so.HOURLY, hourly)):
                        save_candles(token, interval, [{**r, "date": datetime.fromisoformat(r["ts"])} for r in b])
            rid = engine.create_run("sweep_bos", "current", start, end)
            s = engine.run_backtest(rid, "sweep_bos", rules, start, end, split_date=date(2024, 1, 1))
        got = s["sweep_bos"]
        self.assertEqual(len(got["checks"]), 3)
        self.assertEqual(s["groups"]["shortlisted"]["n"], got["groups"][f"{sb.NAMES[sb.MAIN]} · whole period"]["trades"])
        self.assertGreater(got["groups"][f"{sb.NAMES[sb.BASE]} · whole period"]["trades"], 0)
        self.assertNotIn("fair value gap", str(s.get("funnel")))

    def test_fixed_dates_and_current_rules_only(self):
        from backend.backtest import engine
        with self.assertRaisesRegex(ValueError, "fixed dates"):
            engine.start_backtest("sweep_bos", "current", date(2023, 1, 1), date(2025, 11, 30))
        other = next(k for k in engine.available_rule_sets() if k != "current")
        with self.assertRaisesRegex(ValueError, "current rules"):
            engine.start_backtest("sweep_bos", other, date(2022, 1, 1), date(2025, 11, 30))


class WiringTests(unittest.TestCase):
    def test_offered_alone_with_the_same_dates_on_the_page(self):
        from backend.backtest import batch, engine
        self.assertIn("sweep_bos", engine.SEGMENTS)
        self.assertNotIn("sweep_bos", dict(batch.JOBS))
        x, old = sb.settings(), so.settings()
        self.assertEqual([x[k] for k in ("start", "split", "end")], [old[k] for k in ("start", "split", "end")])
        page = (Path(__file__).parents[1] / "frontend/src/app/rule-backtests/page.tsx").read_text()
        self.assertIn(f'segment: "sweep_bos", start: "{x["start"]}", end: "{x["end"]}", split: "{x["split"]}"', page)


if __name__ == "__main__":
    unittest.main()
