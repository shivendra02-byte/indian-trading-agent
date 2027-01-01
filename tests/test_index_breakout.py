"""The 1H index breakout with a closer stop, 2016-2025 (1 Jan 2027, backtest only)."""

import random
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from backend.backtest import index_breakout as ib
from tests._support import IsolatedStateTestCase
from tests.test_sweep_older import HOURS, Client


def prices(first, last, seed, px=10000.0):
    """(daily, hourly) of an index with trends, so that breakouts happen."""
    rnd, d, daily, hourly, drift = random.Random(seed), first, [], [], 0.0
    while d <= last:
        if d.weekday() < 5:
            drift = rnd.gauss(0, .0012) if rnd.random() < .05 else drift
            today = []
            for h in HOURS:
                o, px = px, px * (1 + drift + rnd.gauss(0, .0035))
                today.append({"ts": f"{d}T{h}:00", "open": o, "high": max(o, px) * (1 + abs(rnd.gauss(0, .001))),
                              "low": min(o, px) * (1 - abs(rnd.gauss(0, .001))), "close": px, "volume": 0})
            hourly += today
            daily.append({"ts": f"{d}T00:00:00", "open": today[0]["open"], "high": max(b["high"] for b in today),
                          "low": min(b["low"] for b in today), "close": px, "volume": 0})
        d += timedelta(days=1)
    return daily, hourly


def rows(version, results, control=False, **kw):
    setup = ib.control_of(version) if control else ib.setup_of(version)
    return [{"setup": setup, "status": "closed", "pnl_r": r, "cost_r": .1, "lot_fits": i % 2 == 0,
             "signal_ts": f"{date(2016, 1, 4) + timedelta(days=29 * i)}T11:15:00", **kw} for i, r in enumerate(results)]


class SummaryTests(unittest.TestCase):
    NAME = ib.VERSIONS["candle_fixed"]

    def verdict(self, mine, now=(.1, -.1) * 60, other=(0.1, -.1) * 60):
        got = ib.summary(rows("candle_fixed", mine) + rows(ib.MAIN, now) + rows("candle_fixed", other, control=True))
        return got["verdicts"][self.NAME], [c["ok"] for c in got["checks"] if c["check"].startswith(self.NAME)], got

    def test_the_pass_mark(self):
        good = [1.0, 1.0, -.5, -.5] * 30
        self.assertEqual(self.verdict(good)[:2], (True, [True] * 6))
        self.assertEqual(self.verdict(good[:99])[1][0], False)
        self.assertEqual(self.verdict([1.0, -.5] * 32 + [-.1] * 56)[1][1], False)           # one bad half
        self.assertEqual(self.verdict(([-.1] * 23 + [8.0]) * 5)[1][2], False)               # five lucky trades
        self.assertEqual(self.verdict(good, other=(2.0,) * 120)[1][3], False)               # the market did it
        self.assertEqual(self.verdict([-.5, 1.0] * 60)[1][4], False)                        # what one lot fits loses
        self.assertEqual(self.verdict(good, now=(2.0,) * 120)[1][5], False)
        self.assertFalse(any(ib.summary([])["verdicts"].values()))


class MarketTests(IsolatedStateTestCase, unittest.TestCase):
    X = {"start": "2023-01-02", "end": "2024-12-31", "control_bar": "11:15", "cost_bps": 3.5}

    def market(self, seed=3, cut=None):
        daily, hourly = prices(date(2021, 6, 1), date(2025, 2, 28), seed)
        hourly = hourly[:cut] if cut else hourly
        return ib.Market(hourly, daily, daily, self.X)

    def test_closer_stops_give_more_trades(self):
        from backend.autotune.runner import rules
        from backend.decision.config import get_config
        m, live = self.market(), get_config().rule_version
        got, width = {}, {}
        for key, (_, changes) in ib.STOPS.items():
            with rules(changes):
                found = ib.breakouts(m)
                got[key] = [(m.bars[j]["ts"], c["direction"]) for j, c in found]
                width[key] = max((c["stop_atr"] for _, c in found), default=0)
                for j, c in found:
                    self.assertLessEqual(c["stop_atr"], 3.01)
                    self.assertNotEqual((c["regime"], c["direction"]), ("SIDEWAYS", "long"))
                    if key != "now":
                        self.assertEqual(c["rr"], 2.0)
        self.assertEqual(get_config().rule_version, live)                                   # the live rules are untouched
        self.assertGreater(len(got["candle"]), 2 * len(got["now"]))
        self.assertGreater(len(got["cap"]), len(got["now"]))
        self.assertLessEqual(set(got["now"]), set(got["cap"]))

    def test_nothing_after_the_signal_changes_it(self):
        from backend.autotune.runner import rules
        m = self.market()
        with rules(ib.STOPS["candle"][1]):
            full = ib.breakouts(m)
            for j, c in full[10:40:10]:
                again = ib.breakouts(self.market(cut=j + 1))[-1]
                self.assertEqual((again[0], again[1]["entry"], again[1]["stop"], again[1]["score"]), (j, c["entry"], c["stop"], c["score"]))

    def test_following_a_trade(self):
        from backend.autotune.runner import rules
        m, lot = self.market(), {"size": 65, "price": 10000.0}
        with rules(ib.STOPS["candle"][1]):
            found = ib.breakouts(m)
            for version in ("candle_trail", "candle_fixed"):
                got = ib.follow(m, "NIFTY", found, version, lot, self.X)
                closed = [t for t in got if t["status"] == "closed"]
                self.assertGreater(len(closed), 20)
                for a, b in zip(closed, closed[1:]):
                    self.assertLessEqual(a["exit_ts"], b["signal_ts"])
                for t in closed:
                    self.assertAlmostEqual(t["cost_r"], .0007 * t["entry"] / abs(t["entry"] - t["stop"]), places=2)
                    self.assertAlmostEqual(t["pnl_r"], t["pnl_r_gross"] - t["cost_r"], places=2)
                    self.assertEqual(t["lot_fits"], t["lot_risk_today"] <= 10_000)
                    self.assertFalse(t["shortlisted"])
                reasons = {t["exit_reason"] for t in closed}
                self.assertEqual(bool(reasons & {"trail_stop", "breakeven_stop"}), version == "candle_trail")
            other = ib.follow(m, "NIFTY", ib.ordinary(m, 1.5, 2.0), "candle_fixed", lot, self.X, control=True)
        self.assertEqual({t["signal_ts"][11:16] for t in other}, {"11:15"})
        self.assertFalse(any(t["regime"] in ("UNSTABLE", "HIGH_VOL") or (t["regime"], t["direction"]) == ("SIDEWAYS", "long") for t in other))


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    def test_download_then_run(self):
        from backend.backtest import data, engine
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import count_stored, save_candles
        before = dict(data.PROGRESS)
        self.addCleanup(lambda: (data.PROGRESS.clear(), data.PROGRESS.update(before)))
        ensure_marketdata_tables()
        series = {}
        with self.db.get_db() as conn:
            for token, name in ((256265, "NIFTY 50"), (260105, "NIFTY BANK")):
                conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                             (token, "NSE", "INDICES", name, name, "EQ", None, 0, 0, 0, "2026-12-22"))
        for token in (256265, 260105):
            daily, hourly = prices(date(2015, 1, 1), date(2026, 1, 30), token)
            for interval, b in (("day", daily), ("60minute", hourly)):
                series[token, interval] = [{**r, "date": datetime.fromisoformat(r["ts"])} for r in b]
        save_candles(256265, "day", series[256265, "day"][-400:])
        x = ib.settings()
        start, end, rules = date(2016, 1, 1), date(2025, 11, 30), engine.available_rule_sets()["current"]
        rid = engine.create_run("index_breakout", "current", start, end)
        with self.assertRaisesRegex(RuntimeError, "Download index 1H"):
            engine.run_backtest(rid, "index_breakout", rules, start, end)
        client, now = Client(series), datetime(2027, 1, 1, 12)
        with mock.patch("tradingagents.utils.market_calendar.is_trading_day", side_effect=lambda d: d.weekday() < 5):
            self.assertGreater(data.download_index_hourly(client, now=now, sleep=lambda s: None)["candles_saved"], 0)
        calls = len(client.calls)
        self.assertEqual(data.download_index_hourly(client, now=now, sleep=lambda s: None)["already_there"], 2)
        self.assertEqual((len(client.calls), count_stored(256265, "60minute")), (calls, 0))    # once, and the live prices untouched
        rid = engine.create_run("index_breakout", "current", start, end)
        s = engine.run_backtest(rid, "index_breakout", rules, start, end, split_date=date.fromisoformat(x["split"]))
        got = s["index_breakout"]
        self.assertEqual((len(got["verdicts"]), len(got["groups"]), len(got["checks"])), (6, 30, 35))
        name = ib.VERSIONS[ib.MAIN]
        self.assertEqual(s["groups"]["shortlisted"]["n"], got["groups"][f"{name} · whole period"]["trades"])
        for v in ib.VERSIONS.values():
            self.assertGreater(got["groups"][f"{v} · ordinary entries"]["trades"], 100)

    def test_fixed_dates_and_current_rules_only(self):
        from backend.backtest import engine
        with self.assertRaisesRegex(ValueError, "fixed dates"):
            engine.start_backtest("index_breakout", "current", date(2020, 1, 1), date(2025, 11, 30))
        other = next(k for k in engine.available_rule_sets() if k != "current")
        with self.assertRaisesRegex(ValueError, "current rules"):
            engine.start_backtest("index_breakout", other, date(2016, 1, 1), date(2025, 11, 30))


class WiringTests(unittest.TestCase):
    def test_offered_alone_and_off_live(self):
        from backend.backtest import batch, engine
        from backend.decision.config import get_config
        self.assertIn("index_breakout", engine.SEGMENTS)
        self.assertNotIn("index_breakout", dict(batch.JOBS))
        for s in get_config().strategies.values():
            self.assertIsNone((s.model_extra or {}).get("cap_stop_atr"))
        x = ib.settings()
        page = (Path(__file__).parents[1] / "frontend/src/app/rule-backtests/page.tsx").read_text()
        self.assertIn(f'segment: "index_breakout", start: "{x["start"]}", end: "{x["end"]}", split: "{x["split"]}"', page)


if __name__ == "__main__":
    unittest.main()
