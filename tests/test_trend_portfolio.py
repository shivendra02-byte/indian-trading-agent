"""Combined trend portfolio (asked 15 Dec 2026): EWMA + momentum votes → one net position per market,
sized to the same rupee risk, with total / group risk caps; R = rupees ÷ 1% of capital."""

import unittest

from tests._support import IsolatedStateTestCase
from datetime import date, timedelta

from backend.research import config as rcfg
from backend.research import trend
from backend.research import trend_portfolio as tp


def _days(n: int, start: date = date(2023, 1, 2)) -> list[str]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def trend_bars(n: int = 420, slope: float = 0.004, start: float = 100.0, wobble: float = 0.006) -> list[dict]:
    """A steady trend (``slope`` per day, up or down) with a small zig-zag so the ATR is not zero."""
    out, px = [], start
    for i, d in enumerate(_days(n)):
        px *= 1 + slope + (wobble if i % 2 else -wobble)
        out.append({"ts": f"{d}T00:00:00", "open": px, "high": px * 1.004, "low": px * 0.996, "close": px,
                    "volume": 1})
    return out


def params(**over) -> dict:
    base = {"model": "trend_portfolio", "instruments": ["AAA", "BBB"], "fast": 20, "slow": 250,
            "entry_buffer_atr": 1.0, "atr_period": 33, "blocks": 10, "block_days": 10, "vol_span": 33,
            "entry_threshold": 0.2, "partial_mult": 0.5, "stop_atr": 4.0, "target_r": None,
            "rebalance_weekday": 4, "max_lot_risk_pct": 2.0, "max_open_risk_pct": 6.0,
            "max_group_risk_pct": 2.5, "groups": {"metals": ["AAA", "BBB"]}, "capital": 1_000_000,
            "risk_pct": 1.0, "warmup_bars": 300}
    base.update(over)
    return base


def ctx(pv: float = 10.0):
    return lambda sym: {"kind": "mcx", "pv": pv, "contract": f"{sym}FUT", "cost_bps": 0.0, "roll_bps": 0.0,
                        "one_r": 10_000.0}


class VoteTests(unittest.TestCase):
    def test_disagreeing_votes_are_flat_never_both_ways(self):
        self.assertEqual(tp.score_of((1, -1)), 0)
        self.assertEqual(tp.score_of((1, 1)), 2)
        self.assertEqual(tp.score_of((0, -1)), -1)
        self.assertEqual(tp.score_of(None), 0)

    def test_steady_uptrend_votes_long_on_both(self):
        s = tp._prepare(trend_bars(), params())
        v = tp.votes(s, len(s["dates"]) - 1, params())
        self.assertEqual(v, (1, 1))


class SizingTests(unittest.TestCase):
    def test_lots_from_the_rupee_budget(self):
        # 1R = ₹10,000; one lot risks 4 ATR × pv = 40 × 10 = ₹400 → 25 lots at full size, 12 at half
        self.assertEqual(tp.size(params(), "AAA", 1.0, 40.0, 10.0), (25, None))
        self.assertEqual(tp.size(params(), "AAA", 0.5, 40.0, 10.0), (12, None))

    def test_one_lot_above_budget_up_to_the_limit_else_skipped(self):
        self.assertEqual(tp.size(params(), "AAA", 1.0, 1_500.0, 10.0), (1, None))     # ₹15,000 = 1.5%
        lots, why = tp.size(params(), "AAA", 1.0, 13_000.0, 10.0)                     # ₹1.3 lakh = 13%
        self.assertEqual(lots, 0)
        self.assertIn("13.0% of capital", why)


class SimulateTests(unittest.TestCase):
    def test_uptrend_gives_one_sized_long_with_book_r(self):
        trades, report = tp.simulate({"AAA": trend_bars()}, params(instruments=["AAA"]), ctx_for=ctx())
        self.assertTrue(trades)
        t = trades[0]
        self.assertEqual(t["direction"], "long")
        self.assertGreater(t["lots"], 1)
        self.assertEqual(t["extra"]["score"], 2)
        self.assertLessEqual(t["extra"]["risk_pct_of_capital"], 1.0 + 1e-6)
        # book R = rupees ÷ ₹10,000
        self.assertAlmostEqual(t["pnl_r"], t["pnl_rupees"] / 10_000, places=2)
        self.assertEqual(report["funnel"]["opened"], len(trades))

    def test_no_position_when_the_votes_disagree(self):
        from unittest import mock
        with mock.patch.object(tp, "votes", return_value=(1, -1)):
            trades, report = tp.simulate({"AAA": trend_bars()}, params(instruments=["AAA"]), ctx_for=ctx())
        self.assertEqual(trades, [])
        self.assertEqual(report["funnel"].get("opened", 0), 0)

    def test_market_too_big_for_the_capital_is_skipped_and_counted(self):
        trades, report = tp.simulate({"AAA": trend_bars()}, params(instruments=["AAA"]), ctx_for=ctx(pv=50_000))
        self.assertEqual(trades, [])
        self.assertTrue(any("of capital" in k for k in report["skips"]))
        self.assertFalse(report["lot_risk"]["AAA"]["tradable"])

    def test_group_cap_stops_a_second_bet_on_the_same_group(self):
        # two identical uptrends in one group, each sized to ~1%: the group cap of 1.5% lets only one in
        trades, report = tp.simulate({"AAA": trend_bars(), "BBB": trend_bars()},
                                     params(max_group_risk_pct=1.5), ctx_for=ctx())
        first_entries = {t["symbol"] for t in trades if t["entry_date"] == min(x["entry_date"] for x in trades)}
        self.assertEqual(len(first_entries), 1)
        self.assertTrue(any("metals risk" in k for k in report["skips"]))

    def test_total_cap(self):
        trades, report = tp.simulate({"AAA": trend_bars(), "BBB": trend_bars()},
                                     params(groups={}, max_open_risk_pct=1.2), ctx_for=ctx())
        self.assertTrue(any("total open risk" in k for k in report["skips"]))

    def test_downtrend_short_and_stop_never_loosens(self):
        bars = trend_bars(slope=-0.004)
        trades, _ = tp.simulate({"AAA": bars}, params(instruments=["AAA"]), ctx_for=ctx())
        self.assertEqual(trades[0]["direction"], "short")
        t = trades[-1]
        if t["status"] == "open":
            self.assertLessEqual(t["extra"]["stop_now"], t["stop"])      # a short's stop only moves down

    def test_window_limits_entries(self):
        bars = trend_bars()
        cut = bars[380]["ts"][:10]
        trades, _ = tp.simulate({"AAA": bars}, params(instruments=["AAA"]), start=cut, ctx_for=ctx())
        self.assertTrue(all(t["entry_date"] >= cut for t in trades))


class WiringTests(IsolatedStateTestCase, unittest.TestCase):
    def test_live_config_and_runner(self):
        p = rcfg.strategy("trend_portfolio")
        self.assertEqual(trend.model_of("trend_portfolio", p), "trend_portfolio")
        self.assertIn("COPPER", p["instruments"])
        self.assertFalse(p["alerts"]["enabled"])
        self.assertIn("trend_portfolio", trend.GRID_KEYS)
        from backend.research import registry
        self.assertIn("trend_portfolio", registry.all_entries())

    def test_run_trades_simulates_all_markets_and_filters_returned_trades(self):
        p = params()
        bars = {"AAA": trend_bars(), "BBB": trend_bars(slope=-0.004)}
        import backend.research.trend_portfolio as mod
        orig = mod._ctx
        mod._ctx = ctx()
        try:
            trades, states = trend.run_trades("trend_portfolio", p, bars_for=lambda s: bars[s], symbols=["AAA"])
        finally:
            mod._ctx = orig
        self.assertTrue(trades)
        self.assertTrue(all(t["symbol"] == "AAA" for t in trades))
        self.assertIn("_portfolio", states)
        self.assertIn("BBB", states)

    def test_copper_is_a_research_mcx_market(self):
        from backend.research.data import group_of, kind_of, research_symbols
        self.assertEqual(kind_of("COPPER"), "mcx")
        self.assertEqual(group_of("COPPER"), "mcx")
        self.assertIn("COPPER", research_symbols())


if __name__ == "__main__":
    unittest.main()
