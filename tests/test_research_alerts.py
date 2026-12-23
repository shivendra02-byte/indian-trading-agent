"""Telegram alerts for the GOLDM + SILVERM time-series momentum book (11 Dec 2026). No network."""

from __future__ import annotations

import math
import unittest
from datetime import date

from backend.research import config as rcfg
from tests._support import IsolatedStateTestCase
from tests.test_research import bars_from


def _p(**over):
    p = dict(rcfg.strategy("tsmom_metals"))
    p["alerts"] = {"enabled": True, "from": "2026-12-01", "stop_move_r": 0.25}
    p.update(over)
    return p


CTX = {"pv": 10.0, "contract": "GOLDM26FEBFUT"}


def trade(**over):
    t = {"symbol": "GOLDM", "direction": "long", "entry_date": "2026-12-07", "entry_price": 1000.0,
         "stop": 900.0, "target": 1300.0, "lots": 0, "status": "open", "pnl_r": 0.1, "pnl_rupees": 100.0,
         "extra": {"signal": 0.6, "signal_date": "2026-12-04", "stop_now": 900.0, "last_close": 1010.0,
                   "contract": "GOLDM26FEBFUT"}}
    t.update(over)
    return t


class ConfigTests(unittest.TestCase):
    def setUp(self):
        rcfg.set_override(None)

    def test_metals_only_and_alerts_on(self):
        p = rcfg.strategy("tsmom_metals")
        self.assertEqual(p["instruments"], ["GOLDM", "SILVERM"])
        self.assertEqual(p["model"], "tsmom")
        self.assertTrue(p["alerts"]["enabled"])
        from backend.research.registry import all_entries
        self.assertTrue(all_entries()["tsmom_metals"]["enabled"])
        from backend.research.trend import model_of
        self.assertEqual(model_of("tsmom_metals", p), "tsmom")
        self.assertEqual(model_of("trend_ewma", {}), "trend_ewma")


class NotifyTests(IsolatedStateTestCase):
    def setUp(self):
        super().setUp()
        rcfg.set_override(None)
        self.sent: list[str] = []

    def send(self, text):
        self.sent.append(text)
        return "sent"

    def run_notify(self, trades, bars_for=lambda s: [], send=None):
        from backend.research import alerts
        return alerts.notify("tsmom_metals", _p(), trades=trades, bars_for=bars_for,
                             ctx_for=lambda s: CTX, send=send or self.send)

    def test_entry_once_with_lot_risk_above_limit(self):
        self.run_notify([trade()])
        self.assertEqual(len(self.sent), 1)
        msg = self.sent[0]
        self.assertIn("GOLDM", msg)
        self.assertIn("LONG", msg)
        self.assertIn("1 lot risks ₹1,000", msg)           # 100 points × ₹10
        self.run_notify([trade()])
        self.assertEqual(len(self.sent), 1)                 # not sent again

    def test_failed_send_is_retried(self):
        out = self.run_notify([trade()], send=lambda t: "not sent: TelegramConfigError")
        self.assertEqual(out["failed"], 1)
        self.run_notify([trade()])
        self.assertEqual(len(self.sent), 1)

    def test_trade_open_before_start_is_sent_once_as_open(self):
        old = trade(entry_date="2026-11-20")
        self.run_notify([old])
        self.assertIn("already open", self.sent[0])
        self.run_notify([old])
        self.assertEqual(len(self.sent), 1)

    def test_closed_before_start_not_sent(self):
        self.run_notify([trade(entry_date="2026-11-01", status="closed", exit_date="2026-11-20",
                               exit_price=950.0, exit_reason="stop", pnl_r=-0.5)])
        self.assertEqual(self.sent, [])

    def test_stop_move_alert_each_quarter_r(self):
        self.run_notify([trade()])                          # entry
        self.run_notify([trade(extra={**trade()["extra"], "stop_now": 920.0})])
        self.assertEqual(len(self.sent), 1)                 # 0.2R: not yet
        self.run_notify([trade(extra={**trade()["extra"], "stop_now": 930.0})])
        self.assertEqual(len(self.sent), 2)
        self.assertIn("move your stop-loss", self.sent[-1])
        self.assertIn("900.00 → 930.00", self.sent[-1])
        self.run_notify([trade(extra={**trade()["extra"], "stop_now": 950.0})])
        self.assertEqual(len(self.sent), 2)                 # 0.2R beyond the last alert
        self.run_notify([trade(extra={**trade()["extra"], "stop_now": 955.0})])
        self.assertEqual(len(self.sent), 3)

    def test_exit_alert(self):
        self.run_notify([trade()])
        closed = trade(status="closed", exit_date="2026-12-10", exit_price=1300.0, exit_reason="target",
                       pnl_r=2.95, pnl_rupees=2950.0)
        self.run_notify([closed])
        self.assertEqual(len(self.sent), 2)
        self.assertIn("closed — target", self.sent[-1])
        self.assertIn("+2.95R", self.sent[-1])
        self.run_notify([closed])
        self.assertEqual(len(self.sent), 2)

    def test_other_instruments_ignored(self):
        self.run_notify([trade(symbol="CRUDEOILM")])
        self.assertEqual(self.sent, [])

    def test_weekly_decision_on_rebalance_day(self):
        from backend.research.alerts import decisions
        closes = [100 * math.exp(0.003 * i) for i in range(400)]
        bars = bars_from(closes, start=date(2025, 6, 2))
        # cut on a Friday so the last bar is a rebalance day
        while date.fromisoformat(bars[-1]["ts"][:10]).weekday() != 4:
            bars.pop()
        friday = bars[-1]["ts"][:10]
        p = _p(instruments=["GOLDM"])
        out = decisions(p, lambda s: bars, {})
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0]["want"], "long")
        self.assertLess(out[0]["stop"], out[0]["close"])
        self.assertEqual(decisions(p, lambda s: bars, {"GOLDM": "long"}), [])     # already held
        self.assertEqual(decisions(p, lambda s: bars[:-1], {}), [])             # Thursday: no decision
        from backend.research import alerts
        p["alerts"]["from"] = "2020-01-01"
        alerts.notify("tsmom_metals", p, trades=[], bars_for=lambda s: bars, ctx_for=lambda s: CTX, send=self.send)
        alerts.notify("tsmom_metals", p, trades=[], bars_for=lambda s: bars, ctx_for=lambda s: CTX, send=self.send)
        self.assertEqual(len(self.sent), 1)
        self.assertIn("next session's open", self.sent[0])
        self.assertIn(friday, self.sent[0])

    def test_live_run_sends_and_never_fails_on_alert_error(self):
        from unittest import mock
        from backend.research import trend
        with mock.patch.object(trend, "run_trades", return_value=([trade()], {})), \
                mock.patch("backend.research.alerts.notify", side_effect=RuntimeError("boom")):
            out = trend.live("tsmom_metals")
        self.assertEqual(out["status"], "ok")
        self.assertEqual(out["alerts"]["status"], "error")


if __name__ == "__main__":
    unittest.main()


class CarriedTradeTests(IsolatedStateTestCase):
    """23 Dec 2026: a trade entered before the journal starts made the market look flat, so
    "enter at the next open" was sent every day and never filled."""

    def bars(self):
        return bars_from([100 * math.exp(0.003 * i) for i in range(400)])

    def test_old_trade_is_found_and_silences_the_entry_alert(self):
        from unittest import mock
        from backend.research import alerts, journal, trend
        bars, sent = self.bars(), []
        p = {**rcfg.strategy("trend_ewma"), "instruments": ["GOLDM"], "target_r": 1000,
             "alerts": {"enabled": True, "from": "2000-01-01", "stop_move_r": 0.25}}
        after_entry = bars[-20]["ts"][:10]             # the rules entered long before the journal starts
        with mock.patch.object(rcfg, "strategy", return_value=p), \
                mock.patch.object(rcfg, "versions", return_value=[(None, p)]), \
                mock.patch.object(rcfg, "live_start", return_value=after_entry), \
                mock.patch.object(trend, "bars_with_today", lambda s: bars), \
                mock.patch.object(trend, "daily_bars", lambda s: bars), \
                mock.patch.object(alerts, "_send", side_effect=lambda t: sent.append(t) or "sent"):
            self.assertEqual(trend.live("trend_ewma", group="mcx")["status"], "ok")
            self.assertEqual(journal.list_trades("trend_ewma"), [])
            self.assertEqual(sent, [])
            note = trend.status("trend_ewma")["states"]["GOLDM"]["old_trade"]
        self.assertIn("long since", note)

    def test_a_flat_market_still_gets_its_alert(self):
        from backend.research import alerts
        p = {**rcfg.strategy("trend_ewma"), "instruments": ["GOLDM"],
             "alerts": {"enabled": True, "from": "2000-01-01"}}
        for carried, n in (({"GOLDM": "long"}, 0), ({}, 1)):
            sent = []
            alerts.notify("trend_ewma", p, trades=[], bars_for=lambda s: self.bars(), ctx_for=lambda s: CTX,
                          send=lambda t: sent.append(t) or "sent", open_elsewhere=[], carried=carried)
            self.assertEqual(len(sent), n)

    def test_the_other_side_is_not_called_the_same_bet(self):
        from backend.research.alerts import also_held
        rows = [{"strategy": "tsmom", "symbol": "BANKNIFTY", "direction": "short", "status": "open"}]
        self.assertIn("Opposite side in", also_held("trend_ewma", "BANKNIFTY", rows, "long"))
        self.assertNotIn("same bet", also_held("trend_ewma", "BANKNIFTY", rows, "long"))
        self.assertIn("same bet", also_held("trend_ewma", "BANKNIFTY", rows, "short"))


class EwmaAlertTests(IsolatedStateTestCase):
    """14 Dec 2026: the EWMA trend book is live with Telegram alerts (entries the evening a signal appears)."""

    def test_config_has_alerts_on(self):
        p = rcfg.strategy("trend_ewma")
        self.assertTrue(p["alerts"]["enabled"])
        self.assertEqual(p["alerts"]["from"], "2026-12-14")

    def test_entry_decision_for_a_flat_instrument_only(self):
        from backend.research.alerts import decision_text, decisions_for, ewma_decisions
        p = {**rcfg.strategy("trend_ewma"), "instruments": ["GOLDM"]}
        self.assertIs(decisions_for("trend_ewma", p), ewma_decisions)
        self.assertIsNone(decisions_for("pairs_metals", {}))
        bars = bars_from([100 * math.exp(0.003 * i) for i in range(400)])
        out = ewma_decisions(p, lambda s: bars, {})
        self.assertEqual([(d["want"], d["have"]) for d in out], [("long", "flat")])
        d = out[0]
        self.assertLess(d["stop"], d["close"])
        self.assertGreater(d["target"], d["close"])
        self.assertIn("EWMA 20 is", decision_text("EWMA", d, 10.0, "GOLDM26FEBFUT", 10000, 1_000_000))
        self.assertEqual(ewma_decisions(p, lambda s: bars, {"GOLDM": "long"}), [])     # already holding
        flat = bars_from([100.0 + (i % 2) * 0.1 for i in range(400)])
        self.assertEqual(ewma_decisions(p, lambda s: flat, {}), [])                    # no trend, no signal
        self.assertEqual(ewma_decisions({**p, "long_enabled": False}, lambda s: bars, {}), [])
