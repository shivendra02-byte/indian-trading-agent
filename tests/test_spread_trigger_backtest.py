"""Intraday spread trigger backtest (asked 27 Nov 2026)."""

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.options import mtf_backtest


def five_min(day="2026-11-24", n=75, start=100.0):
    t0 = datetime.fromisoformat(f"{day}T09:15:00")
    return [{"ts": (t0 + timedelta(minutes=5 * i)).isoformat(timespec="seconds"), "open": start + i,
             "high": start + i + 2, "low": start + i - 1, "close": start + i + 1, "volume": 10} for i in range(n)]


def hourly(days, start=100.0):
    out = []
    for d in days:
        for h in range(7):
            ts = datetime.fromisoformat(f"{d}T09:15:00") + timedelta(hours=h)
            out.append({"ts": ts.isoformat(timespec="seconds"), "open": start, "high": start + 5, "low": start - 5,
                        "close": start, "volume": 0})
    return out


class ResampleTests(unittest.TestCase):
    def test_five_minute_to_fifteen(self):
        m15 = mtf_backtest.resample_15(five_min(n=6))
        self.assertEqual([b["ts"][11:16] for b in m15], ["09:15", "09:30"])
        self.assertEqual((m15[0]["open"], m15[0]["close"], m15[0]["high"], m15[0]["low"]), (100, 103, 104, 99))
        self.assertEqual(m15[0]["volume"], 30)

    def test_view_only_completed_bars(self):
        m15 = mtf_backtest.resample_15(five_min(n=12))
        v = mtf_backtest._View(m15, 15)
        self.assertEqual(len(v.upto(datetime(2026, 11, 24, 9, 44), 100)), 1)      # 09:15 bar ends 09:30
        self.assertEqual(len(v.upto(datetime(2026, 11, 24, 9, 45), 100)), 2)
        self.assertEqual(len(v.upto(datetime(2026, 11, 24, 10, 15), 2)), 2)       # keep = last N


class RunTests(unittest.TestCase):
    """The replay plumbing with the market data and chains stubbed: signal → spread → exit."""

    def setUp(self):
        days = ["2026-11-23", "2026-11-24", "2026-11-25"]
        h1 = hourly(days)
        h1[-3]["close"] = 80.0                                   # 25 Nov: a 1H close below the invalidation
        self.data = {"h1": h1, "h4": [], "m15": mtf_backtest.resample_15(
            five_min("2026-11-23") + five_min("2026-11-24") + five_min("2026-11-25")),
            "daily": [{"ts": "2026-11-20T00:00:00", "close": 1}], "m15_source": "5minute resampled"}
        self.calls = []

    def _evaluate(self, regime, h1, h4, m15, now, cfg):
        self.calls.append(cfg["pullback_touch_atr"])
        fire = now.date() == date(2026, 11, 23) and now.time().hour == 10 and cfg["pullback_touch_atr"] == 0.75
        return {"signal": {"direction": "up", "invalid": 90.0, "signal_ts": m15[-1]["ts"]} if fire else None}

    def test_signal_opens_and_invalidation_closes(self):
        from backend.options import spreads as sp

        book = {"symbol": "NIFTY", "signal_date": "2026-11-23", "expiry": "2026-12-01", "strategy": "bull_put",
                "legs": [], "credit": 30.0, "width": 200, "lot_size": 65, "lots": 1, "regime": "STRONG_UP",
                "vix": 12.0, "exit_by": "2026-11-30", "ok": True}
        with mock.patch.object(mtf_backtest, "_bars", return_value=self.data), \
                mock.patch.object(mtf_backtest, "_regime_before", return_value="STRONG_UP"), \
                mock.patch("backend.options.spread_mtf.evaluate", side_effect=self._evaluate), \
                mock.patch("backend.options.store.expiries", return_value=["2026-12-01"]), \
                mock.patch("backend.options.store.chain", return_value=[]), \
                mock.patch("backend.options.store.vix_on", return_value=12.0), \
                mock.patch.object(sp, "candidate", return_value=book), \
                mock.patch.object(sp, "value", return_value=20.0), \
                mock.patch.object(sp, "exit_check", return_value=None), \
                mock.patch("backend.options.spread_research.cost_points", return_value=1.0):
            res = mtf_backtest.run(date(2026, 11, 23), date(2026, 11, 25), symbols=["NIFTY"],
                                   variants=[{"name": "live", "pullback_touch_atr": 0.25, "pullback_bars": 6},
                                             {"name": "wide", "pullback_touch_atr": 0.75, "pullback_bars": 6}])
        live, wide = res["variants"]
        self.assertEqual((live["signal_days"], live["all"]["trades"]), (0, 0))
        self.assertEqual((wide["signal_days"], wide["all"]["trades"]), (1, 1))
        t = wide["trades"][0]
        self.assertEqual((t["exit_reason"], t["exit_date"]), ("invalidated", "2026-11-25"))
        # credit 30, bought back at 20, 1 point costs; 1R = the loss at the 1.5x stop = 15 points
        self.assertEqual(t["pnl_r"], round((30 - 20 - 1) / 15, 3))
        self.assertIn(0.25, self.calls)
        self.assertIn(0.75, self.calls)


class TradeCountPresetTests(unittest.TestCase):
    """10 Dec 2026: NIFTY / SENSEX held hours to ~6 days — six variants changing one thing at a time."""

    def test_preset_has_six_variants_on_nifty_and_sensex(self):
        vs = mtf_backtest.PRESETS["trade_count"]
        self.assertEqual(len(vs), 6)
        self.assertNotIn("expiry_days", vs[0])                    # variant 1 = live
        self.assertTrue(all(v["expiry_days"] == [2, 6] for v in vs[1:]))
        self.assertEqual(mtf_backtest.PRESET_SYMBOLS["trade_count"], ["NIFTY", "SENSEX"])

    def test_variant_cfg_replaces_the_entry_window(self):
        cfg = {"symbols": {"NIFTY": {"min_days": 7, "max_days": 13, "weekdays": [0, 1, 2, 3, 4]},
                           "BANKNIFTY": {"min_days": 10, "max_days": 20, "weekdays": [0]}}}
        out = mtf_backtest.variant_cfg(cfg, {"expiry_days": [2, 6]}, ["NIFTY"])
        self.assertEqual((out["symbols"]["NIFTY"]["min_days"], out["symbols"]["NIFTY"]["max_days"]), (2, 6))
        self.assertEqual(out["symbols"]["BANKNIFTY"]["min_days"], 10)              # not in the run: unchanged
        self.assertIs(mtf_backtest.variant_cfg(cfg, {}, ["NIFTY"]), cfg)
        from backend.options.spreads import pick_expiry
        rule = out["symbols"]["NIFTY"]
        # Wed 9 Dec 2026 → Tue 15 Dec is 6 days (in); Mon 14 Dec → Tue 15 Dec is 1 day (out)
        self.assertEqual(pick_expiry(date(2026, 12, 9), ["2026-12-15"], rule), "2026-12-15")
        self.assertIsNone(pick_expiry(date(2026, 12, 14), ["2026-12-15"], rule))

    def test_switches_reach_evaluate_and_high_vol_sizes_down(self):
        from backend.options import spreads as sp
        seen = {}

        def evaluate(regime, h1, h4, m15, now, cfg):
            seen.setdefault("regimes", set()).add(regime)
            seen["cfg"] = cfg
            fire = now.date() == date(2026, 11, 23) and now.time().hour == 10
            return {"signal": {"direction": "up", "invalid": 90.0, "signal_ts": m15[-1]["ts"]} if fire else None}

        def candidate(symbol, day, cfg, chain_for, expiries_for, regime, vix):
            seen["cand"] = (cfg["risk_per_trade_pct"], cfg["short_delta"], cfg["symbols"]["NIFTY"]["max_days"], regime)
            return {"symbol": "NIFTY", "signal_date": day.isoformat(), "expiry": "2026-11-27", "strategy": "bull_put",
                    "legs": [], "credit": 30.0, "width": 200, "lot_size": 65, "lots": 1, "regime": regime,
                    "vix": 12.0, "exit_by": "2026-11-26", "ok": True}

        days = ["2026-11-23", "2026-11-24", "2026-11-25"]
        data = {"h1": hourly(days), "h4": [], "m15": mtf_backtest.resample_15(
            five_min("2026-11-23") + five_min("2026-11-24") + five_min("2026-11-25")),
            "daily": [{"ts": "2026-11-20T00:00:00", "close": 1}], "m15_source": "5minute resampled"}
        var = {**mtf_backtest.VARIANTS_TRADE_COUNT[5]}
        with mock.patch.object(mtf_backtest, "_bars", return_value=data), \
                mock.patch.object(mtf_backtest, "_regime_before", return_value="HIGH_VOL"), \
                mock.patch.object(mtf_backtest, "_trend_before", return_value="up"), \
                mock.patch("backend.options.spreads._vix_sessions_before", return_value=13.0), \
                mock.patch("backend.options.spread_mtf.evaluate", side_effect=evaluate), \
                mock.patch("backend.options.store.expiries", return_value=["2026-11-27"]), \
                mock.patch("backend.options.store.chain", return_value=[]), \
                mock.patch("backend.options.store.vix_on", return_value=12.0), \
                mock.patch.object(sp, "candidate", side_effect=candidate), \
                mock.patch.object(sp, "value", return_value=10.0), \
                mock.patch.object(sp, "exit_check", return_value="take_profit"), \
                mock.patch("backend.options.spread_research.cost_points", return_value=1.0):
            res = mtf_backtest.run(date(2026, 11, 23), date(2026, 11, 25), symbols=["NIFTY"], variants=[var])
        cfg = seen["cfg"]
        self.assertEqual((cfg["h4_check"], cfg["h1_trend_check"]), (False, True))
        self.assertEqual(seen["regimes"], {"STRONG_UP"})            # HIGH_VOL with an up trend → bull put
        live_risk = sp.settings()["risk_per_trade_pct"]
        risk, delta, max_days, regime = seen["cand"]
        self.assertAlmostEqual(risk, live_risk * 0.5)               # half size
        self.assertEqual((delta, max_days, regime), ([0.10, 0.15], 6, "STRONG_UP"))
        row = res["variants"][0]
        self.assertEqual(row["all"]["trades"], 1)
        self.assertEqual(list(row["by_regime"]), ["HIGH_VOL trend up"])
        self.assertEqual(list(row["by_days_to_expiry"]), ["4"])
        self.assertEqual(row["all"]["per_week"], round(1 / (3 / 7), 2))
        self.assertEqual(row["options"]["expiry_days"], [2, 6])


class H4CheckPresetTests(unittest.TestCase):
    """16 Dec 2026: only the trend check differs, at two minimum credits, trend spreads only."""

    def test_preset(self):
        vs = mtf_backtest.PRESETS["h4_check"]
        self.assertEqual(len(vs), 8)
        self.assertEqual([v["min_credit"] for v in vs], [0.10] * 4 + [0.15] * 4)
        self.assertTrue(all(v["trend_only"] and "expiry_days" not in v for v in vs))
        self.assertEqual([v.get("confirm_tf") for v in vs[:4]], [None, None, "2h", None])
        cfg = {"symbols": {}, "min_credit_ratio_single": 0.15}
        self.assertEqual(mtf_backtest.variant_cfg(cfg, vs[0], [])["min_credit_ratio_single"], 0.10)
        self.assertEqual(cfg["min_credit_ratio_single"], 0.15)          # live settings untouched

    def _run(self, regime, variants, candidate=None):
        from backend.options import spreads as sp
        seen = []

        def evaluate(reg, h1, h4, m15, now, cfg):
            seen.append((now, h4))
            fire = now.date() == date(2026, 11, 25) and now.time().hour == 14
            return {"signal": {"direction": "up", "invalid": 90.0, "signal_ts": m15[-1]["ts"]} if fire else None}
        days = ["2026-11-23", "2026-11-25"]
        data = {"h1": hourly(days), "h4": [], "m15": mtf_backtest.resample_15(five_min(days[0]) + five_min(days[1])),
                "daily": [{"ts": "2026-11-20T00:00:00", "close": 1}], "m15_source": "5minute resampled"}
        with mock.patch.object(mtf_backtest, "_bars", return_value=data), \
                mock.patch.object(mtf_backtest, "_regime_before", return_value=regime), \
                mock.patch("backend.options.spread_mtf.evaluate", side_effect=evaluate), \
                mock.patch("backend.options.store.expiries", return_value=["2026-12-01"]), \
                mock.patch("backend.options.store.chain", return_value=[]), \
                mock.patch("backend.options.store.vix_on", return_value=12.0), \
                mock.patch.object(sp, "candidate", return_value=candidate or {
                    "ok": False, "strategy": "bull_put", "reason": "credit 22.0 < 0.15 × width 200"}):
            res = mtf_backtest.run(date(2026, 11, 23), date(2026, 11, 25), symbols=["NIFTY"], variants=variants)
        return res, seen

    def test_2h_check_sees_completed_2h_bars_only_and_low_credit_is_counted(self):
        v = mtf_backtest.VARIANTS_H4_CHECK[2]
        res, seen = self._run("STRONG_UP", [v])
        now, bars = seen[-1]                                       # 25 Nov, 14:00–14:02
        self.assertEqual(now.time().hour, 14)
        self.assertEqual(bars[-1]["ts"], "2026-11-25T11:15:00")    # the 13:15 bar is still forming
        self.assertEqual(len(bars), 5)                             # three on 23 Nov, two on 25 Nov
        row = res["variants"][0]
        self.assertEqual((row["signal_days"], row["low_credit"], row["all"]["trades"]), (1, 1, 0))
        self.assertEqual(row["options"]["confirm_tf"], "2h")

    def test_sideways_days_are_left_out(self):
        res, seen = self._run("SIDEWAYS", [mtf_backtest.VARIANTS_H4_CHECK[0]])
        self.assertEqual((seen, res["variants"][0]["signal_days"]), ([], 0))


class SpreadMtfSwitchTests(unittest.TestCase):
    """The new live switches (default off): no 4H check / 1H trend / 1H trigger."""

    def _h1(self, n=80, step=1.0):
        t0 = datetime(2026, 11, 20, 9, 15)
        return [{"ts": (t0 + timedelta(hours=i)).isoformat(timespec="seconds"), "open": 100 + i * step,
                 "high": 101 + i * step, "low": 99 + i * step, "close": 100.5 + i * step, "volume": 0} for i in range(n)]

    def test_h1_trend(self):
        from backend.options.spread_mtf import DEFAULTS, h1_trend
        self.assertTrue(h1_trend(self._h1(), "up", DEFAULTS)[0])
        ok, why = h1_trend(self._h1(step=-1.0), "up", DEFAULTS)
        self.assertFalse(ok)
        self.assertIn("not above", why)

    def test_evaluate_uses_switches(self):
        from backend.options import spread_mtf as m
        h1 = self._h1()
        now = datetime.fromisoformat(h1[-1]["ts"]) + timedelta(hours=1, minutes=2)
        setup = ({"kind": "pullback", "invalid": 90.0}, "1H pullback")
        calls = []

        def trig(bars, d, cfg, label="15m"):
            calls.append((len(bars), label))
            return True, "ok"
        with mock.patch.object(m, "h1_setup", return_value=setup), mock.patch.object(m, "m15_trigger", side_effect=trig), \
                mock.patch.object(m, "h4_confirm", return_value=(False, "4H structure: no higher lows")) as h4, \
                mock.patch.object(m, "bar_end", side_effect=lambda b, minutes: now - timedelta(minutes=2)):
            live = m.evaluate("STRONG_UP", h1, [], [], now, {})
            self.assertIsNone(live["signal"])
            self.assertIn("higher lows", live["reason"])
            out = m.evaluate("STRONG_UP", h1, [], [], now,
                             {"h4_check": False, "h1_trend_check": True, "trigger_tf": "1h",
                              "first_signal": "00:00", "last_signal": "23:59"})
        self.assertEqual(h4.call_count, 1)                           # not called when h4_check is off
        self.assertIsNotNone(out["signal"])
        self.assertEqual(out["signal"]["signal_ts"], h1[-1]["ts"])   # 1H trigger → the 1H bar
        self.assertEqual(calls[-1], (len(h1), "1H"))

    def test_live_yaml_keeps_todays_behaviour(self):
        from backend.options.spreads import settings
        intra = settings()["intraday"]
        self.assertEqual((intra["h4_check"], intra["h1_trend_check"], intra["trigger_tf"], intra["h4_structure"]),
                         (True, False, "15m", True))


if __name__ == "__main__":
    unittest.main()


class SignalTimePricingTests(unittest.TestCase):
    """11 Dec 2026 (audit): the entry is priced at the signal time from the previous session's chain,
    and take profit / stop are checked on 1H marks — on the entry day only after the signal."""

    EXPIRY = "2026-12-01"

    def _prev_chain(self):
        from backend.options import black76
        rows = []
        T = 11 / 365
        for k in (80, 85, 90, 95, 100, 105):
            for kind in ("CE", "PE"):
                p = round(black76.price(100.0, k, T, 0.065, 0.2, kind), 2)
                rows.append({"strike": float(k), "opt_type": kind, "close": p, "settle": p, "volume": 10, "oi": 100,
                             "iv": 0.2, "forward": 100.0, "days_to_expiry": 11, "lot_size": 65,
                             "delta": black76.greeks(100.0, k, T, 0.065, 0.2, kind)["delta"]})
        return rows

    def test_chain_at_reprices_at_the_new_level(self):
        from backend.options.hourly_marks import chain_at
        prev = self._prev_chain() + [{"strike": 110.0, "opt_type": "PE", "close": 10, "iv": None, "forward": 100.0}]
        out = chain_at(prev, 0.95, datetime(2026, 11, 23, 10, 0), self.EXPIRY, 0.065)
        by = {(r["strike"], r["opt_type"]): r for r in out}
        self.assertNotIn((110.0, "PE"), by)                         # no IV → left out
        old = {(r["strike"], r["opt_type"]): r for r in prev}
        self.assertGreater(by[(95.0, "PE")]["close"], old[(95.0, "PE")]["close"])   # index fell: puts dearer
        self.assertLess(by[(95.0, "PE")]["delta"], old[(95.0, "PE")]["delta"])        # more negative
        self.assertEqual(by[(95.0, "PE")]["forward"], 95.0)
        self.assertEqual(by[(95.0, "PE")]["priced_at"], "2026-11-23T10:00")

    def test_entry_uses_previous_chain_and_hourly_stop_after_the_signal(self):
        from backend.options import spreads as sp
        prev = self._prev_chain()
        seen = {}

        def chain(symbol, day, expiry):
            return prev if day == "2026-11-20" else []

        def evaluate(regime, h1, h4, m15, now, cfg):
            fire = now.date() == date(2026, 11, 23) and now.time().hour == 10
            return {"signal": {"direction": "up", "invalid": 50.0, "signal_ts": m15[-1]["ts"]} if fire else None}

        from backend.options.hourly_marks import _years_to_expiry, estimate_value
        legs = [{"strike": 95.0, "type": "PE", "side": "short"}, {"strike": 90.0, "type": "PE", "side": "long"}]
        # credit = the spread's value at the 10:15 mark (index back at 100): neither take profit nor stop there
        credit = round(estimate_value(legs, {(95.0, "PE"): 0.2, (90.0, "PE"): 0.2}, 100.0,
                                      _years_to_expiry(datetime(2026, 11, 23, 10, 15), self.EXPIRY), 0.065, False), 2)

        def candidate(symbol, day, cfg, chain_for, expiries_for, regime, vix):
            seen["expiries"] = expiries_for(day.isoformat())
            seen["chain"] = chain_for(day.isoformat(), self.EXPIRY)
            return {"symbol": "NIFTY", "signal_date": day.isoformat(), "expiry": self.EXPIRY, "strategy": "bull_put",
                    "legs": legs, "credit": credit, "width": 5.0, "lot_size": 65, "lots": 1, "regime": regime, "vix": 12.0,
                    "exit_by": "2026-11-30", "ok": True}

        # entry day 1H bars: the 09:15 bar opens at 80 (before the signal: ignored), the 10:15 bar closes at 85
        bars = [{"ts": "2026-11-23T09:15:00", "open": 80.0, "high": 101, "low": 80, "close": 100.0},
                {"ts": "2026-11-23T10:15:00", "open": 100.0, "high": 100, "low": 85, "close": 85.0}]
        data = {"h1": hourly(["2026-11-23"]), "h4": [], "m15": mtf_backtest.resample_15(five_min("2026-11-23")),
                "daily": [{"ts": "2026-11-20T00:00:00", "close": 100.0}], "m15_source": "5minute resampled"}
        with mock.patch.object(mtf_backtest, "_bars", return_value=data), \
                mock.patch.object(mtf_backtest, "_regime_before", return_value="STRONG_UP"), \
                mock.patch("backend.options.spread_mtf.evaluate", side_effect=evaluate), \
                mock.patch("backend.options.store.expiries", return_value=[self.EXPIRY]), \
                mock.patch("backend.options.store.chain", side_effect=chain), \
                mock.patch("backend.options.store.vix_on", return_value=12.0), \
                mock.patch("backend.options.hourly_marks.HourlyIndex.bars", return_value=(bars, 100.0)), \
                mock.patch.object(sp, "candidate", side_effect=candidate), \
                mock.patch("backend.options.spread_research.cost_points", return_value=0.0):
            res = mtf_backtest.run(date(2026, 11, 23), date(2026, 11, 23), symbols=["NIFTY"],
                                   variants=[{"name": "live", "pullback_touch_atr": 0.25, "pullback_bars": 6}])
        self.assertEqual(seen["expiries"], [self.EXPIRY])
        self.assertTrue(seen["chain"])
        self.assertTrue(all(r["priced_at"] == "2026-11-23T10:00" for r in seen["chain"]))
        row = res["variants"][0]
        self.assertEqual(row["entry_pricing"], {"signal_time": 1})
        t = row["trades"][0]
        self.assertEqual((t["exit_date"], t["exit_reason"], t["stop_check"]), ("2026-11-23", "stop", "1h 11:15"))
        self.assertEqual(t["entry_pricing"], "signal_time")
        self.assertIn("1h", row["by_stop_check"])
