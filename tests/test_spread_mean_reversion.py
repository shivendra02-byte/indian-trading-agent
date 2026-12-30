"""Shadow mean-reversion spreads (22 Dec 2026): the 1H stretch-and-return rule, the two books and
their after-costs result. Synthetic data, no network."""

from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timedelta

from unittest import mock

from backend.options import spread_v2 as v2
from backend.options import spreads
from tests._support import IsolatedStateTestCase
from tests.test_spread_v2 import FakeKite, live_rows


def hourly(last_closes, base=25000.0):
    """Quiet 1H history (±10 points, 40-point bars), then the given (open, close) bars on 22 Dec."""
    bars, d = [], date(2026, 12, 1)
    while d < date(2026, 12, 22):
        if d.weekday() < 5:
            for h in range(9, 15):
                c = base + (10 if len(bars) % 2 else -10)
                bars.append({"ts": f"{d.isoformat()}T{h:02d}:15:00", "open": base, "high": c + 20, "low": c - 20, "close": c})
        d += timedelta(days=1)
    for i, (o, c) in enumerate(last_closes):
        bars.append({"ts": f"2026-12-22T{9 + i:02d}:15:00", "open": o, "high": max(o, c) + 20,
                     "low": min(o, c) - 20, "close": c})
    return bars


UP = [(25000, 25200), (25200, 25020)]     # stretched up, then a red bar back inside
DOWN = [(25000, 24800), (24800, 24980)]
NOON = datetime(2026, 12, 22, 11, 20)


class SignalTests(unittest.TestCase):
    CFG = v2.settings()

    def test_bear_call_after_a_rise_and_bull_put_after_a_fall(self):
        for v in v2.MR_VARIANTS:
            sig = v2.mr_evaluate(v, hourly(UP), NOON, self.CFG)["signal"]
            self.assertEqual((sig["direction"], sig["invalid"], sig["signal_ts"]),
                             ("down", 25220, "2026-12-22T10:15:00"))
            sig = v2.mr_evaluate(v, hourly(DOWN), NOON, self.CFG)["signal"]
            self.assertEqual((sig["direction"], sig["invalid"]), ("up", 24780))

    def test_no_signal_without_stretch_or_return(self):
        for bars in (hourly([(25000, 25005), (25005, 25000)]),      # never stretched
                     hourly([(25000, 25200), (25200, 25400)]),      # still outside
                     hourly([(25000, 25200), (25010, 25020)])):     # back inside on a green candle
            self.assertIsNone(v2.mr_evaluate("mr_a", bars, NOON, self.CFG)["signal"])

    def test_pct_b_only_for_mr_b(self):
        cfg = {**self.CFG, "mean_reversion": {**self.CFG["mean_reversion"], "pct_b_high": 5.0}}
        self.assertIsNotNone(v2.mr_evaluate("mr_a", hourly(UP), NOON, cfg)["signal"])
        self.assertIsNone(v2.mr_evaluate("mr_b", hourly(UP), NOON, cfg)["signal"])

    def test_outside_the_entry_window(self):
        self.assertIsNone(v2.mr_evaluate("mr_a", hourly(UP), NOON + timedelta(days=1), self.CFG)["signal"])

    def test_books(self):
        self.assertEqual(self.CFG["variants"], ["2h_daily", "mr_a", "mr_b"])
        self.assertEqual([v2.book_name(v) for v in v2.MR_VARIANTS], ["mr_a", "mr_b"])
        self.assertEqual(v2.variant_cfg("mr_a", self.CFG)["min_credit_ratio_single"], 0.12)


class ResultTests(IsolatedStateTestCase, unittest.TestCase):
    def test_stored_after_costs(self):
        cfg = v2.settings()
        legs = [{"strike": 25300.0, "type": "CE", "side": "short", "price": 40.0},
                {"strike": 25500.0, "type": "CE", "side": "long", "price": 12.0}]
        sp = {"variant": "mr_a", "symbol": "NIFTY", "strategy": "bear_call", "legs": legs, "credit": 28.0,
              "width": 200.0, "lot_size": 65, "lots": 1, "signal_date": "2026-12-22", "extra": {"stretch_atr": 2.0}}
        prices = {(25300.0, "CE"): 20.0, (25500.0, "CE"): 6.0}
        gross = {"pnl_points": 14.0, "pnl_r": 1.0, "pnl_inr": 910.0}
        net, extra = v2._net(sp, 14.0, prices, gross, cfg)
        self.assertLess(net["pnl_points"], 14.0)
        self.assertAlmostEqual(net["pnl_points"], 14.0 - extra["cost_points"], places=2)
        self.assertEqual((extra["gross_points"], extra["stretch_atr"]), (14.0, 2.0))
        other, _ = v2._net({**sp, "variant": "2h_daily"}, 14.0, prices, gross, cfg)     # 23 Dec 2026: every book
        self.assertEqual(other, net)

    def test_open_spread_shows_its_result_at_the_last_check(self):
        sp = {"strategy": "bull_put", "symbol": "NIFTY", "signal_date": "2026-12-28", "expiry": "2027-01-12",
              "credit": 26.06, "width": 200, "lot_size": 65, "lots": 2, "extra": None, "last_value": 29.02,
              "legs": [{"side": "short", "strike": 24850.0, "type": "PE", "price": 67.18},
                       {"side": "long", "strike": 24650.0, "type": "PE", "price": 41.12}]}
        row, unchecked = v2.with_open_result([sp, {**sp, "last_value": None}])
        self.assertLess(row["open_inr"], -2.96 * 130)      # the move plus the costs
        self.assertLess(row["open_r"], 0)
        self.assertNotIn("pnl_r", row)                     # display only: nothing looks closed
        self.assertEqual((unchecked["open_r"], unchecked["open_inr"]), (None, None))

    def test_old_results_are_restated_once(self):
        from backend.db import get_db
        v2.ensure_table()
        legs = [{"strike": s, "type": t, "side": side, "price": pr} for s, t, side, pr in (
            (25800.0, "PE", "short", 60.0), (25600.0, "PE", "long", 32.0), (26600.0, "CE", "short", 55.0), (26800.0, "CE", "long", 27.42))]
        with get_db() as conn:
            conn.execute("INSERT INTO option_spreads_shadow (book, variant, symbol, signal_date, signal_ts, expiry, strategy, legs, "
                         "credit, width, lot_size, lots, status, exit_value, pnl_points, pnl_r, pnl_inr) VALUES "
                         "('v2_2h_daily','2h_daily','NIFTY','2026-12-21','2026-12-21T10:15','2027-01-05','iron_condor',?,"
                         "55.58,200,65,3,'closed',49.35,6.23,0.224,1214.85)", (json.dumps(legs),))
        self.assertEqual(v2.restate_after_costs(), 1)
        row = v2.spreads("closed")[0]
        self.assertEqual(row["extra"]["gross_points"], 6.23)
        self.assertAlmostEqual(row["pnl_points"], 6.23 - row["extra"]["cost_points"], places=2)
        self.assertGreater(row["extra"]["cost_points"], 4.0)      # 8 orders at 0.5 points slippage alone
        self.assertEqual(v2.restate_after_costs(), 0)
        self.assertEqual(v2.spreads("closed")[0]["pnl_points"], row["pnl_points"])

    def test_not_in_the_backtest(self):
        self.assertFalse([v for v in v2.ABLATION if v2.is_mr(v)])


class BookTests(IsolatedStateTestCase, unittest.TestCase):
    """Scan → record → follow, with the live chain and quotes faked."""
    NOW = datetime(2026, 12, 22, 11, 20)

    def test_recorded_rules_only_and_closed_after_costs(self):
        bars = {"h1": hourly(DOWN), "m15": [], "m5": []}
        only_mr = {**v2.settings(), "variants": ["mr_a", "mr_b"], "symbols": ["NIFTY"]}
        with mock.patch.object(v2, "settings", return_value=only_mr), \
             mock.patch.object(v2, "source_bars", return_value=bars), \
             mock.patch.object(v2, "pct_b", return_value=0.0), \
             mock.patch("backend.marketdata.instruments.option_expiries", return_value=["2026-12-29"]), \
             mock.patch("backend.marketdata.instruments.option_contracts", return_value=[{"lot_size": 65}]), \
             mock.patch.object(spreads, "live_chain", side_effect=lambda c, s, e, d, cfg: (live_rows(e), 26000.0, 13.0)), \
             mock.patch.object(spreads, "iv_percentile", return_value=10.0), \
             mock.patch.object(spreads, "_blocked", return_value=None), \
             mock.patch.object(spreads, "_send", side_effect=AssertionError("shadow must never send Telegram")):
            llm = mock.Mock(side_effect=AssertionError("rules only"))
            res = v2.scan(self.NOW, client=object(), llm_call=llm)
            rows = v2.spreads("open")
            self.assertEqual(sorted(r["book"] for r in rows), ["mr_a", "mr_b"], res)
            # low IV would buy a debit spread in the trend books; mean reversion always sells
            self.assertEqual({(r["strategy"], r["panel_decision"]) for r in rows}, {("bull_put", "not_sent")})
            legs = {l["side"]: l["tradingsymbol"] for l in rows[0]["legs"]}
            prices = {f"NFO:{legs['short']}": 12.0, f"NFO:{legs['long']}": 4.0}   # decayed: take profit
            out = v2.follow(self.NOW + timedelta(hours=1), client=FakeKite(prices))
        self.assertEqual([c["reason"] for c in out["closed"]], ["take_profit"] * 2, out)
        row = v2.spreads("closed")[0]
        self.assertAlmostEqual(row["pnl_points"], row["extra"]["gross_points"] - row["extra"]["cost_points"], places=2)
        self.assertGreater(row["extra"]["cost_points"], 0)


if __name__ == "__main__":
    unittest.main()
