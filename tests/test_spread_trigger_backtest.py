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


class CondorEntryTests(unittest.TestCase):
    """16 Dec 2026: the live condor entry next to the end-of-day backtest's, priced on synthetic chains."""

    EXPIRY = "2026-12-01"
    DAYS = ["2026-11-16", "2026-11-17", "2026-11-18", "2026-11-19", "2026-11-20", "2026-11-23", "2026-11-25", "2026-11-26"]

    def bars(self, reject=None, move=None):
        """Flat at 24000 in a 23900-24100 range; ``reject`` = (day, hour index) touches the top and closes back;
        ``move`` = {day: level} for the whole day."""
        out = []
        for d in self.DAYS:
            level = float((move or {}).get(d, 24000))
            for h in range(7):
                ts = (datetime.fromisoformat(f"{d}T09:15:00") + timedelta(hours=h)).isoformat(timespec="seconds")
                wide = 100 if d < "2026-11-20" else 10
                b = {"ts": ts, "open": level, "high": level + wide, "low": level - wide, "close": level, "volume": 0}
                if reject == (d, h):
                    b.update(open=level + 50, high=level + 95, close=level + 20)
                out.append(b)
        return out

    def run_it(self, bars, variants=None, regimes=None, end=date(2026, 11, 26)):
        from backend.options import black76, spreads as sp
        from backend.options.hourly_marks import HourlyIndex
        closes = {b["ts"][:10]: b["close"] for b in bars}

        def chain(symbol, day, expiry):
            t = (date.fromisoformat(expiry) - date.fromisoformat(day)).days / 365
            f = closes[day]
            rows = []
            for k in range(22000, 26001, 50):
                for kind in ("CE", "PE"):
                    px = round(black76.price(f, k, t, 0.065, 0.14, kind), 2)
                    rows.append({"symbol": symbol, "strike": float(k), "opt_type": kind, "close": px, "settle": px, "iv": 0.14,
                                 "delta": black76.greeks(f, k, t, 0.065, 0.14, kind)["delta"], "forward": f, "underlying": f,
                                 "oi": 1000, "volume": 1000, "contracts": 1000, "lot_size": 65})
            return rows
        by_day = {}
        for b in bars:
            by_day.setdefault(b["ts"][:10], []).append(b)
        daily = [{"ts": f"{d}T00:00:00", "close": c} for d, c in closes.items()]
        data = {"h1": bars, "h4": [], "m15": [], "daily": daily, "m15_source": None}
        regimes = regimes or {}
        with mock.patch.object(mtf_backtest, "_bars", return_value=data), \
                mock.patch.object(mtf_backtest, "_regime_before", side_effect=lambda dl, day, v=None: regimes.get(day, "SIDEWAYS")), \
                mock.patch.object(HourlyIndex, "_load", return_value=by_day), \
                mock.patch("backend.options.store.expiries", return_value=[self.EXPIRY]), \
                mock.patch("backend.options.store.chain", side_effect=chain), \
                mock.patch("backend.options.store.vix_on", return_value=14.0), \
                mock.patch.object(sp, "_blocked", return_value=None):
            return mtf_backtest.run(date(2026, 11, 20), end, symbols=["NIFTY"], variants=variants or mtf_backtest.VARIANTS_CONDOR)

    def test_preset_changes_one_thing_at_a_time(self):
        from backend.routers.options import TriggerBacktestRequest
        vs = mtf_backtest.PRESETS["condor_entry"]
        self.assertEqual([(v["condor_entry"], v.get("use_invalidation", True)) for v in vs],
                         [("rejection", True), ("rejection", False), ("1515", False), ("close", False)])
        TriggerBacktestRequest(start_date="2025-01-01", end_date="2026-12-15", preset="condor_entry")

    def test_entry_times(self):
        res = self.run_it(self.bars(reject=("2026-11-20", 2)))
        rows = res["variants"]
        first = [r["trades"][0] if r["trades"] else None for r in rows]
        self.assertTrue(all(t["strategy"] == "iron_condor" for t in first if t), first)
        # flat market: every variant opened once on 20 Nov and takes profit on decay or runs on
        self.assertEqual([r["signal_days"] >= 1 for r in rows], [True] * 4)
        self.assertEqual([sorted(r["entry_pricing"]) for r in rows],
                         [["signal_time"], ["signal_time"], ["signal_time"], ["day_close"]])

    def test_no_rejection_means_no_live_condor(self):
        rows = self.run_it(self.bars())["variants"]
        self.assertEqual([r["signal_days"] for r in rows[:2]], [0, 0])
        self.assertGreater(rows[2]["signal_days"], 0)

    def test_range_exit_is_the_only_difference_between_1_and_2(self):
        # 23 Nov opens just above the range top: past the range, but not enough for the stop
        bars = self.bars(reject=("2026-11-20", 2), move={"2026-11-23": 24110, "2026-11-25": 24110, "2026-11-26": 24110})
        rows = self.run_it(bars)["variants"]
        self.assertEqual([(t["exit_reason"], t["exit_date"]) for t in rows[0]["trades"][:1]], [("invalidated", "2026-11-23")])
        self.assertNotIn("invalidated", rows[1]["by_exit"])

    def test_the_regime_decides_the_day(self):
        # sideways known before 20 Nov; the regime including 20 Nov (asked as "before 21 Nov") is a trend
        one = {"2026-11-20": "SIDEWAYS"}
        regimes = {d: one.get(d, "STRONG_UP") for d in self.DAYS + ["2026-11-21", "2026-11-24", "2026-11-27"]}
        rows = self.run_it(self.bars(), regimes=regimes)["variants"]
        self.assertEqual((rows[2]["signal_days"], rows[3]["signal_days"]), (1, 0))

    def test_a_signal_cannot_come_before_the_last_condor_was_closed(self):
        # a crash on 23 Nov stops the condor at the open; the 15:15 entry later that day is allowed,
        # while one stopped only on the closing price is not
        bars = self.bars(move={"2026-11-23": 23300, "2026-11-25": 23300, "2026-11-26": 23300})
        res = self.run_it(bars, variants=[mtf_backtest.VARIANTS_CONDOR[2]], end=date(2026, 11, 23))
        row = res["variants"][0]
        self.assertEqual(row["trades"][0]["exit_reason"], "stop")
        self.assertEqual(row["trades"][0]["stop_check"], "1h 09:15")
        self.assertEqual(row["signal_days"], 2)

    def test_ten_minute_bars_fill_days_without_1h_bars(self):
        from backend.options.hourly_marks import HourlyIndex
        ten = [{"ts": f"2026-11-{d}T{(555 + 10 * i) // 60:02d}:{(555 + 10 * i) % 60:02d}:00", "open": i, "high": i + 1,
                "low": i - 1, "close": i, "volume": 1} for d in (19, 20) for i in range(38)]
        h1 = hourly(["2026-11-20"])

        def get(token, interval, **kw):
            return {"60minute": h1, "10minute": ten}.get(interval, [])
        with mock.patch("backend.marketdata.candles.get_candles", side_effect=get), \
                mock.patch("backend.marketdata.instruments.spot_instrument", return_value={"instrument_token": 1}):
            self.assertEqual(HourlyIndex().coverage("NIFTY")["days"], 1)              # other backtests: unchanged
            idx = HourlyIndex(use_10min=True)
            rows = idx.all_bars("NIFTY")
        self.assertEqual([b["ts"] for b in rows[:2]], ["2026-11-19T09:15:00", "2026-11-19T10:15:00"])
        self.assertEqual((rows[0]["close"], len(rows)), (5, 14))
        self.assertEqual(rows[7]["close"], 100.0)                                     # 20 Nov keeps its 1H bars


class LongerHistoryTests(unittest.TestCase):
    """16 Dec 2026: 1H / 4H signal bars before the stored 1H history, and separate signals."""

    def test_signal_bars_reach_back_on_five_minute_history(self):
        stored = hourly(["2026-11-20"])
        fives = five_min("2026-11-19") + five_min("2026-11-20", start=900.0)

        def get(token, interval, **kw):
            return {"60minute": stored, "5minute": fives}.get(interval, [])
        with mock.patch("backend.marketdata.candles.get_candles", side_effect=get), \
                mock.patch("backend.marketdata.instruments.spot_instrument", return_value={"instrument_token": 1}):
            d = mtf_backtest._bars("NIFTY")
        self.assertEqual([b["ts"][:10] for b in d["h1"]], ["2026-11-19"] * 7 + ["2026-11-20"] * 7)
        # 09:15-10:15 = twelve 5-minute bars: opens 100, last close 112, high 113, low 99
        self.assertEqual([d["h1"][0][k] for k in ("open", "high", "low", "close")], [100, 113, 99, 112])
        self.assertEqual(d["h1"][6]["ts"], "2026-11-19T15:15:00")
        self.assertEqual(d["h1"][7]["close"], 100.0)                 # a stored 1H day is never replaced
        self.assertEqual([b["ts"][8:16] for b in d["h4"]], ["19T09:15", "19T13:15", "20T09:15", "20T13:15"])

    def test_nifty_and_sensex_on_one_signal_are_one_bet(self):
        from backend.options import spreads as sp
        days = ["2026-11-23", "2026-11-25"]
        data = {"h1": hourly(days), "h4": [], "m15": mtf_backtest.resample_15(five_min(days[0]) + five_min(days[1])),
                "daily": [{"ts": "2026-11-20T00:00:00", "close": 1}], "m15_source": "5minute resampled"}

        def evaluate(reg, h1, h4, m15, now, cfg):
            fire = now.date() == date(2026, 11, 23) and now.time().hour == 10
            return {"signal": {"direction": "up", "invalid": 90.0, "signal_ts": m15[-1]["ts"]} if fire else None}

        def candidate(symbol, *a, **k):
            return {"symbol": symbol, "signal_date": "2026-11-23", "expiry": "2026-12-01", "strategy": "bull_put",
                    "legs": [], "credit": 30.0, "width": 200, "lot_size": 65, "lots": 1, "regime": "STRONG_UP",
                    "vix": 12.0, "exit_by": "2026-11-30", "ok": True}
        with mock.patch.object(mtf_backtest, "_bars", return_value=data), \
                mock.patch.object(mtf_backtest, "_regime_before", return_value="STRONG_UP"), \
                mock.patch("backend.options.spread_mtf.evaluate", side_effect=evaluate), \
                mock.patch("backend.options.store.expiries", return_value=["2026-12-01"]), \
                mock.patch("backend.options.store.chain", return_value=[]), \
                mock.patch("backend.options.store.vix_on", return_value=12.0), \
                mock.patch.object(sp, "candidate", side_effect=candidate), \
                mock.patch.object(sp, "value", return_value=15.0), \
                mock.patch("backend.options.spread_research.cost_points", return_value=1.0):
            res = mtf_backtest.run(date(2026, 11, 23), date(2026, 11, 25), symbols=["NIFTY", "SENSEX"],
                                   split_date=date(2026, 11, 24), variants=[mtf_backtest.VARIANTS_H4_CHECK[0]])
        row = res["variants"][0]
        self.assertEqual((row["all"]["trades"], row["all"]["bets"]), (2, 1))
        self.assertEqual(row["by_period"]["train"]["bets"], 1)


class MoreTradesPresetTests(unittest.TestCase):
    """23 Dec 2026: UNSTABLE days by their reason, next to the live rules."""

    def test_unstable_day_by_its_reason(self):
        f = mtf_backtest.unstable_regime
        flips, mixed, short = {"regime": "UNSTABLE", "raw": "STRONG_DOWN"}, {"regime": "UNSTABLE", "raw": "UNSTABLE"}, \
            {"regime": "UNSTABLE"}
        self.assertEqual([f(x, "flips") for x in (flips, mixed, short)], ["STRONG_DOWN", "UNSTABLE", "UNSTABLE"])
        self.assertEqual([f(x, "mixed") for x in (flips, mixed, short)], ["UNSTABLE", "SIDEWAYS", "UNSTABLE"])

    def test_the_replaced_regime_reaches_the_entry_check(self):
        days = ["2026-11-23", "2026-11-25"]
        data = {"h1": hourly(days), "h4": [], "m15": mtf_backtest.resample_15(five_min(days[0]) + five_min(days[1])),
                "daily": [{"ts": "2026-11-20T00:00:00", "close": 1}], "m15_source": "5minute resampled"}
        seen = {}
        for var in mtf_backtest.VARIANTS_MORE_TRADES:
            regimes = set()

            def evaluate(reg, h1, h4, m15, now, cfg, _r=regimes, _v=var):
                _r.add(reg)
                assert cfg["h4_structure"] is _v["h4_structure"]
                return {"signal": None}
            with mock.patch.object(mtf_backtest, "_bars", return_value=data), \
                    mock.patch.object(mtf_backtest, "_regime_info_before",
                                      return_value={"regime": "UNSTABLE", "raw": "STRONG_DOWN"}), \
                    mock.patch("backend.options.spread_mtf.evaluate", side_effect=evaluate), \
                    mock.patch("backend.options.store.vix_on", return_value=12.0):
                mtf_backtest.run(date(2026, 11, 23), date(2026, 11, 25), symbols=["NIFTY"], variants=[var])
            seen[var["name"][0]] = regimes
        self.assertEqual(seen["2"], {"UNSTABLE"})
        self.assertEqual(seen["3"], {"STRONG_DOWN"})
        self.assertEqual(seen["4"], {"UNSTABLE"})          # flips are not "mixed"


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
                         (True, False, "15m", False))   # 23 Dec 2026: no higher-lows check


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
            cfg = {**sp.settings(), "blocked_strategies": [{"strategy": "bull_put", "regimes": ["STRONG_UP"]}]}
            with mock.patch.object(sp, "settings", return_value=cfg):     # 17 Dec 2026: live blocks count here too
                stopped = mtf_backtest.run(date(2026, 11, 23), date(2026, 11, 23), symbols=["NIFTY"],
                                           variants=[{"name": "live", "pullback_touch_atr": 0.25, "pullback_bars": 6}])
        self.assertEqual(stopped["variants"][0]["all"]["trades"], 0)
        self.assertTrue(any(k.startswith("blocked: ") for k in stopped["variants"][0]["skipped"]))
        self.assertEqual(seen["expiries"], [self.EXPIRY])
        self.assertTrue(seen["chain"])
        self.assertTrue(all(r["priced_at"] == "2026-11-23T10:00" for r in seen["chain"]))
        row = res["variants"][0]
        self.assertEqual(row["entry_pricing"], {"signal_time": 1})
        t = row["trades"][0]
        self.assertEqual((t["exit_date"], t["exit_reason"], t["stop_check"]), ("2026-11-23", "stop", "1h 11:15"))
        self.assertEqual(t["entry_pricing"], "signal_time")
        self.assertIn("1h", row["by_stop_check"])
