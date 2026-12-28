"""28 Dec 2026 research review: the option's own forward, volume across a contract change, contract changes out of
the last three trend tests, and what was retired."""

from __future__ import annotations

import unittest
from datetime import date, datetime
from unittest import mock

from tests._support import IsolatedStateTestCase


class ContractCalendarTests(unittest.TestCase):
    def test_front_contract_dates(self):
        from backend.marketdata.instruments import front_expiry, front_since, monthly_expiry
        self.assertEqual(monthly_expiry(2026, 12), date(2026, 12, 29))
        self.assertEqual(monthly_expiry(2025, 8), date(2025, 8, 28))                      # Thursdays before Sep 2025
        self.assertEqual(front_expiry(date(2026, 12, 22)), date(2026, 12, 29))
        self.assertEqual(front_expiry(date(2026, 12, 23)).month, 1)                       # three trading days left
        for listed in (date(2027, 1, 25), date(2027, 1, 26)):                             # a holiday shifts the listed date
            self.assertEqual(front_since(listed), date(2026, 12, 23))


class OptionForwardTests(IsolatedStateTestCase, unittest.TestCase):
    AT = datetime(2026, 12, 24, 12, 55)

    def test_the_january_premium_is_not_charged_to_a_december_option(self):
        from backend.options.option_buy import entry_delta, option_forward
        fwd = option_forward(25304.1, 25500.0, "2026-12-29", "2027-01-25", self.AT)
        self.assertTrue(25304.1 < fwd < 25345)
        old = entry_delta(96.9, 25500.0, 25300.0, "PE", "2026-12-29", self.AT)[0]
        new = entry_delta(96.9, fwd, 25300.0, "PE", "2026-12-29", self.AT)[0]
        self.assertLess(old, 0.35)
        self.assertGreater(new, 0.42)
        self.assertEqual(option_forward(25304.1, 25320.0, "2026-12-29", "2026-12-29", self.AT), 25320.0)
        self.assertEqual(option_forward(25304.1, None, "2026-12-29", None, self.AT), 25304.1)
        self.assertEqual(option_forward(None, 25320.0, "2026-12-29", None, self.AT), 25320.0)

    def test_closed_trades_are_restated_once(self):
        from backend.signals import nifty_options as no
        rec = {"id": 7, "pnl_r": -1.95, "extra": {"premium_book": True}}
        saved = []
        with mock.patch("backend.journal.store.list_records", return_value=[rec, {"id": 8, "extra": {}}]), \
                mock.patch("backend.journal.store.update_record", side_effect=lambda i, f: saved.append((i, f))), \
                mock.patch.object(no, "track_premium", return_value={"track_status": "closed", "pnl_r": -1.3, "extra": {"premium_book": True}}):
            self.assertEqual(no.restate_forward(), 1)
        self.assertEqual((saved[0][0], saved[0][1]["pnl_r"], saved[0][1]["extra"]["pnl_r_before"]), (7, -1.3, -1.95))
        with mock.patch("backend.journal.store.list_records", return_value=[{**rec, "extra": saved[0][1]["extra"]}]):
            self.assertEqual(no.restate_forward(), 0)

    def test_volume_history_starts_with_the_contract(self):
        from backend.signals import nifty_options as no
        rows = [{"ts": f"2026-12-{d}T10:00:00", "volume": v} for d, v in ((18, 5), (21, 6), (23, 900), (24, 950), (28, 990))]
        with mock.patch("backend.marketdata.instruments.active_future", return_value={"instrument_token": 1, "expiry": "2027-01-25"}), \
                mock.patch("backend.marketdata.candles.get_candles", return_value=rows), \
                mock.patch("backend.options.premium_recorder.futures_day_tokens", return_value={"2026-12-21": 9}), \
                mock.patch("backend.options.premium_recorder.futures_bars", return_value=[{"ts": "2026-12-21T10:00:00", "volume": 880}]):
            _, today, history = no.futures_context("NIFTY", date(2026, 12, 28))
        self.assertEqual(len(today), 1)
        self.assertEqual({d: v["10:00"] for d, v in history.items()},
                         {"2026-12-21": 880, "2026-12-23": 900, "2026-12-24": 950})


class ContractChangeTests(IsolatedStateTestCase, unittest.TestCase):
    """The price jump between contracts comes out of the combined book, the classic rules and the breakout study."""

    def test_the_three_daily_tests_use_it(self):
        from backend.marketdata.store import ensure_marketdata_tables
        ensure_marketdata_tables()
        from backend.research import breakout_study, classic_1h, config as rcfg, trend, trend_portfolio
        from tests.test_trend_portfolio import trend_bars
        bars = trend_bars()
        ps = {**rcfg.strategy("trend_portfolio"), "instruments": ["GOLDM"], "max_lot_risk_pct": 100, "max_open_risk_pct": 1000,
              "max_group_risk_pct": 1000}
        found = {"portfolio": trend.run_trades("trend_portfolio", ps, bars_for=lambda s: bars)[0]}
        with mock.patch.object(classic_1h, "bars_for", return_value=bars):
            p = rcfg.strategy("donchian_1h")
            found["classic"] = classic_1h.run("donchian_1h", p, "day", symbols=["GOLDM"])
            hourly = classic_1h.run("donchian_1h", p, "1h", symbols=["GOLDM"])
        study = {**rcfg.strategy("breakout_study")}
        found["study"] = breakout_study.run_variant("donchian_20_10", study, None, None, ["GOLDM"], bars_for=lambda s, tf: bars)
        for name, rows in found.items():
            self.assertTrue(rows and any(t["extra"].get("contract_change") for t in rows), name)
            self.assertTrue(all(t["extra"].get("contract_change_r", 0) <= 0 for t in rows if t["direction"] == "long"), name)
        self.assertFalse(any(t["extra"].get("contract_change") for t in hourly))          # already adjusted
        self.assertIs(trend_portfolio.Rolls, breakout_study.Rolls)


class RetiredTests(unittest.TestCase):
    def test_what_still_runs(self):
        from backend.autotune import engine
        from backend.decision.config import get_config
        from backend.research import config as rcfg
        s = rcfg.load()["strategies"]
        self.assertFalse(s["tsmom"]["enabled"] or s["ma_cross_1h"]["enabled"])
        self.assertTrue(s["tsmom_metals"]["enabled"] and s["donchian_1h"]["enabled"] and s["donchian_1h"]["long_enabled"])
        self.assertFalse(s["donchian_1h"]["short_enabled"])
        self.assertFalse(get_config().instruments["triangle"].enabled)
        self.assertNotIn("triangles", engine.active_strategies())


if __name__ == "__main__":
    unittest.main()
