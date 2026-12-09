"""Dip-in-a-winner and regime experiments (9 Dec 2026): NIFTY filters, buy-stop entry, EMA10 exit,
pullback volume dry-up, minimum EMA50 slope and HIGH_VOL-as-trend for NSE. Live rules unchanged."""

from __future__ import annotations

import unittest
from datetime import date
from unittest import mock

from tests._support import IsolatedStateTestCase
from tests.test_cash_lowvol_and_dip import dip_bars
from tests.test_signals import make_bars, uptrend


def rule_set(name):
    from backend.decision.config import use_config
    return use_config(f"config/experiments/{name}.yaml")


def bar(ts, o, h, lo, c, eod=True, **kw):
    return {"ts": ts, "open": o, "high": h, "low": lo, "close": c, "eod": eod, **kw}


class SimulateTests(unittest.TestCase):
    def test_buy_stop_fills_only_on_a_break_and_at_the_open_on_a_gap(self):
        from backend.journal.simulate import simulate
        kw = dict(direction="long", entry=105, stop=100, target=115, atr=2, fill_until="2026-11-25", time_stop_date="2026-12-31")
        # never trades above 105: a limit at 105 would fill (low below it), the stop entry does not
        quiet = [bar("2026-11-24T00:00:00", 104, 104.5, 102, 103), bar("2026-11-25T00:00:00", 103, 104, 102, 103)]
        self.assertNotEqual(simulate(bars=quiet, **kw)["status"], "no_fill")   # the limit fills here
        self.assertEqual(simulate(bars=quiet, entry_type="stop", **kw)["status"], "no_fill")
        self.assertIn("stop entry", simulate(bars=quiet, entry_type="stop", **kw)["reason"])
        gap = [bar("2026-11-24T00:00:00", 106, 108, 105.5, 107), bar("2026-11-25T00:00:00", 107, 116, 106, 115)]
        res = simulate(bars=gap, entry_type="stop", **kw)
        self.assertEqual(res["fill_price"], 106)                      # gapped past the stop entry: filled at the open
        self.assertEqual(res["exit_reason"], "target")
        through = [bar("2026-11-24T00:00:00", 103, 106, 102.5, 105.5)]
        self.assertEqual(simulate(bars=through, entry_type="stop", **kw)["fill_price"], 105)

    def test_close_below_the_exit_reference(self):
        from backend.journal.simulate import simulate
        kw = dict(direction="long", entry=100, stop=95, target=120, atr=2, fill_until="2026-11-25", time_stop_date="2026-12-31")
        bars = [bar("2026-11-24T00:00:00", 101, 101, 99.5, 100.5, exit_ema=99),
                bar("2026-11-25T00:00:00", 100.5, 103, 100, 102, exit_ema=100),
                bar("2026-11-26T00:00:00", 102, 102.5, 100.5, 101, exit_ema=101.5)]
        res = simulate(bars=bars, exit_ref_field="exit_ema", **kw)
        self.assertEqual((res["exit_reason"], res["exit_price"]), ("ema_exit", 101))
        self.assertEqual(simulate(bars=bars, **kw)["status"], "open")        # without the field: still open
        plain = [{k: v for k, v in b.items() if k != "exit_ema"} for b in bars]
        self.assertEqual(simulate(bars=plain, exit_ref_field="exit_ema", **kw)["status"], "open")


class WinnerDipExperimentTests(IsolatedStateTestCase, unittest.TestCase):
    def test_live_rules_unchanged(self):
        from backend.signals import winner_dip as w
        s = w.settings()
        self.assertEqual((s["nifty_filter"], s["entry"], s["exit_ema"], s["max_dip_volume_ratio"]),
                         (None, "limit_close", None, None))

    def test_nifty_200_day_filter(self):
        from backend.signals import winner_dip as w
        bars = dip_bars()
        up = make_bars(uptrend(320, step=0.001), end=date(2026, 11, 20), wiggle=0.004)
        down = make_bars([200 * (1 - 0.001) ** i for i in range(320)], end=date(2026, 11, 20), wiggle=0.004)
        with rule_set("winner_dip_nifty200"):
            cfg = w.settings()
            self.assertTrue(w.candidate(bars, cfg, nifty=up)["valid"])
            self.assertIn("NIFTY below its 200-day average", w.candidate(bars, cfg, nifty=down)["reject_reason"])
            gate = w.nifty_gate(down, cfg["nifty_filter"])
            self.assertTrue(gate[down[-1]["ts"][:10]])

    def test_nifty_regime_filter(self):
        from backend.signals import winner_dip as w
        bars = dip_bars()
        up = make_bars(uptrend(320, step=0.0015), end=date(2026, 11, 20), wiggle=0.004)
        down = make_bars([200 * (1 - 0.0015) ** i * (1 + 0.01 * __import__("math").sin(i / 3)) for i in range(320)],
                         end=date(2026, 11, 20), wiggle=0.004)
        with rule_set("winner_dip_nifty_regime"):
            cfg = w.settings()
            self.assertTrue(w.candidate(bars, cfg, nifty=up)["valid"])
            self.assertIn("NIFTY regime", w.candidate(bars, cfg, nifty=down)["reject_reason"])

    def test_buy_stop_entry_above_the_signal_high(self):
        from backend.signals import winner_dip as w
        bars = dip_bars()
        with rule_set("winner_dip_buy_stop"):
            c = w.candidate(bars, w.settings())
        self.assertTrue(c["valid"], c.get("reject_reason"))
        self.assertEqual(c["entry_type"], "stop")
        self.assertAlmostEqual(c["entry"], round(bars[-1]["high"], 2), places=2)
        self.assertAlmostEqual((c["target"] - c["entry"]) / (c["entry"] - c["stop"]), 2.5, places=1)

    def test_pullback_volume_dryup(self):
        from backend.signals import winner_dip as w
        busy = dip_bars()                                      # flat volume: pullback = 1.0x the average
        quiet = dip_bars()
        for b in quiet[-5:-1]:
            b["volume"] = 500_000
        with rule_set("winner_dip_vol_dryup"):
            cfg = w.settings()
            self.assertIn("pullback volume", w.candidate(busy, cfg)["reject_reason"])
            c = w.candidate(quiet, cfg)
        self.assertTrue(c["valid"], c.get("reject_reason"))
        self.assertLessEqual(c["pattern"]["dip_volume"], 0.8)

    def test_ema_exit_in_the_backtest(self):
        from backend.backtest import engine
        bars = dip_bars()
        c = bars[-1]["close"]
        for d, mult in (("2026-11-23", 1.004), ("2026-11-24", 0.975), ("2026-11-25", 0.97)):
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
        with rule_set("winner_dip_ema10_exit"):
            exp = run()
        self.assertEqual(len(live), 1)
        self.assertNotEqual(live[0]["exit_reason"], "ema_exit")
        self.assertEqual(exp[0]["exit_reason"], "ema_exit")


class RegimeExperimentTests(unittest.TestCase):
    def test_minimum_ema50_slope(self):
        from backend.signals.regime import current_regime, regime_cfg
        bars = make_bars(uptrend(320, step=0.0015), end=date(2026, 11, 20), wiggle=0.004)
        self.assertEqual(current_regime(bars, cfg=regime_cfg({}))["regime"], "STRONG_UP")
        self.assertEqual(current_regime(bars, cfg=regime_cfg({"ema_slope_min_atr": 0.1}))["regime"], "STRONG_UP")
        self.assertNotIn(current_regime(bars, cfg=regime_cfg({"ema_slope_min_atr": 50}))["regime"],
                         ("STRONG_UP", "MODERATE_UP"))

    def test_high_vol_trend_for_every_caller(self):
        from backend.signals.regime import current_regime, regime_cfg
        bars = make_bars(uptrend(320, step=0.0015), end=date(2026, 11, 20), wiggle=0.004)
        self.assertNotIn("trend", current_regime(bars, cfg=regime_cfg({})))
        self.assertIn("trend", current_regime(bars, cfg=regime_cfg({"high_vol_trend_all": True})))

    def test_rule_sets_set_only_their_knob(self):
        from backend.decision.config import get_config
        live = get_config().global_.regime
        self.assertEqual((live.ema_slope_min_atr, live.high_vol_trend_all, live.confirm_days, live.adx_trend_exit),
                         (None, False, 1, None))
        with rule_set("regime_min_slope"):
            self.assertEqual(get_config().global_.regime.ema_slope_min_atr, 0.1)
        with rule_set("regime_hv_trend_nse"):
            self.assertTrue(get_config().global_.regime.high_vol_trend_all)
        with rule_set("regime_hysteresis"):
            r = get_config().global_.regime
            self.assertEqual((r.confirm_days, r.adx_trend_exit), (2, 22))


if __name__ == "__main__":
    unittest.main()
