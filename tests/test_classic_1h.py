"""Classic 5/20-day crossover and Donchian 20/10 breakout on 1H MCX bars (asked 15 Dec 2026)."""

import json
import math
import random
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.research import classic_1h as c1
from backend.research import config as rcfg
from tests._support import IsolatedStateTestCase

CTX = {"kind": "mcx", "pv": 10.0, "contract": "TESTM", "cost_bps": 0.0, "roll_bps": 0.0, "one_r": 10_000.0}


def days(n, start=date(2025, 1, 1)):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def daily(rows):
    return [{"ts": f"{d}T00:00:00", "open": o, "high": h, "low": l, "close": c, "volume": 1}
            for d, (o, h, l, c) in zip(days(len(rows)), rows)]


def hourly(n_days, seed=1):
    rng, px, out = random.Random(seed), 1000.0, []
    for k, d in enumerate(days(n_days)):
        drift = 0.9 * math.sin(k / 9)
        for h in range(9, 24):
            o = px
            px += drift + rng.gauss(0, 2)
            out.append({"ts": datetime(d.year, d.month, d.day, h).isoformat(), "open": o, "close": px,
                        "high": max(o, px) + 1, "low": min(o, px) - 1, "volume": 1})
    return out


def P(key, **over):
    return {**rcfg.strategy(key), "short_enabled": True, **over}


def run(key, bars, tf="day", ctx=None, **over):
    return c1.simulate(key, bars, P(key, **over), "TESTM", dict(ctx or CTX), tf)


FLAT = [(100, 101, 99, 100)] * 25


class DonchianTests(unittest.TestCase):
    def test_entry_next_open_with_fixed_two_n_stop(self):
        t = run("donchian_1h", daily(FLAT + [(100, 103, 100, 102), (102.5, 103, 102, 103)]))[0]
        self.assertEqual((t["direction"], t["entry_price"], t["status"]), ("long", 102.5, "open"))
        self.assertAlmostEqual(t["stop"], 102.5 - 2 * 2.0)        # N = 2 from the sessions before the signal
        self.assertIsNone(t["target"])

    def test_a_high_above_the_channel_without_a_close_is_no_signal(self):
        self.assertEqual(run("donchian_1h", daily(FLAT + [(100, 105, 100, 101), (101, 101, 101, 101)])), [])

    def test_stop_and_gap_through_the_stop(self):
        up = FLAT + [(100, 103, 100, 102), (102.5, 103, 102, 102.5)]
        t = run("donchian_1h", daily(up + [(102, 102, 98, 100)]))[0]
        self.assertEqual((t["exit_reason"], t["exit_price"], t["pnl_r"]), ("stop", 98.5, -1.0))
        t = run("donchian_1h", daily(up + [(97, 98, 96, 100)]))[0]
        self.assertEqual((t["exit_reason"], t["exit_price"]), ("stop", 97))
        self.assertLess(t["pnl_r"], -1)

    def test_ten_day_exit_at_the_next_open(self):
        up = [(102 + 2 * i, 103 + 2 * i, 101 + 2 * i, 102 + 2 * i) for i in range(20)]      # last low 139
        fall = [(138, 138, 124, 125), (118, 119, 117, 118), (116, 117, 115, 116)]
        # 10-session low before the first fall bar = 121, so it stays in; the second closes below it
        t = run("donchian_1h", daily(FLAT + up + fall))[0]
        self.assertEqual((t["exit_reason"], t["exit_price"]), ("channel_exit", 116))

    def test_short_is_the_mirror_and_switch(self):
        rows = daily(FLAT + [(100, 100, 97, 98), (97.5, 98, 97, 97)])
        self.assertEqual(run("donchian_1h", rows)[0]["direction"], "short")
        self.assertEqual(run("donchian_1h", rows, short_enabled=False), [])


class CrossoverTests(unittest.TestCase):
    def test_reverses_at_the_next_open_and_has_no_stop(self):
        up = [(100 + i, 101 + i, 99 + i, 100 + i) for i in range(25)]
        crash = [(60, 61, 40, 50)] * 15
        trades = run("ma_cross_1h", daily(up + crash + [(50, 51, 49, 50)]))
        self.assertEqual([t["direction"] for t in trades], ["long", "short"])
        a, b = trades
        self.assertEqual((a["exit_reason"], a["exit_price"], a["exit_ts"]), ("signal_change", b["entry_price"], b["entry_ts"]))
        self.assertIsNone(a["stop"])
        self.assertLess(a["pnl_r"], -1)                           # no stop: more than 1R can be lost
        self.assertNotIn("stop_now", b["extra"])

    def test_lookback_is_days_not_bars(self):
        bars = hourly(40)
        first = run("ma_cross_1h", bars, "1h")[0]
        self.assertGreaterEqual(first["entry_ts"], bars[20 * 15]["ts"])


class SharedTests(unittest.TestCase):
    def test_no_lookahead(self):
        """Cutting the future off never changes a trade already closed (nor an entry already made)."""
        bars = hourly(120)
        for key in c1.KEYS:
            full = run(key, bars, "1h")
            self.assertGreater(len(full), 3, key)
            for cut in (700, 1100, 1500):
                part, last = run(key, bars[:cut], "1h"), bars[cut - 1]["ts"]
                self.assertEqual([t for t in part if t["status"] == "closed"],
                                 [t for t in full if t["status"] == "closed" and t["exit_ts"] <= last])
                self.assertEqual([t["key"] for t in part], [t["key"] for t in full if t["entry_ts"] <= last])

    def test_channel_uses_whole_previous_sessions_only(self):
        ses, idx = c1.sessions(hourly(30))
        hi, lo = c1.channel(ses, 25, 20)
        self.assertEqual(hi, max(s["high"] for s in ses[5:25]))
        self.assertEqual(idx[25 * 15], 25)
        self.assertIsNone(c1.channel(ses, 19, 20))

    def test_costs_lower_the_result(self):
        bars = hourly(120)
        for key in c1.KEYS:
            free = [t for t in run(key, bars, "1h") if t["status"] == "closed"]
            paid = [t for t in run(key, bars, "1h", {**CTX, "cost_bps": 3.0, "roll_bps": 4.0}) if t["status"] == "closed"]
            self.assertLess(sum(t["pnl_r"] for t in paid), sum(t["pnl_r"] for t in free))

    def test_window_leaves_out_a_position_already_running(self):
        bars = hourly(120)
        every = run("ma_cross_1h", bars, "1h")
        start = (date.fromisoformat(every[1]["entry_date"]) + timedelta(days=1)).isoformat()
        got = c1.simulate("ma_cross_1h", bars, P("ma_cross_1h"), "TESTM", dict(CTX), "1h", start=start)
        self.assertEqual([t["key"] for t in got], [t["key"] for t in every if t["entry_date"] >= start])

    def test_recorded_bars_fill_in_front_of_a_short_stitched_series(self):
        rec = hourly(3)
        with mock.patch("backend.research.intraday.hourly_bars", return_value=rec), \
                mock.patch("backend.marketdata.instruments.active_future", return_value={"expiry": "x"}), \
                mock.patch("backend.marketdata.stitch.stitched_hourly", return_value=rec[20:]):
            self.assertEqual([b["ts"] for b in c1.hourly_series("GOLDM")], [b["ts"] for b in rec])


class DataGapTests(unittest.TestCase):
    """15 Dec 2026: a trade was carried over a hole of years in a contract's history."""

    def test_no_trade_is_carried_over_a_hole(self):
        before = daily(FLAT + [(100, 100, 97, 98), (97.5, 98, 97, 97)])
        after = [{**b, "ts": b["ts"].replace("2025", "2027"), **{k: b[k] + 50 for k in ("open", "high", "low", "close")}}
                 for b in daily(FLAT + [(100, 103, 100, 102), (102.5, 103, 102, 103)])]
        for key in c1.KEYS:
            first = run(key, before + after)[0]
            self.assertEqual((first["exit_reason"], first["exit_price"], first["exit_date"]),
                             ("data_gap", 97, before[-1]["ts"][:10]))
            self.assertGreater(first["pnl_r"], -1)
            later = [t for t in run(key, before + after) if t["entry_date"] >= "2027"]
            self.assertEqual([t["key"] for t in later], [t["key"] for t in run(key, after)])    # fresh warm-up
        self.assertLess(run("donchian_1h", before + after, max_gap_days=0)[0]["pnl_r"], -5)     # the old behaviour

    def test_weekends_and_holidays_are_not_holes(self):
        self.assertEqual(len(c1.segments(daily(FLAT), 10)), 1)
        self.assertEqual(c1.segments([], 10), [])


class BookTests(IsolatedStateTestCase, unittest.TestCase):
    def test_registered_books(self):
        from backend.research.registry import all_entries
        for key in c1.KEYS:
            e, p = all_entries()[key], rcfg.strategy(key)
            self.assertTrue(e["hourly"])
            self.assertEqual((e["enabled"], p["short_enabled"]), (key == "donchian_1h", key != "donchian_1h"))    # 28 Dec 2026
            self.assertEqual(p["instruments"], ["GOLDM", "SILVERM", "CRUDEOILM", "ZINCMINI"])
            self.assertEqual("alerts" in p, key == "donchian_1h")                          # live since 30 Dec 2026

    def test_backtest_compares_costs_and_bar_sizes(self):
        hb = hourly(120)
        ses, _ = c1.sessions(hb)
        src = {"1h": hb, "day": [{**s, "ts": s["ts"] + "T00:00:00"} for s in ses]}
        with mock.patch.object(c1, "bars_for", side_effect=lambda s, tf: src[tf]), \
                mock.patch.object(c1, "_ctx", side_effect=lambda s: {**CTX, "cost_bps": 3.0}):
            for key, grid in (("ma_cross_1h", {"fast_days": [3, 25]}), ("donchian_1h", {"entry_days": [15, 30]})):
                out = c1.backtest(key, {"start_date": "2025-01-01", "end_date": "2026-01-01", "grid": grid})
                self.assertTrue(out["trades"])
                self.assertEqual([r["params"] for r in out["grid"][:4]],
                                 [{"bars": b, "costs": c} for b in ("day", "1h") for c in ("×1", "×2")])
                self.assertEqual(len(out["grid"]), 5 if key == "ma_cross_1h" else 6)    # fast 25 ≥ slow 20 skipped
                self.assertTrue(out["extra"]["sizing"])
                from backend.research.backtests import run_sync
                saved = run_sync(key, {"start_date": "2025-01-01", "end_date": "2026-01-01", "split_date": "2025-04-01"})
                json.dumps(saved)
                self.assertIn("test", saved["summary"]["by_period"])
                self.assertIn("DAILY-bar", saved["summary"]["limitations"][0])

    def test_live_run_journals_only_from_the_book_start(self):
        from backend.research import journal
        bars = hourly(120)
        mid = bars[900]["ts"][:10]
        base = rcfg.load()
        base["strategies"]["donchian_1h"].update(journal_from=mid, instruments=["GOLDM"])
        rcfg.set_override(base)
        try:
            with mock.patch.object(c1, "bars_for", return_value=bars), mock.patch.object(c1, "_ctx", return_value=dict(CTX)), \
                    mock.patch("backend.research.intraday.record_mcx_hourly"):
                self.assertEqual(c1.live("donchian_1h", group="nse")["symbols"], 0)
                out = c1.live("donchian_1h", group="mcx")
                rows = journal.list_trades("donchian_1h")
                self.assertEqual(out["trades"], len(rows))
                self.assertTrue(rows and all(r["entry_date"] >= mid and r["timeframe"] == "1h" for r in rows))
                self.assertEqual(c1.live("donchian_1h", group="mcx")["new"], 0)       # repeat run adds nothing
            with mock.patch.object(c1, "bars_for", return_value=[]), mock.patch("backend.research.intraday.record_mcx_hourly"):
                c1.live("donchian_1h", group="mcx")                                   # no data: rows are kept
                self.assertEqual(len(journal.list_trades("donchian_1h")), len(rows))
        finally:
            rcfg.set_override(None)


if __name__ == "__main__":
    unittest.main()
