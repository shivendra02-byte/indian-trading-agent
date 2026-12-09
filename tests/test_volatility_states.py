"""Volatility states (9 Dec 2026): per bar NORMAL / HIGH / EXTREME with hysteresis, ATR as a % of
price, size multipliers for instrument vs market, the backtest hooks and sized R. Off live."""

import unittest

from tests._support import IsolatedStateTestCase


def bars(amps, start=100.0, drift=0.0):
    out, p = [], start
    for i, a in enumerate(amps):
        o = p
        p = p * (1 + drift) * (1 + a if i % 2 == 0 else 1 - a)
        out.append({"ts": f"2026-{i:05d}", "open": o, "high": max(o, p) * (1 + a / 4),
                    "low": min(o, p) * (1 - a / 4), "close": p, "volume": 1})
    return out


class SeriesTests(unittest.TestCase):
    def states(self, amps, **kw):
        from backend.signals import volatility as v
        return [x["state"] if x else None for x in v.series(bars(amps, **kw))]

    def test_calm_is_normal_even_in_a_long_uptrend(self):
        # a rising price raises the raw ATR; as a % of price it does not, so no EXTREME from the percentile
        s = [x for x in self.states([0.005] * 800, drift=0.002) if x]
        self.assertEqual(set(s), {"NORMAL"})

    def test_a_burst_is_extreme(self):
        s = self.states([0.005] * 400 + [0.02] * 10)
        self.assertEqual(s[-1], "EXTREME")
        self.assertEqual(s[399], "NORMAL")

    def test_high_holds_until_calm_for_three_bars(self):
        from backend.signals import volatility as v
        ser = v.series(bars([0.005] * 400 + [0.0085] * 30 + [0.005] * 60))
        states = [x["state"] if x else None for x in ser]
        self.assertIn("HIGH", states)
        first_high = states.index("HIGH")
        # still HIGH after the ratio has fallen under enter_ratio (1.5) but not yet under exit_ratio (1.2)
        between = [i for i in range(first_high, len(ser)) if ser[i] and 1.2 <= ser[i]["rv_ratio"] < 1.5]
        self.assertTrue(between)
        self.assertTrue(all(states[i] == "HIGH" for i in between))
        self.assertEqual(states[-1], "NORMAL")

    def test_shock_flags(self):
        from backend.signals import volatility as v
        b = bars([0.005] * 300)
        last = b[-1]
        b.append({"ts": "2026-99999", "open": last["close"] * 1.03, "high": last["close"] * 1.06,
                  "low": last["close"] * 1.0, "close": last["close"] * 1.05, "volume": 1})
        shock = v.series(b)[-1]["shock"]
        self.assertTrue(any(s.startswith("gap +3.0%") for s in shock))
        self.assertTrue(any(s.startswith("shock bar") for s in shock))


class SizeTests(unittest.TestCase):
    def test_multipliers_and_block(self):
        from backend.decision.config import VolatilityCfg
        from backend.signals import volatility as v
        cfg = VolatilityCfg()
        H, N, E = {"state": "HIGH"}, {"state": "NORMAL"}, {"state": "EXTREME"}
        self.assertEqual(v.size_mult(N, N, cfg)[0], 1.0)
        self.assertEqual(v.size_mult(H, N, cfg)[0], 0.75)
        self.assertEqual(v.size_mult(N, H, cfg)[0], 0.75)
        self.assertEqual(v.size_mult(H, H, cfg)[0], 0.5)
        self.assertEqual(v.size_mult(E, N, cfg)[0], 0.25)
        block = VolatilityCfg(size={"extreme": 0.0})
        c = {"valid": True, "context_risk_mult": 0.5}
        v.tag(c, E, N, block)
        self.assertFalse(c["valid"])
        self.assertIn("extreme volatility (instrument): no new trade", c["reject_reason"])
        c2 = {"valid": True, "context_risk_mult": 0.5}
        v.tag(c2, H, H, cfg)
        self.assertEqual(v.combined_size_mult(c2), 0.25)          # 0.5 daily context x 0.5 both high
        self.assertIn("risk x 0.5", v.note(c2))

    def test_exit_band_cannot_exceed_entry(self):
        from backend.decision.config import VolatilityCfg
        with self.assertRaises(Exception):
            VolatilityCfg(enter_ratio=1.5, exit_ratio=1.6)


class ConfigTests(IsolatedStateTestCase, unittest.TestCase):
    def test_off_live_on_in_rule_sets(self):
        from backend.decision.config import use_config
        from backend.signals import volatility as v
        self.assertFalse(v.applies("winner_dip"))
        with use_config("config/experiments/vol_states.yaml"):
            self.assertTrue(v.applies("winner_dip") and v.applies("mcx") and v.applies("option_spreads"))
            self.assertEqual(v.settings().size.extreme, 0.25)
        with use_config("config/experiments/vol_states_block.yaml"):
            self.assertEqual(v.settings().size.extreme, 0.0)
        with use_config("config/experiments/vol_states_confirm.yaml"):
            self.assertTrue(v.settings().require_atr_confirm)

    def test_spread_block_off_live(self):
        from backend.options.spreads import extreme_vol_block
        self.assertIsNone(extreme_vol_block("NIFTY", "2026-12-09", {"regime_source": {}}, {}))


class BacktestTests(IsolatedStateTestCase, unittest.TestCase):
    def test_vol_tag_and_sized_stats(self):
        from backend.backtest import engine
        from backend.decision.config import use_config
        own = [{"state": "HIGH", "rv_ratio": 1.6, "atr_pct": 90, "shock": []}]
        mkt = [{"state": "HIGH", "rv_ratio": 1.6, "atr_pct": 90, "shock": []}]
        c = {"valid": True, "setup": "pullback", "direction": "long", "entry": 100, "stop": 98, "target": 104}
        engine._vol_tag(c, None, 0, mkt, 0)                 # off: nothing happens
        self.assertNotIn("size_mult", c)
        with use_config("config/experiments/vol_states.yaml"):
            engine._vol_tag(c, own, 0, mkt, 0)
        self.assertEqual(c["size_mult"], 0.5)
        rec = engine._record(c, "AAA", "2026-12-01", "passed",
                             {"status": "closed", "pnl_r": -1.0, "exit_ts": "2026-12-02"})
        self.assertEqual((rec["size_mult"], rec["vol_own"], rec["vol_market"]), (0.5, "HIGH", "HIGH"))
        rows = [rec, {**rec, "pnl_r": 2.0, "size_mult": 1.0, "exit_ts": "2026-12-03"}]
        st = engine.block(rows)
        self.assertEqual((st["total_r"], st["sized_total_r"]), (1.0, 1.5))
        self.assertEqual(st["sized_max_drawdown_r"], 0.5)

    def test_tracker_sizes_with_the_scan_multiplier(self):
        from backend.journal.tracker import _size
        base = {"segment": "winner_dip", "extra": {}}
        full, _ = _size(base, 1000.0, 100.0)
        half, _ = _size({**base, "extra": {"size_mult": 0.5}}, 1000.0, 100.0)
        self.assertEqual(half, full // 2)


if __name__ == "__main__":
    unittest.main()


class RunnerTests(IsolatedStateTestCase, unittest.TestCase):
    def test_winner_dip_backtest_carries_the_states(self):
        from datetime import date
        from unittest import mock
        from backend.backtest import engine
        from backend.decision.config import use_config
        from tests.test_cash_lowvol_and_dip import dip_bars
        from tests.test_signals import make_bars, uptrend
        bars = dip_bars()
        c = bars[-1]["close"]
        for d, mult in (("2026-11-23", 1.004), ("2026-11-24", 1.01), ("2026-11-25", 1.01)):
            o, c = c, c * mult
            bars.append({"ts": f"{d}T00:00:00", "open": o, "high": max(o, c) * 1.002, "low": min(o, c) * 0.998,
                         "close": c, "volume": 1_000_000})
        nifty = make_bars(uptrend(308, step=0.001), end=date(2026, 11, 25), wiggle=0.004)

        def run():
            with mock.patch.object(engine, "get_candles", side_effect=lambda token, interval, limit=None, since=None:
                                   [dict(b) for b in bars] if interval == "day" else []), \
                    mock.patch.object(engine, "_market_blocked", return_value=False), \
                    mock.patch.object(engine, "_floor", return_value=0):
                return engine.run_winner_dip(date(2026, 11, 1), date(2026, 11, 25),
                                             [{"symbol": "X", "spot_token": 1, "fno": True}], nifty)
        live = run()
        self.assertTrue(live and "size_mult" not in live[0])
        with use_config("config/experiments/vol_states.yaml"):
            exp = run()
            closed = [dict(exp[0], status="closed", pnl_r=1.0, exit_reason="target", exit_ts="2026-11-25")]
            summ = engine.summarize(closed, "winner_dip")
        self.assertIn(exp[0]["vol_own"], ("NORMAL", "HIGH", "EXTREME"))
        self.assertIn("size_mult", exp[0])
        self.assertIn("by_vol_state", summ)
