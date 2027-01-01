"""Which parts of the sweep's score pick better trades (1 Jan 2027, backtest only)."""

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.backtest import sweep_2016, sweep_older
from backend.backtest import sweep_score as sc
from tests._support import IsolatedStateTestCase
from tests.test_sweep_older import prices

X = {"start": "2016-01-01", "split": "2022-01-01", "end": "2025-11-30", "total_high": 80,
     "pass_bar": {"min_trades": 20, "luck_z": 2.5}}


def trade(i, r, year=None, **parts):
    """One closed trade; ``i`` spreads them over months, half of them in each period."""
    year = year or (2018 if i % 2 else 2023)
    factors = {"level": 15.0, "depth": 10.0, "sweep_volume": 16.0, "reclaim_close": 10.0, "reclaim_speed": 15.0, **parts}
    return {"signal_ts": f"{year}-{i // 2 % 12 + 1:02d}-10T10:15:00", "status": "closed", "pnl_r": r, "cost_r": 0.1, "symbol": "A",
            "factors": factors, "score": round(sum(factors.values()))}


class SummaryTests(unittest.TestCase):
    def test_a_part_that_ranks_passes_and_the_others_do_not(self):
        # a strong close wins; depth has nothing to do with it
        rows = [trade(i, (1.0 if i // 2 % 2 else -1.0) + (i % 7) / 100, reclaim_close=18.0 if i // 2 % 2 else 4.0,
                      depth=18.0 if i // 4 % 2 else 2.0) for i in range(160)]
        got = sc.summary(rows, X)
        self.assertTrue(got["verdicts"][sc.PARTS["reclaim_close"]])
        self.assertFalse(got["verdicts"][sc.PARTS["depth"]])
        self.assertNotIn(sc.PARTS["reclaim_speed"], got["verdicts"])              # 15 points for every trade
        self.assertIn(sc.PARTS["reclaim_speed"], got["notes"][0])
        self.assertIn(sc.PARTS["level"], got["notes"][0])

    def test_it_has_to_work_in_both_periods(self):
        rows = [trade(i, (1.0 if (i // 2 % 2) == (i % 2) else -1.0) + (i % 7) / 100, reclaim_close=18.0 if i // 2 % 2 else 4.0)
                for i in range(160)]
        self.assertFalse(sc.summary(rows, X)["verdicts"][sc.PARTS["reclaim_close"]])

    def test_the_cut_comes_from_the_first_period(self):
        rows = [trade(i, 0.1, reclaim_close=float(i % 20) + (0 if i % 2 else 50)) for i in range(160)]
        check = next(c["check"] for c in sc.summary(rows, X)["checks"] if c["check"].startswith(sc.PARTS["reclaim_close"]))
        self.assertIn("(10 or more", check)                                        # middle of 1, 3, ... 19, not of the later 50s

    def test_better_but_losing_does_not_pass_the_whole_score(self):
        rows = [trade(i, (-0.1 if i // 2 % 2 else -1.0) + (i % 7) / 1000, level=25.0 if i // 2 % 2 else 15.0,
                      reclaim_close=18.0 if i // 2 % 2 else 4.0) for i in range(160)]
        got = sc.summary(rows, X)
        self.assertTrue(got["verdicts"][sc.PARTS["level"]])
        self.assertFalse(got["verdicts"][sc.PARTS[sc.TOTAL]])
        self.assertEqual([c["ok"] for c in got["checks"] if c["check"].startswith(sc.PARTS[sc.TOTAL])], [True, True, True, False])

    def test_no_trades(self):
        self.assertEqual(sc.summary([], X)["verdicts"], {})


class GapTests(unittest.TestCase):
    def test_a_good_period_with_more_high_scores_is_not_a_gap(self):
        good = [trade(2 * i, 1.0, 2018) for i in range(40)]
        bad = [trade(2 * i, -1.0, 2023) for i in range(40)]
        self.assertAlmostEqual(sc.gap([(good[:35], good[35:]), (bad[:5], bad[5:])], 2.5)[0], 0.0)

    def test_one_month_counts_once(self):
        one = [{**trade(0, r), "signal_ts": "2018-01-10T10:15:00"} for r in (1, .5, 0, -1)]
        spread = [{**trade(0, r), "signal_ts": f"2018-{m:02d}-10T10:15:00"} for m, r in enumerate((1, .5, 0, -1), 1)]
        self.assertIsNone(sc.gap([(one[:2], one[2:])], 2.5))
        self.assertAlmostEqual(sc.gap([(spread[:2], spread[2:])], 2.5)[0], 1.25)
        self.assertIsNone(sc.gap([(spread, [])], 2.5))


class TradesTests(IsolatedStateTestCase, unittest.TestCase):
    def test_the_same_trades_as_todays_rules_with_their_score_parts(self):
        from backend.backtest import engine
        from backend.signals import liquidity_sweep as ls
        p = ls.params({**engine._sweep_settings(), "min_stop_pct": 0.3, "volume_mult": 1.0})
        rule = ls.exit_rule("stock_futures", p)
        first, last = date(2024, 12, 2), date(2026, 9, 30)
        x = {**sweep_older.settings(), "start": "2025-06-02", "end": "2026-09-15", "event_days": []}
        seen = 0
        keys = ("signal_ts", "direction", "entry", "stop", "status", "exit_ts", "exit_reason", "pnl_r", "cost_r", "score")
        with mock.patch("backend.signals.regime.regime_at", return_value="SIDEWAYS"):
            for seed in range(5):
                daily, hourly = prices(first, last, seed)
                args = ("A", hourly, daily, p, x, rule, 2, 4.0, ([], []))
                mine = sc.stock_trades(*args)
                base = [t for t in sweep_older.stock_trades(*args) if t["setup"] == "sweep_now"]
                self.assertEqual([[t[k] for k in keys] for t in mine], [[t[k] for k in keys] for t in base])
                for t in mine:
                    self.assertEqual(set(t["factors"]), set(sc.PARTS) - {sc.TOTAL})
                    self.assertEqual(round(sum(t["factors"].values())), t["score"])
                seen += len(mine)
        self.assertGreater(seen, 10)


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    SYMBOLS = [{"symbol": "A", "spot_token": 1}, {"symbol": "B", "spot_token": 2}]

    def test_run_over_both_price_sets(self):
        from backend.backtest import engine
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-12-22"))
        start, end, rules = date(2016, 1, 1), date(2025, 11, 30), engine.available_rule_sets()["current"]

        def go():
            rid = engine.create_run("sweep_score", "current", start, end)
            return rid, engine.run_backtest(rid, "sweep_score", rules, start, end, split_date=date(2022, 1, 1))
        with mock.patch("tests.test_sweep_older.is_trading_day", side_effect=lambda d: d.weekday() < 5), \
                mock.patch("backend.backtest.engine.fno_universe", return_value=self.SYMBOLS):
            series = {token: [[{**b, "date": datetime.fromisoformat(b["ts"])} for b in part]
                              for part in prices(date(2015, 1, 1), date(2025, 12, 31), token)] for token in (256265, 1, 2)}
            save_candles(256265, "day", series[256265][0][-600:])
            save_candles(256265, "day_long", series[256265][0])
            with self.assertRaisesRegex(RuntimeError, "Download 2016"):
                go()
            for token in (1, 2):
                daily, hourly = series[token]
                save_candles(token, "day_long", daily)
                save_candles(token, sweep_2016.HOURLY, [b for b in hourly if "2015-09-01" <= b["ts"] < "2022-01-20"])
            with self.assertRaisesRegex(RuntimeError, "Download older 1H"):
                go()
            for token in (1, 2):
                save_candles(token, sweep_older.HOURLY, [b for b in series[token][1] if b["ts"] >= "2021-09-01"])
            rid, s = go()
        rows = engine.get_run(rid, with_trades=True)["trades"]
        done = [t for t in rows if t["status"] == "closed"]
        self.assertEqual(s["groups"]["shortlisted"]["n"], len(done))               # none lost to the position book
        years = {t["signal_ts"][:4] for t in done}
        self.assertTrue(min(years) < "2022" <= max(years), years)
        self.assertEqual(len({(t["symbol"], t["signal_ts"]) for t in rows}), len(rows))        # no sweep from both price sets
        self.assertTrue(all(t["factors"]["reclaim_speed"] == 15 for t in done))
        got = s["sweep_score"]
        self.assertIn(sc.PARTS["reclaim_speed"], got["notes"][0])
        self.assertEqual(sum(got["groups"][k]["trades"] for k in got["groups"] if k.startswith("All sweeps")), len(done))


class WiringTests(unittest.TestCase):
    def test_offered_with_the_same_dates_on_the_page(self):
        from pathlib import Path
        from backend.backtest import batch, engine
        x = sc.settings()
        self.assertIn("sweep_score", engine.SEGMENTS)
        self.assertNotIn("sweep_score", dict(batch.JOBS))
        page = (Path(__file__).parents[1] / "frontend/src/app/rule-backtests/page.tsx").read_text()
        self.assertIn(f'segment: "sweep_score", start: "{x["start"]}", end: "{x["end"]}", split: "{x["split"]}"', page)
        self.assertEqual((x["start"], x["end"]), (sweep_2016.settings()["start"], sweep_older.settings()["end"]))
        day_after = date.fromisoformat(sweep_2016.settings()["end"]) + timedelta(days=1)
        self.assertEqual(day_after.isoformat(), x["split"])
        self.assertEqual(x["split"], sweep_older.settings()["start"])              # no gap and no overlap

    def test_fixed_dates_and_current_rules_only(self):
        from backend.backtest import engine
        with self.assertRaisesRegex(ValueError, "fixed dates"):
            engine.start_backtest("sweep_score", "current", date(2017, 1, 1), date(2025, 11, 30))
        other = next(k for k in engine.available_rule_sets() if k != "current")
        with self.assertRaisesRegex(ValueError, "current rules"):
            engine.start_backtest("sweep_score", other, date(2016, 1, 1), date(2025, 11, 30))

    def test_api_accepts_it(self):
        from backend.routers.rule_backtests import RunRequest
        RunRequest(segment="sweep_score", rule_set="current", start_date=datetime(2016, 1, 1).date(), end_date=date(2025, 11, 30))


if __name__ == "__main__":
    unittest.main()
