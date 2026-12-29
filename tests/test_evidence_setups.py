"""7 Dec 2026: the evidence-based setups that went live — wide pullback / 10-bar breakout variants,
ORB on stocks in play, first-half-hour momentum, the 52-week-high cash book, the RSI fades' 200-day
filter, option spreads held on their entry day, NIFTY option buying retired, and the backtests."""

import math
import unittest
from datetime import date, datetime

from tests._support import DipOn, LineUpBeforeDec21, IsolatedStateTestCase, RetiredDec22On
from tests.test_signals import make_bars, uptrend


def trend_pullback_bars():
    closes = [100 * 1.004 ** i * (1 + 0.03 * math.sin((i + 18) / 3)) for i in range(280)]
    base = closes[-1]
    closes += [base * (1 - 0.03 * (i + 1) / 3) for i in range(3)]
    closes.append(closes[-1] * 1.03)
    bars = make_bars(closes, wiggle=0.005)
    bars[-1].update(open=closes[-2], low=closes[-2] * 0.997, high=closes[-1] * 1.001)
    return bars


def breakout_bars(volume_mult=2.5):
    closes = uptrend(260, step=0.004)
    base = closes[-1]
    closes += [base * (1 + 0.004 * math.sin(i)) for i in range(25)]
    closes.append(base * 1.012)
    bars = make_bars(closes, wiggle=0.004)
    bars[-1].update(volume=int(1_000_000 * volume_mult), open=base, high=base * 1.013, low=base * 0.999)
    return bars


class VariantSetupTests(unittest.TestCase):
    def test_variants_run_only_for_their_books(self):
        from backend.signals.setups import active_setups, base_setup
        self.assertNotIn("pullback_wide", active_setups())            # cash swing / old backtests unchanged
        for book in ("stock_futures", "index_futures", "mcx"):
            self.assertIn("breakout_10", active_setups(book))
        for book in ("index_futures", "mcx"):
            self.assertIn("pullback_wide", active_setups(book))
        self.assertNotIn("pullback_wide", active_setups("stock_futures"))   # retired there 18 Dec 2026
        self.assertNotIn("breakout_10", active_setups("cash_swing"))
        self.assertEqual((base_setup("pullback_wide"), base_setup("breakout_10"), base_setup("pullback")),
                         ("pullback", "breakout", "pullback"))

    def test_live_variant_parameters(self):
        from backend.decision.config import get_config
        st = get_config().strategies
        w, b = st["pullback_wide"].model_extra, st["breakout_10"].model_extra
        self.assertEqual((w["touch_tolerance_atr"], w["touch_bars"], st["pullback_wide"].min_rr), (0.5, 5, 1.5))
        self.assertEqual((st["breakout_10"].lookback, st["breakout_10"].volume_multiplier, st["breakout_10"].min_rr),
                         (10, 1.2, 1.5))
        self.assertEqual((w["scored_confirmations"], b["scored_confirmations"]), (["2h"], ["2h"]))
        # the old setups are unchanged
        self.assertEqual((st["pullback"].model_extra["touch_tolerance_atr"], st["breakout"].lookback), (0.25, 20))

    def test_10_bar_breakout_takes_a_lighter_volume_breakout(self):
        from backend.marketdata.candles import resample_weekly
        from backend.signals.setups import evaluate
        bars = breakout_bars(volume_mult=1.3)
        cands = evaluate(bars, resample_weekly(bars), "STRONG_UP", directions=("long",), is_stock=False,
                         book="stock_futures")
        brk = next(c for c in cands if c["setup"] == "breakout")
        b10 = next(c for c in cands if c["setup"] == "breakout_10")
        self.assertIn("volume", brk["reject_reason"])                   # 1.3x < 1.5x
        self.assertTrue(b10["valid"], b10.get("reject_reason"))         # 1.3x >= 1.2x
        self.assertEqual(b10["base_setup"], "breakout")

    def test_variant_found_with_the_base_and_counted_once(self):
        from backend.marketdata.candles import resample_weekly
        from backend.signals.setups import drop_duplicate_levels, evaluate
        bars = trend_pullback_bars()
        cands = evaluate(bars, resample_weekly(bars), "STRONG_UP", directions=("long",), book="index_futures")
        pb = next(c for c in cands if c["setup"] == "pullback")
        wide = next(c for c in cands if c["setup"] == "pullback_wide")
        self.assertTrue(pb["valid"], pb.get("reject_reason"))
        self.assertTrue(wide["trackable"], wide.get("reject_reason"))
        drop_duplicate_levels(cands)
        same = (wide["entry"], wide["stop"], wide["target"]) == (pb["entry"], pb["stop"], pb["target"])
        self.assertEqual(wide["valid"], not same)                      # an identical order counts once (pullback kept)
        self.assertTrue(pb["valid"])

    def test_2h_against_costs_points_for_the_variant_only(self):
        from backend.marketdata.candles import resample_weekly
        from backend.signals.setups import evaluate
        bars = trend_pullback_bars()
        falling = make_bars([200 * 0.995 ** i for i in range(120)])
        cands = evaluate(bars, resample_weekly(bars), "STRONG_UP", directions=("long",), book="mcx",
                         confirmations={"2h": falling})
        pb = next(c for c in cands if c["setup"] == "pullback")
        wide = next(c for c in cands if c["setup"] == "pullback_wide")
        self.assertIn("2h trend against", pb["reject_reason"])
        self.assertTrue(wide["trackable"], wide.get("reject_reason"))
        self.assertIn("2h_against", wide.get("penalties", {}))

    def test_blocked_setup_also_blocks_its_variant(self):
        from backend.signals.setups import apply_blocked_setups
        cands = [{"setup": "breakout_10", "base_setup": "breakout", "direction": "long", "valid": True}]
        n = apply_blocked_setups(cands, [{"setup": "breakout", "directions": ["long"], "regimes": ["SIDEWAYS"]}],
                                 "SIDEWAYS")
        self.assertEqual(n, 1)
        self.assertFalse(cands[0]["valid"])
        self.assertIn("breakout_10 blocked in SIDEWAYS", cands[0]["reject_reason"])


class LiveConfigTests(unittest.TestCase):
    def test_live_and_retired(self):
        from backend.decision.config import get_config
        g = get_config().global_
        for name in ("orb", "rsi14_fade", "rsi2_fade"):
            self.assertNotIn(name, g.shadow_strategies)
        # NIFTY option buying: retired 7 Dec 2026, back as shadow (v2 pullback books) on 21 Dec 2026
        self.assertTrue(get_config().instrument("nifty_options").enabled)
        self.assertIn("nifty_options", g.shadow_strategies)
        self.assertFalse(get_config().instrument("high52").enabled)       # retired 8 Dec 2026
        self.assertFalse(get_config().instrument("fhm").enabled)          # retired 22 Dec 2026
        self.assertEqual(dict(g.ai_panel.reviews_per_day), {"futures": 6, "mcx": 3, "cash": 2, "option_spreads": 2})
        self.assertEqual(g.limits.max_ai_evaluations_day, 13)
        self.assertEqual(g.ai_panel.top_per_scan_books.get("futures"), 2)

    def test_rsi_fades_need_the_200_day_trend(self):
        from backend.decision.config import get_config
        from backend.signals import rsi_extreme
        from tests.test_rsi_extreme import scenario
        # 22 Dec 2026: retired on stock futures; MCX keeps the same settings
        self.assertIsNone(rsi_extreme.config_for(get_config().instrument("stock_futures").model_extra))
        p = rsi_extreme.config_for(get_config().instrument("mcx").model_extra)
        self.assertEqual((p["trend_sma"], p["min_daily_bars"]), (200, 210))
        daily, hourly, trig, _ = scenario()
        q = {**rsi_extreme.params(None), "trend_sma": 50}
        row = rsi_extreme.build(hourly + [trig], daily, "rsi14_fade", "long", q)
        self.assertFalse(row["valid"])
        self.assertIn("trend filter", row["reject_reason"])           # an oversold dip below the average: no long
        ok = rsi_extreme.build(hourly + [trig], daily, "rsi14_fade", "long", rsi_extreme.params(None))
        self.assertTrue(ok["valid"], ok.get("reject_reason"))         # without the filter it fires

    def test_spreads_hold_their_entry_day(self):
        from backend.options.spreads import settings
        self.assertTrue(settings()["hold_entry_day"])


class OrbInPlayTests(unittest.TestCase):
    def bars(self, day: str, vol: int, up: bool = True):
        o, c = (100.0, 101.0) if up else (101.0, 100.0)
        return [{"ts": f"{day}T{t}:00", "open": o, "high": 101.2, "low": 99.8, "close": c if i == 2 else o,
                 "volume": vol} for i, t in enumerate(("09:15", "09:25", "09:35"))]

    def test_relative_volume_and_direction(self):
        from backend.signals.orb import open_direction, relative_volume
        by_day = {f"2026-11-{d:02d}": self.bars(f"2026-11-{d:02d}", 1000) for d in range(2, 20)}
        by_day["2026-11-20"] = self.bars("2026-11-20", 3000)
        self.assertAlmostEqual(relative_volume(by_day, "2026-11-20", 3, 14), 3.0)
        self.assertIsNone(relative_volume({"2026-11-20": by_day["2026-11-20"]}, "2026-11-20", 3, 14))   # < 5 days
        self.assertEqual(open_direction(by_day["2026-11-20"], 3), "long")
        self.assertEqual(open_direction(self.bars("2026-11-21", 1, up=False), 3), "short")

    def test_breakout_against_the_opening_range_is_rejected(self):
        from backend.signals.orb import evaluate_orb, settings
        from tests.test_orb import daily_atr3, day_bars
        cfg = settings()
        self.assertEqual((cfg["ranking"], cfg["direction_from_open"], cfg["results_check"], cfg["volume_required"]),
                         ("relative_volume", True, False, False))
        bars = day_bars(date(2026, 11, 20), [101.4])                     # flat opening range, then up
        bars[0]["open"], bars[2]["close"] = 100.8, 100.2                   # ... the range itself moved down
        c = evaluate_orb(bars, daily_atr3(), cfg=cfg)
        self.assertIn("against the opening range", c["reject_reason"])
        bars[0]["open"], bars[2]["close"] = 100.2, 100.8                   # range moved up: long allowed
        self.assertTrue(evaluate_orb(bars, daily_atr3(), cfg=cfg)["trackable"])


class FhmTests(unittest.TestCase):
    def daily(self, n=40, price=100.0, rng=2.0):
        bars = make_bars([price] * n)
        for b in bars:
            b.update(high=price + rng / 2, low=price - rng / 2)
        return bars                                                        # daily ATR = 2

    def test_signal(self):
        from backend.signals import fhm
        cfg = fhm.settings()
        long = fhm.signal(self.daily(), 101.0, 202.0, cfg)                # +1.0 = 0.5 ATR from the close
        self.assertTrue(long["valid"] and long["direction"] == "long", long.get("reject_reason"))
        self.assertAlmostEqual(long["entry"], 202.0 + 0.05 * 2.0 * 2.02, places=2)   # marketable limit
        risk = 0.3 * 2.0 * 202.0 / 100.0                                   # 0.3 ATR, in the contract's prices
        self.assertAlmostEqual(long["entry"] - long["stop"], risk, places=2)
        self.assertAlmostEqual(long["target"] - long["entry"], 1.5 * risk, places=2)
        self.assertTrue(60 <= long["score"] <= 100)
        short = fhm.signal(self.daily(), 98.0, 98.0, cfg)
        self.assertEqual((short["direction"], short["score"]), ("short", 100.0))   # 1 ATR: full score
        small = fhm.signal(self.daily(), 100.2, 100.2, cfg)               # 0.1 ATR < 0.2
        self.assertFalse(small["trackable"])
        self.assertIn("< 0.2 ATR", small["reject_reason"])

    def test_entry_times_and_scheduler(self):
        from backend.scheduler import due_jobs
        from backend.signals import fhm
        d = date(2026, 12, 8)
        self.assertEqual(fhm.nse_signal_end(d), datetime(2026, 12, 8, 15, 5))
        self.assertEqual(fhm.mcx_signal_end(d), datetime(2026, 12, 8, 23, 0))
        self.assertIsNone(fhm.nse_signal_end(date(2026, 12, 12)))         # Saturday
        now = datetime(2026, 12, 8, 15, 8)
        state = {"kite_connected": True, "instruments_fresh": True, "done": {
            "candles:NSE:10minute": datetime(2026, 12, 8, 15, 5), "candles:NSE:60minute": datetime(2026, 12, 8, 15, 15),
            "candles:NSE:day": datetime(2026, 12, 7, 15, 30), "candles:MCX:60minute": datetime(2026, 12, 8, 15, 0),
            "candles:MCX:day": datetime(2026, 12, 7, 23, 30)},
            "scans_done": {"nse_1h": datetime(2026, 12, 8, 15, 15), "mcx_1h": datetime(2026, 12, 8, 15, 0)},
            "fhm": {"nse": datetime(2026, 12, 8, 15, 5), "mcx": datetime(2026, 12, 8, 23, 0)}}
        self.assertIn("scan:fhm_nse", due_jobs(now, state))
        state["scans_done"]["fhm_nse"] = datetime(2026, 12, 8, 15, 5)
        self.assertNotIn("scan:fhm_nse", due_jobs(now, state))


class High52Tests(LineUpBeforeDec21, unittest.TestCase):
    def bars(self, volume_mult=2.5, jump=1.01):
        closes = uptrend(300, step=0.003)
        peak = closes[-1]
        closes += [peak * (0.96 + 0.01 * math.sin(i)) for i in range(25)]   # base below the old high
        bars = make_bars(closes, wiggle=0.004, end=date(2026, 11, 19))
        level = max(b["high"] for b in bars[-250:])
        brk = {"ts": "2026-11-20T00:00:00", "open": bars[-1]["close"], "close": level * jump,
               "high": level * jump * 1.002, "low": bars[-1]["close"] * 0.998, "volume": int(1_000_000 * volume_mult)}
        return bars + [brk]

    def test_breakout_found_and_rejections(self):
        from backend.signals import high52
        cfg = high52.settings()
        c = high52.candidate(self.bars(), cfg)
        self.assertTrue(c["valid"], c.get("reject_reason"))
        self.assertAlmostEqual(c["entry"] - c["stop"], c["risk_per_unit"], places=2)
        self.assertAlmostEqual((c["target"] - c["entry"]) / c["risk_per_unit"], 3.0, places=1)
        self.assertIn("volume", high52.candidate(self.bars(volume_mult=1.1), cfg)["reject_reason"])
        self.assertIn("extended", high52.candidate(self.bars(jump=1.06), cfg)["reject_reason"])
        found = high52.find_all(self.bars(), cfg)
        self.assertEqual([f["s"] for f in found], [len(self.bars()) - 1])

    def test_book_is_a_live_cash_book(self):
        from backend.decision.config import get_config
        from backend.journal.panel import CASH_SEGMENTS, review_book
        from backend.signals.daily_cash_scan import CASH_BOOKS
        self.assertIn("high52", CASH_SEGMENTS)
        self.assertIn("high52", CASH_BOOKS)
        self.assertEqual(review_book("high52"), "cash")
        self.assertFalse(get_config().global_.is_shadow("high52", "high52"))
        inst = get_config().instrument("high52")
        self.assertEqual((inst.model_extra["max_open_positions"], inst.model_extra["max_position_value"]), (5, 200000))


class BacktestSetupTests(IsolatedStateTestCase, unittest.TestCase):
    def test_every_current_setup_is_backtestable(self):
        from backend.backtest import batch, engine
        for seg in ("stock_futures_proxy", "index_futures_proxy"):
            self.assertIn(seg, engine.SEGMENTS)
            self.assertIn(seg, dict(batch.JOBS))
        # retired (8 / 14 / 22 Dec 2026): off the menu and the batch
        for seg in ("high52", "orb_proxy", "fhm_proxy", "rsi_fade_proxy"):
            self.assertIn(seg, engine.RETIRED_SEGMENTS)
            self.assertNotIn(seg, dict(batch.JOBS))
        self.assertEqual(engine.SEGMENTS[0], "stock_futures_proxy")       # dip in a winner retired 29 Dec 2026
        self.assertIn("nifty_options_proxy", batch.RETIRED)
        from backend.decision.config import available_rule_sets
        self.assertTrue({"before_dec8", "flat_1515"} <= set(available_rule_sets()))

    def test_flat_1515_rule_set_differs_only_by_the_intraday_exit(self):
        from backend.decision.config import EXPERIMENTS_DIR, config_path
        live = [ln for ln in open(config_path()).read().splitlines() if not ln.startswith("#")]
        flat = [ln for ln in open(EXPERIMENTS_DIR / "flat_1515.yaml").read().splitlines() if not ln.startswith("#")]
        extra = [ln for ln in flat if ln not in live]
        self.assertEqual(len(extra), 2)
        self.assertTrue(all("intraday_exit" in ln for ln in extra))
        self.assertEqual(len(flat) - len(live), 2)

    def test_fhm_backtest_on_index_bars(self):
        from datetime import timedelta
        from backend.backtest import engine
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        from tradingagents.utils.market_calendar import is_trading_day
        ensure_marketdata_tables()
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-11-20"))
        daily = make_bars([20000.0] * 80, end=date(2026, 11, 30))
        for b in daily:
            b.update(high=20100.0, low=19900.0, close=20000.0, open=20000.0)   # ATR 200
        save_candles(256265, "day", [{**b, "date": b["ts"]} for b in daily])
        rows, d = [], date(2026, 11, 2)
        starts = ["09:15", "09:25", "09:35"] + [f"{h:02d}:{m:02d}" for h in range(9, 16) for m in (45, 55, 5, 15, 25, 35)
                                               if "09:45" <= f"{h:02d}:{m:02d}" <= "15:25"]
        starts = sorted(set(starts))
        while d <= date(2026, 11, 27):
            if is_trading_day(d):
                for i, t in enumerate(starts):
                    px = 20000.0 + (60.0 if i >= 2 else 20.0 * i) + (40.0 if t >= "15:15" else 0.0)
                    rows.append({"ts": f"{d}T{t}:00", "open": px - 5, "high": px + 5, "low": px - 5, "close": px,
                                 "volume": 0, "date": f"{d}T{t}:00"})
            d += timedelta(days=1)
        save_candles(256265, "10minute", rows)
        trades = engine.run_fhm(date(2026, 11, 2), date(2026, 11, 27), [], daily)
        nifty = [t for t in trades if t["symbol"] == "NIFTY"]
        self.assertTrue(nifty)
        self.assertTrue(all(t["direction"] == "long" for t in nifty))   # +60 = 0.3 ATR opening move
        self.assertTrue(all(t["signal_ts"][11:16] == "14:55" for t in nifty))   # the bar ending 15:05
        self.assertTrue(all(t["status"] == "closed" and t["exit_ts"][:10] == t["signal_ts"][:10] for t in nifty),
                        [(t["status"], t.get("exit_ts"), t.get("exit_reason")) for t in nifty][:3])


class LiveScanSmokeTests(DipOn, RetiredDec22On, IsolatedStateTestCase, unittest.TestCase):
    def test_scans_run_on_an_empty_database(self):
        from unittest import mock
        from backend.signals import fhm, lowvol_mom, winner_dip
        from backend.marketdata import ensure_marketdata_tables
        from backend.signals.cash_swing import ensure_scan_tables
        ensure_marketdata_tables()
        ensure_scan_tables()
        with mock.patch("backend.signals.events.market_events_between", return_value={"verified": True, "events": []}):
            out = fhm.run_scan("nse", now=datetime(2026, 12, 8, 15, 7))
        self.assertEqual(out["status"], "ok", out)
        self.assertEqual(out["signals"], 0)
        out = winner_dip.run_scan(now=datetime(2026, 12, 8, 16, 0), force=True)   # high52 retired 8 Dec 2026
        self.assertEqual(out["status"], "blocked", out)             # no NIFTY data in an empty database
        self.assertIn("NIFTY", out["reason"])
        out = lowvol_mom.run_scan(now=datetime(2026, 12, 8, 16, 0), force=True)
        self.assertEqual(out["status"], "blocked", out)             # no instrument master yet


if __name__ == "__main__":
    unittest.main()
