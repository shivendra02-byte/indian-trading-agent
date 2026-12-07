"""RSI overbought / oversold fade (asked 6 Dec 2026): daily RSI extreme → 1H reversal entry,
both sides, RSI 14 (30/70) and RSI 2 (10/90) side by side, shadow."""

import unittest

from tests._support import BeforeDec8
from datetime import date, timedelta
from unittest import mock

from backend.signals import rsi_extreme

P = rsi_extreme.params(None)


def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def scenario(trigger_up: float = 1.2, drop_days: int = 8):
    """80 quiet daily bars at ~100, then ``drop_days`` falling 2% a day (RSI 14 and RSI 2 oversold
    on the last one). Hourly: 7 bars a session; the last daily days drift down, the session after
    the signal day goes flat near the low, then one bar closes ``trigger_up`` above it."""
    days = _weekdays(date(2026, 6, 1), 80 + drop_days + 2)
    daily, price = [], 100.0
    for i, d in enumerate(days[:-2]):
        if i >= 80:
            price *= 0.98
        else:            # quiet: small alternating moves (perfectly flat closes read RSI 100)
            price = 100.0 + (0.3 if i % 2 else -0.3)
        o = price * (1.004 if i >= 80 else 1.0)
        daily.append({"ts": f"{d}T00:00:00", "open": o, "high": max(o, price) + 1.2,
                      "low": min(o, price) - 1.2, "close": price, "volume": 1e6})
    signal_day, watch_1, watch_day = days[-3], days[-2], days[-1]
    hourly = []
    hours = ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]
    level = daily[-6]["close"]
    for d in days[-7:-2]:                      # drifting down into the signal day
        target = next(b["close"] for b in daily if b["ts"].startswith(str(d)))
        for h in hours:
            level += (target - level) / 3
            hourly.append({"ts": f"{d}T{h}:00", "open": level + 0.1, "high": level + 0.3,
                           "low": level - 0.3, "close": level, "volume": 1000})
    low = level
    flat = []
    for d, hs in ((watch_1, hours), (watch_day, hours[:4])):   # flat at the low for 1.5 sessions ...
        for h in hs:
            flat.append({"ts": f"{d}T{h}:00", "open": low, "high": low + 0.2, "low": low - 0.2,
                         "close": low, "volume": 1000})
    trig = {"ts": f"{watch_day}T13:15:00", "open": low, "high": low + trigger_up + 0.1, "low": low - 0.1,
            "close": low + trigger_up, "volume": 2000}
    return daily, hourly + flat, trig, signal_day


def mirror(bars):
    return [{**b, "open": 200 - b["open"], "close": 200 - b["close"], "high": 200 - b["low"],
             "low": 200 - b["high"]} for b in bars]


class BuildTests(unittest.TestCase):
    def test_long_triggers_on_the_first_1h_close_beyond(self):
        daily, hourly, trig, sig_day = scenario()
        for setup in ("rsi14_fade", "rsi2_fade"):
            row = rsi_extreme.build(hourly + [trig], daily, setup, "long", P)
            self.assertTrue(row["valid"] and row["trackable"], (setup, row.get("reject_reason")))
            self.assertEqual(row["pattern"]["signal_day"], str(sig_day))
            self.assertLess(row["stop"], row["pattern"]["extreme"])
            self.assertGreater(row["target"], row["entry"])
            self.assertLessEqual(row["target"], row["pattern"]["mean"] + 1e-6)   # never beyond the mean ...
            self.assertLessEqual(row["rr"], P["max_rr"])                         # ... and capped at 3R
            self.assertEqual(row["max_hold_trading_days"], P["variants"][setup]["max_hold_trading_days"])

    def test_only_the_first_trigger_counts(self):
        daily, hourly, trig, _ = scenario()
        later = {**trig, "ts": trig["ts"].replace("13:15", "14:15"), "close": trig["close"] + 0.5,
                 "high": trig["high"] + 0.5}
        row = rsi_extreme.build(hourly + [trig, later], daily, "rsi14_fade", "long", P)
        self.assertFalse(row["valid"])
        self.assertIn("already triggered", row["reject_reason"])

    def test_waits_for_the_trigger(self):
        daily, hourly, _, _ = scenario()
        row = rsi_extreme.build(hourly, daily, "rsi14_fade", "long", P)
        self.assertIn("waiting for a 1H close", row["reject_reason"])

    def test_no_extreme_is_quiet(self):
        daily, hourly, trig, _ = scenario(drop_days=0)
        self.assertEqual(rsi_extreme.candidates(hourly + [trig], daily, P), [])

    def test_wrong_side_is_quiet(self):
        daily, hourly, trig, _ = scenario()
        rows = rsi_extreme.candidates(hourly + [trig], daily, P, directions=("short",))
        self.assertEqual(rows, [])     # oversold: no short watch

    def test_short_mirrors_long(self):
        daily, hourly, trig, _ = scenario()
        row = rsi_extreme.build(mirror(hourly + [trig]), mirror(daily), "rsi14_fade", "short", P)
        self.assertTrue(row["valid"], row.get("reject_reason"))
        self.assertGreater(row["stop"], row["entry"])
        self.assertLess(row["target"], row["entry"])

    def test_today_daily_bar_is_not_used(self):
        """Point in time: a daily bar dated the 1H bar's own day is still forming."""
        daily, hourly, trig, _ = scenario(drop_days=0)
        today = trig["ts"][:10]
        crash = {"ts": f"{today}T00:00:00", "open": 100, "high": 100, "low": 60, "close": 60, "volume": 1e6}
        self.assertEqual(rsi_extreme.candidates(hourly + [trig], daily + [crash], P), [])

    def test_mean_too_close_is_rejected(self):
        daily, hourly, trig, _ = scenario()
        p = rsi_extreme.params({"min_rr": 50})
        row = rsi_extreme.build(hourly + [trig], daily, "rsi14_fade", "long", p)
        self.assertIn("daily 20 EMA only", row["reject_reason"])

    def test_stop_too_wide_is_rejected(self):
        daily, hourly, trig, _ = scenario()
        p = rsi_extreme.params({"max_stop_daily_atr": 0.01})
        row = rsi_extreme.build(hourly + [trig], daily, "rsi14_fade", "long", p)
        self.assertIn("stop too wide", row["reject_reason"])

    def test_extreme_expires_after_the_watch_window(self):
        daily, hourly, trig, _ = scenario()
        p = rsi_extreme.params({"watch_sessions": 1})
        watch_1 = hourly[-5]["ts"][:10]          # the session between the signal day and the trigger
        quiet = {**daily[-1], "ts": f"{watch_1}T00:00:00", "close": daily[-1]["close"] * 1.05}
        self.assertTrue(rsi_extreme.build(hourly + [trig], daily, "rsi14_fade", "long", p)["valid"])
        # once a newer completed daily bar is not extreme, a 1-session watch has expired
        self.assertEqual(rsi_extreme.candidates(hourly + [trig], daily + [quiet], p, directions=("long",)), [])


class ParamsTests(BeforeDec8, unittest.TestCase):
    def test_variants_and_validation(self):
        self.assertEqual(set(P["variants"]), {"rsi14_fade", "rsi2_fade"})
        one = rsi_extreme.params({"variants": [{"setup": "rsi2_fade", "oversold": 5}]})
        self.assertEqual(list(one["variants"]), ["rsi2_fade"])
        self.assertEqual(one["variants"]["rsi2_fade"]["oversold"], 5)
        with self.assertRaises(ValueError):
            rsi_extreme.params({"variants": ["rsi9_fade"]})
        with self.assertRaises(ValueError):
            rsi_extreme.params({"variants": [{"setup": "rsi14_fade", "oversold": 60}]})

    def test_live_config_is_shadow_on_stock_futures_and_mcx(self):
        from backend.decision.config import get_config
        cfg = get_config()
        for seg in ("stock_futures", "mcx"):
            self.assertIsNotNone(rsi_extreme.config_for(cfg.instrument(seg).model_extra), seg)
        self.assertIsNone(rsi_extreme.config_for(cfg.instrument("index_futures").model_extra))
        for setup in rsi_extreme.SETUPS:
            self.assertTrue(cfg.global_.is_shadow("stock_futures", setup))
            self.assertTrue(cfg.global_.is_shadow("mcx", setup))


class BacktestTests(BeforeDec8, unittest.TestCase):
    def test_runner_finds_the_trigger_and_keeps_one_book_per_variant(self):
        from backend.backtest import engine
        daily, hourly, trig, _ = scenario()
        price = trig["close"]
        day = date.fromisoformat(trig["ts"][:10])
        after = [{"ts": f"{day}T14:15:00", "open": price, "high": price + 0.3, "low": price - 0.1,
                  "close": price + 0.2, "volume": 1000}]   # back to the limit entry: filled
        for d in _weekdays(day + timedelta(days=1), 4):   # a rally back towards the mean
            for h in ("09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"):
                price += 0.6
                after.append({"ts": f"{d}T{h}:00", "open": price - 0.3, "high": price + 0.2,
                              "low": price - 0.4, "close": price, "volume": 1000})
        bars = {"day": daily, "60minute": hourly + [trig] + after}
        with mock.patch.object(engine, "get_candles", lambda token, interval, limit=0: bars[interval]):
            trades = engine.run_rsi_fade(date(2026, 1, 1), date(2027, 1, 1),
                                         [{"symbol": "TEST", "spot_token": 1}], [])
        setups = sorted(t["setup"] for t in trades)
        self.assertEqual(setups, ["rsi14_fade", "rsi2_fade"])
        for t in trades:
            self.assertEqual(t["signal_ts"], trig["ts"])
            self.assertEqual(t["book"], f"{t['setup']}:TEST")
            self.assertEqual(t["decision"], "passed")
            self.assertEqual(t["status"], "closed")
            self.assertGreater(t["pnl_r"], 0)
        stacking = engine.apply_position_books(trades, engine.RSI_FADE_PER_SCAN)
        self.assertEqual(stacking["all_trackable"], 0)          # the two variants don't block each other
        self.assertTrue(all(t["shortlisted"] for t in trades))


if __name__ == "__main__":
    unittest.main()
