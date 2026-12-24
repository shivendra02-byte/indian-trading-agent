"""Ascending / descending triangles (24 Dec 2026): shape, levels, evening scan, Today view, backtest, wiring."""

import random
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.backtest import triangles as bt
from backend.signals import triangles as tr
from tests._support import IsolatedStateTestCase
from tradingagents.utils.market_calendar import is_trading_day

LAST = date(2026, 12, 22)
NOW = datetime(2026, 12, 22, 16, 30)


def sessions(n, last=LAST):
    out, d = [], last
    while len(out) < n:
        if is_trading_day(d):
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out[::-1]


def path(points):
    """Closes on straight lines between (bars from the previous point, price)."""
    out = [points[0][1]]
    for n, p in points[1:]:
        a = out[-1]
        out += [a + (p - a) * (i + 1) / n for i in range(n)]
    return out


# a rise from 80 to 100, then highs near 100 with lows at 87, 93 and 96.5; ends just under the line
SHAPE = [(0, 80), (200, 80), (30, 100), (8, 87), (8, 100), (8, 93), (8, 100), (6, 96.5), (4, 98)]


def bars_of(closes, last=LAST, volume=20_000_000, wick=0.4):
    out, prev = [], closes[0]
    for d, c in zip(sessions(len(closes), last), closes):
        out.append({"ts": f"{d}T00:00:00", "open": prev, "high": max(prev, c) + wick, "low": min(prev, c) - wick,
                    "close": c, "volume": volume})
        prev = c
    return out


def mirror(bars, around=200):
    return [{**b, "open": around - b["open"], "high": around - b["low"], "low": around - b["high"],
             "close": around - b["close"]} for b in bars]


def cfg(**kw):
    return {**tr.settings(), **kw}


class ShapeTests(unittest.TestCase):
    def test_forming(self):
        got = tr.check(bars_of(path(SHAPE)), cfg())
        self.assertEqual([(g["state"], g["pattern"]["kind"]) for g in got], [("forming", tr.ASC)])
        p = got[0]["pattern"]
        self.assertEqual((p["line"], p["touches"], p["lows"]), (100.4, 3, 3))
        self.assertAlmostEqual(got[0]["away_pct"], 100 * 2.4 / 98, places=2)

    def test_breakout_levels(self):
        got = tr.check(bars_of(path(SHAPE) + [101.5]), cfg())[0]
        self.assertEqual(got["state"], "breakout")
        self.assertNotIn("reject", got)
        self.assertEqual(got["entry"], round(101.5 * 1.005, 2))
        self.assertEqual(got["target"], round(100.4 + (100.4 - 86.6), 2))          # the line plus the height
        self.assertLess(got["stop"], 96.1)                                         # under the last higher low
        self.assertGreaterEqual(got["rr"], 1.5)

    def test_the_mirror_image_is_a_descending_triangle(self):
        up, down = (tr.check(x, cfg())[0] for x in (bars_of(path(SHAPE) + [101.5]), mirror(bars_of(path(SHAPE) + [101.5]))))
        self.assertEqual((down["pattern"]["kind"], down["pattern"]["line"]), (tr.DESC, 99.6))
        self.assertAlmostEqual(down["stop"], 200 - up["stop"], places=2)
        self.assertAlmostEqual(down["target"], 200 - up["target"], places=2)
        self.assertLess(down["entry"], 98.5)

    def test_what_is_not_a_triangle(self):
        def none(points, why):
            self.assertEqual([g for g in tr.check(bars_of(path(points)), cfg()) if g["pattern"]["kind"] == tr.ASC], [], why)
        none([*SHAPE[:7], (6, 92), (4, 98)], "a lower low")
        none([*SHAPE[:6], (8, 105), *SHAPE[7:]], "tops not flat")
        none([(0, 98), (200, 98), (30, 100), (8, 92), (8, 100), (8, 95), (8, 100), (6, 97), (4, 98)], "no rise before it")
        none([*SHAPE[:3], (3, 90), (3, 100), (3, 93), (2, 98)], "too short")
        none([*SHAPE[:-1], (4, 98), (1, 90.5)], "fell back under the last low")

    def test_a_late_breakout_far_from_the_line_is_refused(self):
        got = tr.check(bars_of(path(SHAPE) + [108]), cfg())[0]
        self.assertEqual(got["state"], "breakout")
        self.assertIn("reject", got)

    def test_a_close_back_through_the_line_is_not_a_short(self):
        got = tr.check(bars_of(path(SHAPE) + [101.5, 99, 95, 91]), cfg())
        self.assertEqual([g for g in got if g["pattern"]["kind"] == tr.DESC], [])


class BacktestTests(unittest.TestCase):
    def test_both_entries_and_no_later_bar_changes_a_signal(self):
        closes = path(SHAPE) + [101.5, 102.5, 100.9, 103, 106, 110, 115, 116]
        bars = bars_of(closes)
        n = len(path(SHAPE))
        side = tr.sides(bars, cfg())[0]
        sigs = bt.find_signals(side, 130, len(bars) - 1)
        self.assertEqual([(s["setup"], s["t"]) for s in sigs if s["setup"] != bt.PLAIN],
                         [(tr.ASC, n), (f"{tr.ASC}_retest", n + 2)])
        cut = tr.sides(bars[:n + 1], cfg())[0]
        self.assertEqual(bt.find_signals(cut, 130, n)[-1], sigs[[s["t"] for s in sigs].index(n)])
        trade, _ = bt.make_trade("X", side, sigs[0], 12, tr.exit_rule())
        self.assertEqual((trade["status"], trade["exit_reason"], trade["false_breakout"]), ("closed", "target", False))
        self.assertAlmostEqual(trade["pnl_r"], trade["pnl_r_gross"] - trade["cost_r"], places=3)

    def test_the_scan_and_the_backtest_give_the_same_levels(self):
        bars = bars_of(path(SHAPE) + [101.5, 102])
        live = tr.check(bars[:-1], cfg())[0]
        side = tr.sides(bars, cfg())[0]
        sig = [s for s in bt.find_signals(side, 130, len(bars) - 1) if s["setup"] == tr.ASC][0]
        t, _ = bt.make_trade("X", side, sig, 12, tr.exit_rule())
        self.assertEqual([live[k] for k in ("entry", "stop", "target")], [t[k] for k in ("entry", "stop", "target")])

    def test_random_prices_give_about_zero_before_costs(self):
        rng, got = random.Random(5), []
        days = sessions(900)
        for _ in range(60):
            p, bars = 1000.0, []
            for d in days:
                steps = [p]
                for _ in range(20):
                    steps.append(steps[-1] * (1 + rng.gauss(0, 0.0045)))
                p = steps[-1]
                bars.append({"ts": f"{d}T00:00:00", "open": steps[0], "high": max(steps), "low": min(steps), "close": p,
                             "volume": 1000})
            for side in tr.sides(bars, cfg()):
                for s in bt.find_signals(side, 130, len(bars) - 1):
                    t = bt.make_trade("X", side, s, 0.0, tr.exit_rule())[0]
                    if t and t["status"] == "closed":
                        got.append(t["pnl_r"])
        self.assertGreater(len(got), 400)
        self.assertLess(abs(sum(got) / len(got)), 0.12)

    def test_pass_bar_needs_both_periods_and_the_control(self):
        def rows(setup, rs, day):
            return [{"setup": setup, "direction": "long", "status": "closed", "signal_ts": f"{day}T00:00:00", "pnl_r": r,
                     "cost_r": 0.03, "false_breakout": r < 0, "vol_ratio": 2 if r > 0 else 1} for r in rs]
        early, late = "2025-03-03", "2026-03-03"
        good = rows(tr.ASC, [1, -0.5] * 15, early) + rows(tr.ASC, [1, -0.5] * 15, late)
        plain = rows(bt.PLAIN, [0.1], early) + rows(bt.PLAIN, [0.1], late)
        verdict = lambda r: bt.summary(r, "2026-01-01")["ascending"]["verdicts"]["Breakout"]  # noqa: E731
        self.assertTrue(verdict(good + plain))
        self.assertFalse(verdict(good[:40] + plain))                               # under 50 trades
        self.assertFalse(verdict(good + plain + rows(bt.PLAIN, [3] * 5, late)))    # ordinary breakouts do better
        self.assertFalse(verdict(rows(tr.ASC, [-0.1] * 30, early) + good[30:] + plain))
        s = bt.summary(good + plain)["ascending"]
        self.assertIsNone(s["passed"])
        self.assertIn("30 of 60", s["notes"][0])


class ScanTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        shape = path(SHAPE)
        broke = shape + [101.5]
        data = {1: bars_of(broke), 2: bars_of(shape), 3: mirror(bars_of(broke)), 4: mirror(bars_of(broke)),
                5: bars_of(broke, volume=100)}
        for token, bars in data.items():
            save_candles(token, "day", [{**b, "date": b["ts"][:10]} for b in bars])
        save_candles(33, "60minute", [{"date": f"{LAST}T14:15:00", "open": 99, "high": 99, "low": 98.5, "close": 98.8,
                                       "volume": 1}])
        self.universe = [{"symbol": s, "spot_token": t, "fno": f, "surveillance": None}
                         for s, t, f in (("UPCO", 1, True), ("WAIT", 2, False), ("DOWNFO", 3, True), ("DOWNCASH", 4, False),
                                         ("THIN", 5, True))]
        fut = {"instrument_token": 33, "tradingsymbol": "DOWNFO27JANFUT", "expiry": "2027-01-26", "lot_size": 100}
        self.sent = []
        self.live_settings = tr.settings                    # as shipped: shortlist only (24 Dec 2026)
        from backend.decision.config import get_config
        ideas = get_config().global_.ai_panel.shadow_ideas
        for p in (mock.patch.object(tr, "settings", side_effect=lambda: {**self.live_settings(), "trades": True}),
                  mock.patch.object(ideas, "enabled", True),
                  mock.patch.object(tr, "_universe", return_value=self.universe),
                  mock.patch("backend.marketdata.instruments.active_future", return_value=fut),
                  mock.patch("backend.marketdata.instruments.ban_status", return_value={"status": "ok", "symbols": []}),
                  mock.patch.dict("os.environ", {"TRADINGAGENTS_AI_PANEL": "on"}),
                  mock.patch("backend.journal.panel._send", side_effect=lambda text: self.sent.append(text) or "sent")):
            p.start()
            self.addCleanup(p.stop)

    def test_shortlist_trades_alerts_and_today_view(self):
        from backend.journal.panel import was_alerted
        from backend.journal.store import list_records
        got = tr.run_scan(NOW)
        self.assertEqual((got["status"], got["breakouts"], got["dropped"]["turnover"]), ("ok", 3, 1), got)
        self.assertEqual([w["symbol"] for w in got["watch"]], ["WAIT"])
        self.assertEqual([(r["symbol"], r["reason"]) for r in got["refused"]],
                         [("DOWNCASH", "no futures in this stock: a short can't be held overnight")])
        recs = {r["symbol"]: r for r in list_records()}
        self.assertEqual(set(recs), {"UPCO", "DOWNFO"})
        up, down = recs["UPCO"], recs["DOWNFO"]
        self.assertEqual((up["segment"], up["setup"], up["decision"], up["entry_date"]),
                         ("triangle", tr.ASC, "shortlisted", "2026-12-23"))
        self.assertEqual((down["segment"], down["direction"], down["instrument_token"]), ("stock_futures", "short", 33))
        self.assertLess(down["entry"], 98.8)
        self.assertGreater(down["stop"], down["entry"])
        self.assertLess(down["time_stop_date"], "2027-01-26")
        for r in (up, down):
            self.assertEqual(r["extra"]["exit_rule"]["mode"], "fixed")
            self.assertFalse(was_alerted(r))                                       # an idea: outside the live results
        self.assertEqual(len(self.sent), 2)
        self.assertTrue(all("on trial, not proven" in t for t in self.sent))
        view = tr.today_view()
        self.assertEqual({(t["symbol"], t["status"], t["unit"]) for t in view["trades"]},
                         {("UPCO", "pending", "shares"), ("DOWNFO", "pending", "lots")})
        self.assertGreater(min(t["qty"] for t in view["trades"]), 0)
        self.assertEqual(view["watch"][0]["symbol"], "WAIT")
        # the same evening again: nothing new
        self.assertEqual(tr.run_scan(NOW)["shortlisted"], [])
        self.assertEqual((len(list_records()), len(self.sent)), (2, 2))

    def test_the_trade_is_followed_to_its_target(self):
        from backend.journal.store import list_records
        from backend.journal.tracker import track_open_records
        from backend.marketdata.candles import save_candles
        tr.run_scan(NOW)
        rows = [("2026-12-23", 101.8, 104, 101, 103.5), ("2026-12-24", 103.5, 116, 103, 115)]
        save_candles(1, "day", [{"date": d, "open": o, "high": h, "low": lo, "close": c, "volume": 1} for d, o, h, lo, c in rows])
        class Today(date):
            @classmethod
            def today(cls):
                return cls(2026, 12, 24)
        with mock.patch("backend.journal.tracker.date", Today):
            track_open_records()
        up = list_records("symbol = 'UPCO'")[0]
        self.assertEqual((up["track_status"], up["fill_price"], up["exit_reason"]), ("closed", 101.8, "target"))
        self.assertGreater(up["pnl_r"], 1)

    def test_shortlist_only(self):
        from backend.journal.store import list_records
        self.assertFalse(self.live_settings()["trades"])
        with mock.patch.object(tr, "settings", side_effect=self.live_settings):
            got = tr.run_scan(NOW)
            view = tr.today_view()
        self.assertEqual((got["status"], got["breakouts"], got["shortlisted"]), ("ok", 3, []))
        self.assertEqual((list_records(), self.sent, view["trades"], view["trades_on"]), ([], [], [], False))
        self.assertEqual([w["symbol"] for w in view["watch"]], ["WAIT"])
        self.assertEqual({r["symbol"] for r in view["refused"]}, {"UPCO", "DOWNFO", "DOWNCASH"})

    def test_trades_given_before_the_switch_are_still_followed(self):
        tr.run_scan(NOW)
        with mock.patch.object(tr, "settings", side_effect=self.live_settings):
            self.assertEqual(len(tr.today_view()["trades"]), 2)

    def test_a_blocked_scan_keeps_the_last_shortlist(self):
        tr.run_scan(NOW)
        with mock.patch.object(tr, "_universe", return_value=[]):
            self.assertEqual(tr.run_scan(NOW)["status"], "blocked")
        view = tr.today_view()
        self.assertEqual((view["last_run"]["status"], view["signal_date"]), ("blocked", LAST.isoformat()))


class AutoTuneTests(IsolatedStateTestCase, unittest.TestCase):
    """Auto-Tune versions (24 Dec 2026)."""

    def trade(self, **kw):
        bars = bars_of(path(SHAPE) + [101.5])
        return tr.check(bars, cfg(**kw))[0]

    def test_the_settings_it_may_change(self):
        live = self.trade()
        self.assertIn("volume only 1.0x", self.trade(min_volume_ratio=1.5)["reject"])
        near = self.trade(stop_line_atr=1.0)
        self.assertGreater(near["stop"], live["stop"])
        self.assertEqual((near["entry"], near["target"]), (live["entry"], live["target"]))
        fixed = self.trade(target_r=2.0)
        self.assertEqual((fixed["rr"], fixed["stop"]), (2.0, live["stop"]))
        self.assertAlmostEqual(fixed["target"], fixed["entry"] + 2 * (fixed["entry"] - fixed["stop"]), delta=0.03)

    def test_runner_sides_entry_and_holding_time(self):
        import backend.backtest.engine  # noqa: F401  (imported first, so it keeps the real get_candles)
        import backend.journal.tracker  # noqa: F401
        from backend.autotune import runner, spec as S
        up = bars_of(path(SHAPE) + [101.5, 102.5, 100.9, 103, 103, 103, 103, 103, 103, 103, 103, 103, 103, 115, 116])
        candles = {1: up, 2: mirror(up), 9: bars_of(path([(0, 100), (len(up) + 60, 160)]))}
        universe = [{"symbol": "UP", "spot_token": 1, "fno": True}, {"symbol": "DOWN", "spot_token": 2, "fno": True}]
        versions = {v["key"]: v["set"] for v in S.STRATEGIES["triangles"]["variants"]}
        keys = ("long_only", "short_only", "retest", "hold_10", "volume_150")
        with mock.patch("backend.marketdata.candles.get_candles", side_effect=lambda token, *a, **k: candles[token]), \
                mock.patch("backend.marketdata.cash_universe.cash_universe", return_value=universe), \
                mock.patch("backend.marketdata.cash_universe.nifty500_symbols", return_value=["UP", "DOWN"]), \
                mock.patch("backend.marketdata.instruments.spot_instrument", return_value={"instrument_token": 9}):
            got = runner.run("triangles", [{}, *(versions[k] for k in keys)], date(2026, 6, 1), LAST)
        for g in got:
            self.assertNotIsInstance(g, Exception, g)
        live, longs, shorts, retest, hold, volume = got
        self.assertEqual({(r["symbol"], r["setup"], r["exit"]) for r in live},
                         {("UP", tr.ASC, "target"), ("DOWN", tr.DESC, "target")})
        self.assertEqual(([r["symbol"] for r in longs], [r["symbol"] for r in shorts]), (["UP"], ["DOWN"]))
        self.assertGreater(min(r["date"] for r in retest), max(r["date"] for r in live))
        self.assertEqual({r["exit"] for r in hold}, {"time_stop"})
        self.assertEqual(volume, [])

    def test_never_made_live_from_the_page(self):
        from backend.autotune import spec as S
        self.assertIn("on trial", S.step_is_test_only("triangles", {"min_touches": 3}))
        self.assertEqual(S.check_change("triangles", {"min_bars": 30, "entry": "retest"}), {"min_bars": 30, "entry": "retest"})
        self.assertIsInstance(S.check_change("triangles", {"max_hold_trading_days": 10.0})["max_hold_trading_days"], int)


class WiringTests(unittest.TestCase):
    def test_on_trial_and_testable(self):
        from backend.backtest import batch, engine
        from backend.decision.config import get_config
        from backend.journal import panel, postmortem, tracker
        from backend.routers.rule_backtests import RunRequest
        from backend.signals.daily_cash_scan import CASH_BOOKS
        g = get_config().global_
        self.assertTrue(g.is_shadow("triangle", tr.ASC) and g.is_shadow("stock_futures", tr.DESC))
        for mod in (panel, postmortem, tracker):
            self.assertIn("triangle", mod.CASH_SEGMENTS)
        self.assertNotIn("triangle", CASH_BOOKS)                   # never blocks a live cash trade
        self.assertIn("triangles", engine.SEGMENTS)
        self.assertNotIn("triangles", dict(batch.JOBS))
        RunRequest(segment="triangles", rule_set="current", start_date="2024-06-01", end_date="2026-12-22")


if __name__ == "__main__":
    unittest.main()
