"""The liquidity sweep on older prices (31 Dec 2026, backtest only)."""

import random
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.backtest import sweep_older as so
from tests._support import IsolatedStateTestCase
from tradingagents.utils.market_calendar import is_trading_day

HOURS = ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]


def prices(first: date, last: date, seed: int):
    """(daily, hourly) of a sideways stock with uneven hourly volume."""
    rnd, px, d, daily, hourly = random.Random(seed), 100.0, first, [], []
    while d <= last:
        if is_trading_day(d):
            px += rnd.gauss(0, 0.5) - 0.05 * (px - 100)
            today = []
            for h in HOURS:
                o = px
                px = o + rnd.gauss(0, 0.45) - 0.02 * (o - 100)
                today.append({"ts": f"{d}T{h}:00", "open": round(o, 2), "high": round(max(o, px) + abs(rnd.gauss(0, .3)), 2),
                              "low": round(min(o, px) - abs(rnd.gauss(0, .3)), 2), "close": round(px, 2),
                              "volume": int(1000 * rnd.lognormvariate(0, .6))})
            hourly += today
            daily.append({"ts": f"{d}T00:00:00", "open": today[0]["open"], "high": max(b["high"] for b in today),
                          "low": min(b["low"] for b in today), "close": today[-1]["close"], "volume": 1e6})
        d += timedelta(days=1)
    return daily, hourly


def path(*ohlc):
    return [{"ts": f"2025-03-03T{h}:00", "open": o, "high": hi, "low": lo, "close": c, "eod": False}
            for h, (o, hi, lo, c) in zip(HOURS, ohlc)]


BUY = {"direction": "long", "entry": 100.0, "stop": 98.0, "target": 104.0}
FILL = {"fill_price": 100.0, "risk_per_unit": 2.0, "fill_ts": "2025-03-03T09:15:00"}


def steps(*ohlc, c=BUY):
    return so.step_exit(c, path(*ohlc), FILL, "2025-03-10", 1.0, 0.5)


class StepTests(unittest.TestCase):
    def test_entry_at_1r_then_half_an_r_at_1_5r(self):
        got = steps((100, 102.2, 99.5, 102), (102, 102.1, 99.9, 100))
        self.assertEqual((got["exit_reason"], got["pnl_r"]), ("breakeven_stop", 0.0))
        got = steps((100, 103.1, 99.5, 102.5), (102.5, 102.6, 100.5, 101))
        self.assertEqual((got["exit_reason"], got["pnl_r"]), ("trail_stop", 0.5))
        got = steps((100, 101.9, 99.5, 101.8), (101.8, 101.9, 97.9, 98))         # never reached 1R
        self.assertEqual((got["exit_reason"], got["pnl_r"]), ("stop", -1.0))

    def test_the_stop_waits_for_a_close_beyond_the_level(self):
        # 1.5R touched, closed only above the entry: the stop goes to the entry, not to +0.5R
        got = steps((100, 103.1, 99.5, 100.6), (100.6, 100.9, 99.9, 100.2))
        self.assertEqual((got["exit_reason"], got["pnl_r"]), ("breakeven_stop", 0.0))

    def test_target_gap_and_the_same_bar(self):
        self.assertEqual(steps((100, 104.2, 99, 104))["exit_reason"], "target")
        self.assertEqual(steps((100, 104.2, 97.9, 104))["exit_reason"], "stop")          # both touched: stop first
        got = steps((100, 101, 99, 100), (97, 98, 96, 97))
        self.assertEqual((got["exit_reason"], got["pnl_r"]), ("gap_stop", -1.5))

    def test_a_sell_is_the_mirror(self):
        sell = {"direction": "short", "entry": 100.0, "stop": 102.0, "target": 96.0}
        got = so.step_exit(sell, path((100, 100.5, 96.9, 97.5), (97.5, 99.5, 97.4, 99)), FILL, "2025-03-10", 1.0, 0.5)
        self.assertEqual((got["exit_reason"], got["pnl_r"]), ("trail_stop", 0.5))

    def test_without_further_steps_it_is_the_live_breakeven_exit(self):
        from backend.journal.simulate import simulate
        seen = set()
        for seed in range(150):
            rnd, px, bars = random.Random(seed), 100.0, []
            for k in range(35):
                o = px + rnd.gauss(0, 0.2)
                px = o + rnd.gauss(0, 0.9)
                bars.append({"ts": f"2025-03-{3 + k // 7:02d}T{HOURS[k % 7]}:00", "open": o, "high": max(o, px) + .2,
                             "low": min(o, px) - .2, "close": px, "eod": k % 7 == 6})
            live = simulate(**BUY, atr=1.0, bars=bars, fill_until="2025-03-03T11:15:00", time_stop_date="2025-03-07",
                            exit_rule={"mode": "breakeven", "breakeven_at_r": 1.0})
            if not live.get("fill_ts"):
                continue
            got = so.step_exit(BUY, bars, live, "2025-03-07", 1.0, 99.0)
            self.assertEqual({k: got.get(k) for k in ("status", "exit_ts", "exit_reason", "pnl_r")},
                             {k: live.get(k) for k in ("status", "exit_ts", "exit_reason", "pnl_r")})
            seen.add(got.get("exit_reason"))
        self.assertTrue({"stop", "breakeven_stop", "target", "time_stop"} <= seen, seen)


class SameRulesTests(IsolatedStateTestCase, unittest.TestCase):
    def test_todays_rules_give_the_trades_of_the_normal_sweep_backtest(self):
        from backend.backtest import engine
        from backend.backtest.sweep_momentum import _own_book
        from backend.marketdata import ensure_marketdata_tables
        from backend.signals import liquidity_sweep as ls
        ensure_marketdata_tables()
        p = ls.params({**engine._sweep_settings(), "min_stop_pct": 0.5})
        rule = ls.exit_rule("stock_futures", p)
        nifty, _ = prices(date(2024, 12, 2), date(2026, 9, 30), 9)
        x = {**so.settings(), "start": "2025-06-02", "end": "2026-09-15", "event_days": []}
        total = 0
        for seed in range(5):
            daily, hourly = prices(date(2024, 12, 2), date(2026, 9, 30), seed)
            stock = {"symbol": "A", "spot_token": 1}
            with mock.patch.object(engine, "_sweep_settings", return_value=p), \
                    mock.patch.object(engine, "get_candles", side_effect=lambda t, i, **k: daily if i == "day" else
                                      hourly if i == "60minute" else []):
                normal = engine.run_sweep(date(2025, 6, 2), date(2026, 9, 15), [stock], nifty)
            mine = so.stock_trades("A", hourly, daily, p, x, rule, 2, 4.0, ([], []))
            keys = ("signal_ts", "direction", "entry", "stop", "status", "exit_ts", "exit_reason", "rsi_divergence")
            a = [tuple(t[k] for k in keys) + (t["pnl_r"],) for t in _own_book([t for t in normal if t["decision"] == "passed"])]
            b = [tuple(t[k] for k in keys) + (t["pnl_r_gross"],) for t in mine if t["setup"] == "sweep_now"]
            self.assertEqual(a, b)
            total += len(b)
            div = [t for t in mine if t["setup"] == "sweep_no_div"]
            self.assertFalse(any(t["rsi_divergence"] for t in div))
            self.assertTrue(all(t["depth_atr"] < 0.4 for t in mine if t["setup"] == "sweep_shallow"))
            for t in mine:
                if t["pnl_r"] is not None:
                    self.assertAlmostEqual(t["pnl_r"], t["pnl_r_gross"] - 8e-4 * t["entry"] / abs(t["entry"] - t["stop"]), places=2)
        self.assertGreater(total, 15)


def rows(version, results):
    return [{"setup": so.setup_of(version), "status": "closed", "pnl_r": r, "cost_r": 0.05, "exit_ts": f"{d}T12:15:00",
             "signal_ts": f"{d}T09:15:00"} for i, r in enumerate(results)
            for d in [date(2022, 1, 3) + timedelta(days=7 * i)]]


class SummaryTests(unittest.TestCase):
    def test_a_change_must_beat_todays_rules_in_both_halves(self):
        base = [1.0, -0.5] * 90
        better = [1.2, -0.4] * 90
        late = [0.9, -0.5] * 45 + [1.5, -0.4] * 45                # worse in the first half
        got = so.summary(rows("now", base) + rows("no_div", better) + rows("later", late) + rows("steps", better[:40]))
        n = so.names(so.settings())
        self.assertEqual([got["verdicts"][n[v]] for v in ("now", "no_div", "later", "steps", "shallow")],
                         [True, True, False, False, False])
        self.assertEqual(got["groups"][f"{n['now']} · whole period"]["trades"], 180)

    def test_a_larger_drop_fails(self):
        base = [1.0, -0.5] * 90
        lumpy = [1.6, -0.4] * 70 + [-0.9] * 5 + [1.6] * 35
        got = so.summary(rows("now", base) + rows("no_div", lumpy))
        name = so.names(so.settings())["no_div"]
        self.assertEqual([c["check"] for c in got["checks"] if c["check"].startswith(name) and not c["ok"]],
                         [f"{name}: largest drop at most 10% worse than today's rules"])


class Client:
    def __init__(self, series):
        self.series, self.calls = series, []

    def historical_data(self, token, start, stop, interval, continuous=False, oi=False):
        self.calls.append((token, interval))
        return [b for b in self.series.get((token, interval), []) if start <= b["date"] <= stop]


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    SYMBOLS = [{"symbol": "A", "spot_token": 1}, {"symbol": "B", "spot_token": 2}]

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
        for token in (256265, 1, 2):
            daily, hourly = prices(date(2021, 1, 1), date(2025, 12, 31), token)
            for interval, bars in (("day", daily), ("60minute", hourly)):
                self.series[token, interval] = [{**b, "date": datetime.fromisoformat(b["ts"])} for b in bars]
        save_candles(256265, "day", self.series[256265, "day"][-600:])
        save_candles(1, "60minute", self.series[1, "60minute"][-50:])

    def download(self, client):
        from backend.backtest.data import download_older_hourly
        with mock.patch("backend.backtest.data.fno_universe", return_value=self.SYMBOLS):
            return download_older_hourly(client, now=datetime(2026, 12, 31, 12), sleep=lambda s: None)

    def test_download_then_run(self):
        from backend.backtest import engine
        from backend.marketdata.candles import count_stored, get_candles
        start, end, rules = date(2022, 1, 1), date(2025, 11, 30), engine.available_rule_sets()["current"]
        with mock.patch("backend.backtest.engine.fno_universe", return_value=self.SYMBOLS):
            rid = engine.create_run("sweep_older", "current", start, end)
            with self.assertRaisesRegex(RuntimeError, "Download older 1H prices"):
                engine.run_backtest(rid, "sweep_older", rules, start, end)
            client = Client(self.series)
            self.assertEqual((self.download(client)["errors"], count_stored(1, "60minute")), ([], 50))  # live bars untouched
            stored = get_candles(1, so.HOURLY)
            self.assertEqual((stored[0]["ts"][:10], stored[-1]["ts"][:10]), ("2021-09-01", "2025-12-12"))
            self.assertNotIn((256265, "60minute"), client.calls)
            calls = len(client.calls)
            self.assertEqual((self.download(client)["already_there"], len(client.calls)), (3, calls))   # nothing twice
            rid = engine.create_run("sweep_older", "current", start, end)
            s = engine.run_backtest(rid, "sweep_older", rules, start, end, split_date=date(2024, 1, 1))
        got, base = s["sweep_older"], so.names(so.settings())["now"]
        self.assertEqual((len(got["groups"]), len(got["verdicts"])), (15, 5))
        self.assertGreater(got["groups"][f"{base} · whole period"]["trades"], 0)
        self.assertEqual(s["groups"]["shortlisted"]["n"], got["groups"][f"{base} · whole period"]["trades"])

    def test_other_dates_are_refused(self):
        from backend.backtest import engine
        with self.assertRaisesRegex(ValueError, "fixed dates"):
            engine.start_backtest("sweep_older", "current", date(2023, 1, 1), date(2025, 11, 30))


class WiringTests(unittest.TestCase):
    def test_offered_alone_and_read_by_nothing_live(self):
        from backend.backtest import batch, engine
        from backend.routers.rule_backtests import RunRequest
        self.assertIn("sweep_older", engine.SEGMENTS)
        self.assertNotIn("sweep_older", dict(batch.JOBS))
        self.assertEqual(set(RunRequest.model_fields["segment"].annotation.__args__), set(engine.SEGMENTS))

    def test_the_page_uses_the_same_dates(self):
        from pathlib import Path
        page = (Path(__file__).parents[1] / "frontend/src/app/rule-backtests/page.tsx").read_text()
        x = so.settings()
        self.assertIn(f'start: "{x["start"]}", end: "{x["end"]}", split: "{x["split"]}"', page)


if __name__ == "__main__":
    unittest.main()
