"""Sharp dips bought and sharp rallies sold, Oct 2022 - Dec 2026 (2 Jan 2027, backtest only)."""

import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from backend.backtest import dip_buying as db
from tests._support import IsolatedStateTestCase
from tests.test_daily_sweep import series

X = db.settings()
COSTS = {"long": 12.0, "short": 4.0, "roll": 4.0}


def trend(up=True, n=230):
    """A steady trend; the last days are free for a test to change."""
    d = date(2023, 1, 2)
    out = []
    for i in range(n):
        p = 100.0 + i * .2 if up else 200.0 - i * .2
        out.append({"ts": f"{d + timedelta(days=i)}T00:00:00", "open": p, "high": p + 1, "low": p - 1, "close": p, "volume": 1_000_000})
    return out


def put(bars, first, closes):
    for i, c in enumerate(closes, first):
        bars[i].update(open=bars[i - 1]["close"], close=c, high=max(c, bars[i - 1]["close"]) + .5, low=min(c, bars[i - 1]["close"]) - .5)
    return bars


class RuleTests(unittest.TestCase):
    def test_buys_a_dip_and_leaves_after_the_bounce(self):
        bars = put(trend(), 215, [141, 138, 137, 141, 143])
        sigs = [s for s in db.find_signals(bars, X) if 214 < s["t"] < 218]
        self.assertEqual([(s["t"], s["direction"]) for s in sigs], [(216, "long"), (217, "long")])
        self.assertEqual(db.exit_index(bars, 217, "long", X), (219, "back_past_average"))      # closes above its 5-day average on 218
        t, _ = db.make_trade("A", "every", "long", bars, 217, 219, "back_past_average", COSTS, X, [])
        gross = (bars[219]["open"] / bars[218]["open"] - 1) * 100
        self.assertAlmostEqual(t["pnl_r_gross"], gross, places=3)
        self.assertAlmostEqual(t["pnl_r"], gross - .24, places=3)
        self.assertEqual((t["entry_ts"], t["exit_ts"], t["bars_held"]), (bars[218]["ts"], bars[219]["ts"], 1))

    def test_sells_are_the_mirror(self):
        bars = put(trend(up=False), 215, [159, 162, 163, 159, 157])
        sigs = [s for s in db.find_signals(bars, X) if 214 < s["t"] < 218]
        self.assertEqual({s["direction"] for s in sigs}, {"short"})
        self.assertEqual(db.exit_index(bars, 217, "short", X), (219, "back_past_average"))
        t, _ = db.make_trade("A", "every", "short", bars, 217, 219, "x", COSTS, X, [])
        self.assertAlmostEqual(t["pnl_r_gross"], (1 - bars[219]["open"] / bars[218]["open"]) * 100, places=3)
        self.assertGreater(t["pnl_r"], 0)

    def test_time_limit_open_trades_and_splits(self):
        bars = put(trend(), 215, [141 - 2 * i for i in range(15)])
        self.assertEqual(db.exit_index(bars, 215, "long", X), (226, "time_stop"))              # the 10th close is day 225
        self.assertEqual(db.exit_index(bars[:226], 215, "long", X), (None, None))
        t, _ = db.make_trade("A", "every", "long", bars[:226], 215, None, None, COSTS, X, [])
        self.assertEqual((t["status"], t["pnl_r"]), ("open", None))
        self.assertEqual(db.make_trade("A", "every", "long", bars, 215, 226, "x", COSTS, X, [220])[1], "split or bonus")

    def test_later_bars_never_change_a_signal(self):
        bars = series(date(2020, 1, 1), date(2024, 1, 1), 5)
        full = db.find_signals(bars, X)
        self.assertGreater(len(full), 30)
        for cut in (400, 613, 900):
            self.assertEqual([s for s in full if s["t"] < cut], db.find_signals(bars[:cut], X))

    def test_random_prices_earn_nothing_before_costs(self):
        got = {"long": [], "short": []}
        for seed in range(80):
            bars = series(date(2020, 1, 1), date(2024, 1, 1), 300 + seed)
            for s in db.find_signals(bars, X):
                t, _ = db.make_trade("A", "every", s["direction"], bars, s["t"], *db.exit_index(bars, s["t"], s["direction"], X), COSTS, X, [])
                if t and t["status"] == "closed":
                    got[s["direction"]].append((seed, t["pnl_r_gross"]))
        for side, rows in got.items():
            avg = sum(r for _, r in rows) / len(rows)
            bets = {}
            for seed, r in rows:
                bets[seed] = bets.get(seed, 0) + r - avg
            self.assertLess(abs(avg), 3.5 * sum(v * v for v in bets.values()) ** .5 / len(rows), (side, avg, len(rows)))


class AccountTests(unittest.TestCase):
    def test_at_most_ten_and_the_sharpest_dips_first(self):
        def t(sym, day, out, extreme):
            return {"symbol": sym, "direction": "long", "entry_ts": f"2023-01-{day:02d}", "exit_ts": out and f"2023-01-{out:02d}", "extreme": extreme}
        rows = [t("A", 2, 5, 9), t("B", 2, 6, 1), t("C", 2, 4, 5), t("D", 4, 9, 7), t("E", 5, None, 7), t("F", 20, 21, 1)]
        self.assertEqual([r["symbol"] for r in db.account(rows, 2)], ["B", "C", "D", "F"])        # C leaves on the 4th: D takes its place
        self.assertEqual([r["symbol"] for r in db.account(rows[4:], 1)], ["E"])                    # an open trade keeps its place
        self.assertTrue(all(r["shortlisted"] and r["setup"] == "dip_account_buy" for r in db.account(rows, 2)))


class SummaryTests(unittest.TestCase):
    def rows(self, kind, results, side="long"):
        out = []
        for i, r in enumerate(results):
            d = date(2022, 10, 11) + timedelta(days=4 * i)
            out.append({"setup": db.setup_of(kind, side), "status": "closed", "pnl_r": r, "cost_r": .24, "signal_ts": f"{d}", "exit_ts": f"{d + timedelta(days=3)}"})
        return out

    def checks(self, mine, other=(.05, -.05) * 190):
        got = db.summary(self.rows("account", mine) + self.rows("ordinary", other))
        return got["verdicts"]["Buys, ten trades at most"], [c["ok"] for c in got["checks"] if c["check"].startswith("Buys")]

    def test_the_pass_mark(self):
        good = [1.0, .8, -.9] * 125
        self.assertEqual(self.checks(good), (True, [True] * 6))
        self.assertEqual(self.checks(good[:200])[1][0], False)
        self.assertEqual(self.checks([2.0, -1.0] * 188)[1], [True, False, True, True, True, True])      # money, but half winners
        self.assertEqual(self.checks([1.0, .8, -2.5] * 125)[1][1:3], [True, False])                     # 67% winners that lose
        self.assertEqual(self.checks(good, other=(2.0,) * 380)[1][4], False)
        self.assertFalse(any(db.summary([])["verdicts"].values()))
        self.assertEqual(db.largest_drop(self.rows("account", [3, -1, -2, 2, -4])), 5.0)


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    def test_a_full_run(self):
        from backend.backtest import engine
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        first, last = date(2021, 1, 1), date(2027, 1, 1)
        symbols = [{"symbol": f"S{i}", "spot_token": i} for i in range(1, 25)]
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-12-22"))
        nifty = series(first, last, 99)
        save_candles(256265, "day", nifty[-400:])
        start, end, rules = date.fromisoformat(X["start"]), date.fromisoformat(X["end"]), engine.available_rule_sets()["current"]

        def go():
            rid = engine.create_run("dip_buying", "current", start, end)
            with mock.patch("backend.backtest.engine.fno_universe", return_value=symbols):
                return engine.run_backtest(rid, "dip_buying", rules, start, end, split_date=date.fromisoformat(X["split"])), rid
        save_candles(256265, "day_long", nifty[:-60])
        with self.assertRaisesRegex(RuntimeError, "Download older daily prices"):
            go()
        save_candles(256265, "day_long", nifty)
        for s in symbols:
            save_candles(s["spot_token"], "day_long", series(first, last, s["spot_token"]))
        s, rid = go()
        got = s["dip_buying"]
        self.assertEqual((len(got["verdicts"]), len(got["groups"]), len(got["checks"])), (2, 18, 12))
        for name in ("Buys", "Sells"):
            n = [got["groups"][f"{name}, {k} · whole period"]["trades"] for k in db.KINDS.values()]
            self.assertGreater(min(n), 50)
            self.assertLess(n[0], n[1] + 1)
        self.assertEqual(s["groups"]["shortlisted"]["n"], sum(got["groups"][f"{n}, ten trades at most · whole period"]["trades"] for n in ("Buys", "Sells")))
        trades = engine.get_run(rid, with_trades=True)["trades"]
        mine = [t for t in trades if t["setup"] == "dip_account_buy"]
        for t in mine:
            self.assertLessEqual(sum(o["entry_ts"] <= t["entry_ts"] < (o["exit_ts"] or "9") for o in mine), X["max_open"])


class WiringTests(unittest.TestCase):
    def test_offered_with_fixed_dates(self):
        from backend.backtest import batch, engine
        self.assertIn("dip_buying", engine.SEGMENTS)
        self.assertNotIn("dip_buying", dict(batch.JOBS))
        page = (Path(__file__).parents[1] / "frontend/src/app/rule-backtests/page.tsx").read_text()
        self.assertIn(f'segment: "dip_buying", start: "{X["start"]}", end: "{X["end"]}", split: "{X["split"]}"', page)
        with self.assertRaisesRegex(ValueError, "fixed dates"):
            engine.start_backtest("dip_buying", "current", date(2023, 1, 1), date(2026, 12, 31))


if __name__ == "__main__":
    unittest.main()
