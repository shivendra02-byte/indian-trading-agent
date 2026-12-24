"""AI review fixes, 9 Dec 2026: first-half-hour momentum approved by its rules, a neutral prompt that
says what the setup is and how it exits, approvals below the confidence threshold kept apart, and the
dip-in-a-winner "rising 20-day average" experiment."""

import json
import math
import unittest
from datetime import date, datetime
from unittest import mock

from tests._support import IsolatedStateTestCase

NOW = datetime(2026, 12, 9, 15, 6)


def fhm_rules_only_config(tmpdir: str) -> str:
    """The rules-only mechanism as built on 9 Dec 2026 (fhm moved to shadow the same day)."""
    import os
    live = open("config/decision_engine.yaml").read()
    live = live.replace("    rules_only_setups: {sweep_range: 3}", "    rules_only_setups: {fhm: 3}")
    live = live.replace("    - fhm                          #", "    #- fhm                          #")
    live = live.replace("  live_only:                       # 21 Dec 2026 (asked): ONLY these books / setups are live (AI review + Telegram).\n    enabled: true",
                        "  live_only:\n    enabled: false")
    path = os.path.join(tmpdir, "fhm_rules_only.yaml")
    open(path, "w").write(live)
    return path


class FhmShadowTests(IsolatedStateTestCase, unittest.TestCase):
    def test_fhm_is_shadow_live_not_rules_only_and_not_sent_as_an_idea(self):
        from backend.decision.config import get_config
        from backend.journal.panel import is_rules_only
        g = get_config().global_
        self.assertTrue(g.is_shadow("mcx", "fhm"))
        self.assertFalse(is_rules_only("mcx", "fhm"))
        self.assertIn("fhm", g.ai_panel.shadow_ideas.exclude)


class FhmRulesOnlyTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        import tempfile
        from backend.decision.config import use_config
        tmp = tempfile.mkdtemp()
        ctx = use_config(fhm_rules_only_config(tmp))
        ctx.__enter__()
        self.addCleanup(ctx.__exit__, None, None, None)
        self.sent = []
        p = mock.patch("backend.notifications.telegram.send_html_message",
                       side_effect=lambda text, reply_markup=None: self.sent.append(text) or {"ok": True})
        p.start()
        self.addCleanup(p.stop)

    def add(self, symbol, setup="fhm", segment="mcx", score=80):
        from backend.journal.store import add_records, list_records
        add_records([{"segment": segment, "symbol": symbol, "instrument_token": 1, "exchange": "MCX",
                      "signal_date": "2026-12-09", "signal_ts": "2026-12-09T14:55:00", "setup": setup,
                      "direction": "long", "regime": "HIGH_VOL", "score": score, "decision": "shortlisted",
                      "entry": 100.0, "stop": 99.0, "target": 101.5, "rr": 1.5, "entry_date": "2026-12-09",
                      "fill_until": "2026-12-09T15:25:00", "time_stop_date": "2026-12-09",
                      "extra": {"lots": 1, "value_per_point": 10},
                      "stages": [{"stage": "ai_panel", "decision": "pending"},
                                 {"stage": "final_approval", "decision": "pending"}]}])
        return next(r for r in list_records() if r["symbol"] == symbol)

    def test_fhm_is_rules_only(self):
        from backend.journal.panel import is_rules_only
        self.assertTrue(is_rules_only("mcx", "fhm"))
        self.assertTrue(is_rules_only("index_futures", "fhm"))
        self.assertFalse(is_rules_only("mcx", "breakout"))

    def test_approved_without_ai_best_score_first_capped(self):
        from backend.journal.panel import review_pending
        from backend.journal.store import list_records
        for i, sym in enumerate(["GOLDM", "SILVERM", "CRUDEOILM", "NATGASMINI"]):
            self.add(sym, score=90 - i)
        out = review_pending(NOW, llm_call=lambda p: self.fail("AI called for first-half-hour momentum"))
        self.assertEqual(out["approved"], ["GOLDM", "SILVERM", "CRUDEOILM"])   # cap 3 a day
        rows = {r["symbol"]: r for r in list_records()}
        self.assertEqual(rows["GOLDM"]["panel_decision"], "rules")
        self.assertEqual(rows["NATGASMINI"]["panel_decision"], "not_sent")
        self.assertIn("rules-only limit reached (3/3 today)", rows["NATGASMINI"]["panel"]["skipped"])
        self.assertIn("Rules-only trade", self.sent[0])


class PromptTests(IsolatedStateTestCase, unittest.TestCase):
    def test_prompt_is_neutral_and_explains_the_exit(self):
        from backend.journal.panel import build_prompt
        rec = {"segment": "stock_futures", "symbol": "AAA", "instrument_token": 1, "setup": "pullback",
               "direction": "long", "signal_date": "2026-12-09", "time_stop_date": "2026-12-24",
               "entry": 100, "stop": 96, "target": 108, "extra": {}, "stages": []}
        p = build_prompt(rec)
        self.assertNotIn("Be strict", p)
        self.assertIn("HOW IT EXITS:", p)
        self.assertIn("trail 1.5 ATR", p)
        self.assertIn("do not reject a trade only because the target is far", p)
        self.assertIn("confidence = your estimate", p)
        self.assertIn("at 60 or more", p)

    def test_more_bars_in_the_prompt(self):
        from backend.decision.config import get_config
        g = get_config().global_.ai_panel
        self.assertEqual((g.prompt_daily_bars, g.prompt_intraday_bars), (60, 30))


class WinnerDipTrendingTests(unittest.TestCase):
    def range_bars(self):
        from tests.test_signals import make_bars, uptrend
        closes = uptrend(260, step=0.004)
        p = closes[-1]
        closes += [p * (1 + 0.02 * math.sin(i / 3)) for i in range(40)]
        q = closes[-1]
        closes += [q * x for x in (0.985, 0.97, 0.955, 0.95)]
        bars = make_bars(closes, wiggle=0.006, end=date(2026, 11, 19))
        prev = bars[-1]
        bars.append({"ts": "2026-11-20T00:00:00", "open": prev["close"], "high": prev["high"] * 1.012,
                     "low": prev["close"] * 0.998, "close": prev["high"] * 1.01, "volume": 1_600_000})
        return bars

    def test_off_live_on_in_the_rule_set(self):
        from backend.signals import winner_dip as w
        self.assertIsNone(w.settings()["ema_rise_bars"])
        from backend.decision.config import use_config
        with use_config("config/experiments/winner_dip_trending.yaml"):
            cfg = w.settings()
        self.assertEqual((cfg["ema_rise_bars"], cfg["min_ema_rise_atr"]), (10, 0.5))

    def test_trend_passes_range_rejected(self):
        from backend.signals import winner_dip as w
        from tests.test_cash_lowvol_and_dip import dip_bars
        cfg = {**w.settings(), "ema_rise_bars": 10, "min_ema_rise_atr": 0.5}
        self.assertTrue(w.candidate(dip_bars(), cfg)["valid"])
        why = w.candidate(self.range_bars(), cfg)["reject_reason"]
        self.assertIn("20-day average not rising", why)


if __name__ == "__main__":
    unittest.main()
