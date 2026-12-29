"""The two cash books added on 8 Dec 2026 — dip in a winner (daily, AI-reviewed) and the low-vol
momentum monthly portfolio (rules only) — and the 52-week-high book's retirement.
Synthetic bars, no network."""

from __future__ import annotations

import json
import math
import unittest
from datetime import date, datetime
from unittest import mock

from tests._support import DipOn, LineUpBeforeDec21, CashBooksLive, IsolatedStateTestCase, RetiredDec22On
from tests.test_signals import make_bars, uptrend


def dip_bars(depth=(0.985, 0.97, 0.955, 0.95), step=0.003, trigger=True, vol=1_600_000):
    closes = uptrend(300, step=step)
    p = closes[-1]
    closes += [p * x for x in depth]
    bars = make_bars(closes, wiggle=0.006, end=date(2026, 11, 19))
    if trigger:
        prev = bars[-1]
        bars.append({"ts": "2026-11-20T00:00:00", "open": prev["close"], "high": prev["high"] * 1.012,
                     "low": prev["close"] * 0.998, "close": prev["high"] * 1.01, "volume": vol})
    return bars


class WinnerDipTests(unittest.TestCase):
    def test_signal_levels_and_score(self):
        from backend.signals import winner_dip as w
        cfg = w.settings()
        c = w.candidate(dip_bars(), cfg)
        self.assertTrue(c["valid"], c.get("reject_reason"))
        self.assertLess(c["stop"], c["pattern"]["dip_low"])                 # under the dip low
        self.assertAlmostEqual((c["target"] - c["entry"]) / (c["entry"] - c["stop"]), 2.5, places=1)
        self.assertGreaterEqual(c["pattern"]["momentum_pct"], 20)
        self.assertEqual(sum(c["factors"].values()), c["score"])

    def test_rejections(self):
        from backend.signals import winner_dip as w
        cfg = w.settings()
        flat = w.candidate(dip_bars(step=0.0003), cfg)
        self.assertIn("momentum", flat["reject_reason"])
        no_trigger = dip_bars(trigger=False)
        self.assertIn("previous bar's high", w.candidate(no_trigger, cfg)["reject_reason"])
        shallow = w.candidate(dip_bars(depth=(0.999, 0.998, 0.999, 0.998)), cfg)
        self.assertFalse(shallow["valid"])
        # a second turn after the first one is not a new signal
        bars = dip_bars()
        prev = bars[-1]
        bars.append({"ts": "2026-11-23T00:00:00", "open": prev["close"], "high": prev["high"] * 1.01,
                     "low": prev["close"] * 0.999, "close": prev["high"] * 1.008, "volume": 1_000_000})
        self.assertFalse(w.candidate(bars, cfg)["valid"])

    def test_stop_goes_under_a_lower_low_on_the_signal_day(self):
        from backend.signals import winner_dip as w
        cfg = w.settings()
        before = w.candidate(dip_bars(), cfg)
        bars = dip_bars()
        low = before["pattern"]["dip_low"] * 0.995            # the signal day undercuts the dip, then closes up
        bars[-1] = {**bars[-1], "low": low}
        c = w.candidate(bars, cfg)
        self.assertTrue(c["valid"], c.get("reject_reason"))
        self.assertEqual(c["pattern"]["dip_low"], before["pattern"]["dip_low"])   # the dip itself is unchanged
        self.assertAlmostEqual(c["stop"], low - cfg["stop_buffer_atr"] * c["atr"], places=1)
        self.assertLess(c["stop"], low)
        bars[-1] = {**bars[-1], "low": before["entry"] * 0.90}                    # too wide now: no trade
        self.assertIn("stop", w.candidate(bars, cfg)["reject_reason"])

    def test_find_all_matches_the_live_check(self):
        from backend.signals import winner_dip as w
        cfg = w.settings()
        bars = dip_bars()
        found = w.find_all(bars, cfg)
        self.assertIn(len(bars) - 1, [f["s"] for f in found])
        last = next(f for f in found if f["s"] == len(bars) - 1)
        self.assertEqual(last["entry"], w.candidate(bars, cfg)["entry"])


class LowvolMomTests(RetiredDec22On, IsolatedStateTestCase, unittest.TestCase):
    def test_calendar(self):
        from backend.signals import lowvol_mom as lv
        from tradingagents.utils.market_calendar import is_trading_day
        last_nov = max(d for d in (date(2026, 11, x) for x in range(1, 31)) if is_trading_day(d))
        self.assertTrue(lv.is_rebalance_day(last_nov))
        self.assertFalse(lv.is_rebalance_day(date(2026, 11, 20)))
        dec = lv.next_rebalance(last_nov)
        self.assertEqual(dec.month, 12)
        self.assertTrue(lv.is_rebalance_day(dec))
        self.assertGreater(lv.hold_until(last_nov), dec)                  # the day after the next month-end
        self.assertEqual(lv.hold_until(last_nov), lv.next_trading_day(dec))

    def test_picks_top_momentum_then_lowest_volatility(self):
        from backend.signals import lowvol_mom as lv
        cfg = {**lv.settings(), "size": 2, "top_pct": 40}
        rows = [{"symbol": s, "momentum": m, "vol": v} for s, m, v in
                [("A", 0.9, 0.50), ("B", 0.8, 0.20), ("C", 0.7, 0.30), ("D", 0.6, 0.10), ("E", 0.5, 0.05),
                 ("F", -0.1, 0.01), ("G", 0.2, 0.02), ("H", 0.1, 0.03), ("I", 0.05, 0.04), ("J", 0.0, 0.01)]]
        got = [r["symbol"] for r in lv.picks(rows, cfg)]                  # top 40% = A-D; calmest: D, B
        self.assertEqual(got, ["D", "B"])
        got = [r["symbol"] for r in lv.picks([dict(r) for r in rows], cfg, exclude={"D"})]
        self.assertEqual(got, ["B", "C"])                                 # held in another cash book

    def test_metrics_and_levels(self):
        from backend.signals import lowvol_mom as lv
        cfg = lv.settings()
        bars = make_bars(uptrend(300, step=0.003), wiggle=0.005)
        m = lv.metrics(bars, cfg)
        self.assertGreater(m["momentum"], 0.5)
        self.assertGreater(m["vol"], 0)
        lvl = lv.levels(m, cfg)
        self.assertAlmostEqual(lvl["entry"], m["close"] * 1.01, places=1)
        self.assertLessEqual(lvl["entry"] - lvl["stop"], 0.15 * lvl["entry"] + 0.01)
        self.assertAlmostEqual((lvl["target"] - lvl["entry"]) / (lvl["entry"] - lvl["stop"]), 6.0, places=1)
        self.assertIsNone(lv.metrics(bars[:100], cfg))

    def test_no_trades_outside_month_end(self):
        from backend.signals import lowvol_mom as lv
        out = lv.run_scan(now=datetime(2026, 11, 20, 16, 0))
        self.assertEqual(out["status"], "skipped")
        self.assertIn("not a rebalance day", out["reason"])


class RulesOnlyPanelTests(LineUpBeforeDec21, CashBooksLive, IsolatedStateTestCase, unittest.TestCase):
    NOW = datetime(2026, 11, 30, 16, 0)

    def setUp(self):
        super().setUp()
        self.sent = []
        p = mock.patch("backend.notifications.telegram.send_html_message",
                       side_effect=lambda text, reply_markup=None: self.sent.append(text) or {"ok": True})
        p.start()
        self.addCleanup(p.stop)

    def add(self, segment, symbol, setup, decision="shortlisted", signal_date="2026-11-30"):
        from backend.journal.store import add_records
        add_records([{"segment": segment, "symbol": symbol, "instrument_token": 1, "exchange": "NSE",
                      "signal_date": signal_date, "signal_ts": f"{signal_date}T15:30:00", "setup": setup,
                      "direction": "long", "regime": "STRONG_UP", "score": 90, "decision": decision,
                      "entry": 100.0, "stop": 90.0, "target": 160.0, "rr": 6.0, "entry_date": "2026-12-01",
                      "fill_until": "2026-12-01T15:15:00", "time_stop_date": "2027-01-01",
                      "extra": {"pattern": {"momentum_pct": 55.0, "volatility_pct": 21.0}},
                      "stages": [{"stage": "ai_panel", "decision": "pending"}]}])

    def test_lowvol_picks_are_approved_without_the_ai(self):
        from backend.journal.panel import review_pending
        from backend.journal.store import list_records
        for i in range(7):    # more than the 5-a-day trade limit: they don't count against it
            self.add("lowvol_mom", f"S{i}", "lowvol_mom")
        out = review_pending(self.NOW, llm_call=lambda p: self.fail("AI called for a rules-only book"))
        self.assertEqual(len(out["approved"]), 7)
        recs = list_records("segment = 'lowvol_mom'")
        self.assertTrue(all(r["decision"] == "approved" and r["panel_decision"] == "rules" for r in recs))
        self.assertTrue(all((r["panel"] or {}).get("alert") == "sent" for r in recs))
        self.assertIn("Rules-only trade", self.sent[0])
        self.assertIn("Monthly pick", self.sent[0])

    def test_lowvol_does_not_use_up_the_other_books_limits(self):
        from backend.journal.panel import evaluations_today, limit_block, usage_today
        for i in range(6):
            self.add("lowvol_mom", f"S{i}", "lowvol_mom", decision="approved")
        self.assertIsNone(limit_block(self.NOW.date(), "winner_dip"))
        self.assertEqual(usage_today(self.NOW.date())["approved_today"], 0)
        self.assertEqual(evaluations_today(self.NOW.date()), 0)
        for i in range(5):
            self.add("winner_dip", f"W{i}", "winner_dip", decision="approved")
        self.assertIn("daily trade limit", limit_block(self.NOW.date(), "stock_futures"))
        # its own book limit still applies (10 open)
        for i in range(6, 10):
            self.add("lowvol_mom", f"S{i}", "lowvol_mom", decision="approved")
        self.assertIn("open position limit", limit_block(self.NOW.date(), "lowvol_mom"))

    def test_winner_dip_still_goes_to_the_ai(self):
        from backend.journal.panel import review_book, review_pending
        self.assertEqual(review_book("winner_dip"), "cash")
        self.add("winner_dip", "AAA", "winner_dip")
        calls = []
        reply = json.dumps({"decision": "approve", "confidence": 80, "reasons": ["clean dip"], "risks": []})
        out = review_pending(self.NOW, llm_call=lambda p: calls.append(p) or (reply, "m"))
        self.assertEqual(len(calls), 1)
        self.assertEqual(out["approved"], ["AAA"])


class BookConfigTests(DipOn, LineUpBeforeDec21, CashBooksLive, IsolatedStateTestCase, unittest.TestCase):
    def test_books_are_shadow_since_dec14(self):
        from backend.decision.config import get_config
        from backend.journal.panel import is_rules_only
        g = get_config().global_
        g.shadow_strategies = g.shadow_strategies + ["winner_dip", "lowvol_mom"]   # undone by CashBooksLive
        for seg in ("winner_dip", "lowvol_mom"):
            self.assertTrue(g.is_shadow(seg, seg))
        self.assertFalse(is_rules_only("lowvol_mom"))      # a shadow book is never approved by rules

    def test_books_registered_and_high52_retired(self):
        from backend.backtest import batch, engine
        from backend.decision.config import get_config
        from backend.journal.panel import CASH_SEGMENTS, is_rules_only
        from backend.journal.tracker import CASH_SEGMENTS as TRACKED
        from backend.signals.daily_cash_scan import CASH_BOOKS
        cfg = get_config()
        self.assertFalse(cfg.instrument("high52").enabled)
        self.assertFalse(cfg.instrument("lowvol_mom").enabled)    # retired 22 Dec 2026
        for seg in ("winner_dip", "lowvol_mom"):
            for lst in (CASH_SEGMENTS, TRACKED, CASH_BOOKS, engine.CASH_BACKTESTS):   # old records still tracked
                self.assertIn(seg, lst)
        self.assertFalse(cfg.global_.is_shadow("winner_dip", "winner_dip"))
        self.assertIn("winner_dip", engine.SEGMENTS)
        self.assertIn("winner_dip", dict(batch.JOBS))
        self.assertIn("lowvol_mom", engine.RETIRED_SEGMENTS)
        self.assertTrue(is_rules_only("lowvol_mom"))
        self.assertFalse(is_rules_only("winner_dip"))
        self.assertEqual(engine.SEGMENTS[0], "winner_dip")
        self.assertIn("high52", batch.RETIRED)
        self.assertEqual(cfg.exit_rule("lowvol_mom")["mode"], "fixed")
        self.assertEqual(cfg.exit_rule("winner_dip")["mode"], "breakeven_trail")

    def test_scheduler_skips_the_retired_scan(self):
        from backend.signals import high52
        self.assertFalse(high52.settings()["enabled"])
        self.assertIn("disabled", high52.run_scan(now=datetime(2026, 11, 20, 16, 0))["reason"])


class WinnerDipBacktestTests(IsolatedStateTestCase, unittest.TestCase):
    def test_runner_simulates_the_signal(self):
        from backend.backtest import engine
        bars = dip_bars()
        c = bars[-1]["close"]
        for d in ("2026-11-23", "2026-11-24", "2026-11-25"):
            bars.append({"ts": f"{d}T00:00:00", "open": c, "high": c * 1.03, "low": c * 0.995, "close": c * 1.025,
                         "volume": 1_000_000})
            c *= 1.025
        nifty = make_bars(uptrend(308, step=0.001), end=date(2026, 11, 25), wiggle=0.004)
        with mock.patch.object(engine, "get_candles", side_effect=lambda token, interval, limit=None, since=None:
                               bars if interval == "day" else []), \
                mock.patch.object(engine, "_market_blocked", return_value=False), \
                mock.patch.object(engine, "_floor", return_value=0):
            trades = engine.run_winner_dip(date(2026, 11, 1), date(2026, 11, 25),
                                           [{"symbol": "X", "spot_token": 1, "fno": True}], nifty)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual((t["signal_ts"], t["exit_reason"], t["data"]), ("2026-11-20", "target", "daily_only"))
        self.assertAlmostEqual(t["pnl_r"], 2.5, places=1)
        self.assertTrue(t["shortlisted"])


class LowvolBacktestTests(IsolatedStateTestCase, unittest.TestCase):
    def test_monthly_portfolio_keeps_repicked_holdings(self):
        from backend.backtest import engine
        from backend.signals import lowvol_mom as lv
        closes = {f"S{i}": uptrend(400, start=100 + i, step=0.002 + 0.0005 * i) for i in range(6)}
        stored = {}
        symbols = []
        for i, (sym, cl) in enumerate(closes.items()):
            bars = make_bars([c * (1 + 0.002 * i * math.sin(k)) for k, c in enumerate(cl)], end=date(2026, 11, 30),
                             wiggle=0.004)
            stored[1000 + i] = bars
            symbols.append({"symbol": sym, "spot_token": 1000 + i, "fno": True})
        nifty = make_bars(uptrend(400, step=0.001), end=date(2026, 11, 30), wiggle=0.004)

        def fake_candles(token, interval, limit=None, since=None):
            return stored.get(token, []) if interval == "day" else []
        with mock.patch.object(engine, "get_candles", side_effect=fake_candles), \
                mock.patch.object(lv, "settings", return_value={**lv.settings(), "size": 2, "top_pct": 50,
                                                                "min_turnover": 0}):
            trades = engine.run_lowvol_mom(date(2026, 8, 1), date(2026, 11, 30), symbols, nifty)
        self.assertTrue(trades)
        self.assertTrue(all(t["setup"] == "lowvol_mom" for t in trades))
        months = {t["signal_ts"][:7] for t in trades}
        self.assertLessEqual(len(trades), 2 * len(months))             # kept holdings are not new trades
        # identical trends: the same calm stocks stay picked, so most months add nothing new
        self.assertLess(len(trades), 2 * 4)


if __name__ == "__main__":
    unittest.main()
