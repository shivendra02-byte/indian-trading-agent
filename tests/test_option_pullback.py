"""NIFTY option buying v2 (21 Dec 2026): the pullback setup, futures VWAP and same-slot volume,
contract choice, the premium simulation (fill, 1R, size, exits, costs), day limits, the
backtest books and the tracker hook."""

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.options import option_buy
from backend.signals import opt_pullback as op

CFG = {**op.DEFAULTS}
COSTS = {
    "slippage_points_per_leg": {"NIFTY": 0.5}, "brokerage_per_order": 20.0,
    "stt_sell_pct": [{"from": "2024-10-01", "pct": 0.1}], "stt_sell_pct_before": 0.0625,
    "exchange_pct": {"NSE": 0.03503, "BSE": 0.0325}, "gst_pct": 18.0, "stamp_buy_pct": 0.003,
    "sebi_per_crore": 10.0,
}
NO_COSTS = {**COSTS, "slippage_points_per_leg": {"NIFTY": 0.0}, "brokerage_per_order": 0.0,
            "stt_sell_pct": [], "stt_sell_pct_before": 0.0, "exchange_pct": {"NSE": 0.0}, "gst_pct": 0.0,
            "stamp_buy_pct": 0.0, "sebi_per_crore": 0.0}


def ohlc(rows, day="2026-12-21", start=(9, 15)):
    t = datetime.fromisoformat(f"{day}T{start[0]:02d}:{start[1]:02d}:00")
    out = []
    for o, h, l, c in rows:
        out.append({"ts": t.isoformat(timespec="seconds"), "open": o, "high": h, "low": l, "close": c, "volume": 0})
        t += timedelta(minutes=5)
    return out


# A morning that rises, makes a higher low at bar 7, pulls back to VWAP (103) and turns up on bar 17.
TODAY = [
    (102.5, 103.0, 102.0, 102.5), (102.5, 102.8, 101.0, 101.5), (101.5, 101.8, 100.0, 100.8),
    (100.8, 101.8, 101.0, 101.5), (101.5, 102.6, 102.0, 102.4), (102.4, 103.4, 103.0, 103.2),
    (103.2, 103.3, 102.0, 102.5), (102.5, 102.7, 101.5, 102.0), (102.0, 103.6, 102.5, 103.5),
    (103.5, 104.6, 104.0, 104.4), (104.4, 105.6, 105.0, 105.4), (105.4, 105.5, 104.0, 104.5),
    (104.5, 104.7, 103.8, 104.2), (104.2, 104.4, 103.2, 103.8), (103.8, 104.4, 103.6, 104.1),
    (104.1, 104.6, 103.9, 104.3), (104.3, 105.0, 104.2, 104.8), (104.8, 106.2, 104.6, 106.0),
]


def check_long(variant="a", rows=TODAY, vol_ratio=None, vol_days=0, regime=(1, "")):
    bars = ohlc(rows)
    vwap = [103.0] * len(bars)
    return op.check(bars, 0, vwap, variant, CFG, vol_ratio, vol_days, atr_values=[2.0] * len(bars),
                    regime=regime)


class SetupTests(unittest.TestCase):
    def test_pullback_to_vwap_with_a_higher_low_and_a_trigger_is_a_long(self):
        c = check_long()
        self.assertTrue(c["valid"], c.get("reject_reason"))
        self.assertEqual(c["direction"], "long")
        self.assertEqual(c["entry"], 106.0)
        self.assertEqual(c["stop"], 103.0)            # pullback low 103.2 − 0.1 × ATR 2
        self.assertEqual(c["target"], 112.0)

    def test_regime_against_blocks_books_with_the_regime(self):
        c = check_long(regime=(-1, ""))
        self.assertFalse(c["valid"])
        self.assertIn("long: 15-minute regime against", c["reject_reason"])
        self.assertTrue(check_long("c", vol_ratio=1.5, vol_days=20, regime=(-1, ""))["valid"])   # c has no regime

    def test_volume_books_need_the_same_slot_volume(self):
        self.assertIn("futures volume 1x", check_long("d", vol_ratio=1.0, vol_days=20)["reject_reason"])
        self.assertIn("baseline: 4 days", check_long("d", vol_ratio=None, vol_days=4)["reject_reason"])
        self.assertTrue(check_long("d", vol_ratio=1.3, vol_days=20)["valid"])

    def test_a_close_through_the_higher_low_breaks_the_structure(self):
        rows = list(TODAY)
        rows[13] = (104.2, 104.4, 101.0, 101.4)        # closes below the 101.5 higher low
        c = check_long(rows=rows)
        self.assertFalse(c["valid"])
        self.assertIn("pullback closed through the last higher low", c["reject_reason"])

    def test_no_trigger_without_a_close_above_the_previous_high(self):
        rows = list(TODAY)
        rows[17] = (104.8, 105.2, 104.6, 104.9)
        self.assertIn("no close beyond the previous bar's high", check_long(rows=rows)["reject_reason"])

    def test_pivots_use_only_confirmed_bars(self):
        bars = ohlc(TODAY)
        lows, _ = op.pivots(bars, 2, 2, confirmed_by=8)
        self.assertEqual([i for i, _ in lows], [2])    # bar 7 needs bars 8 and 9 to be confirmed
        lows, _ = op.pivots(bars, 2, 2, confirmed_by=9)
        self.assertEqual([i for i, _ in lows], [2, 7])
        self.assertEqual(op.structure_level(bars, 1, 2, 2, 10), 101.5)

    def test_futures_vwap_is_moved_into_index_points_and_falls_back_to_twap(self):
        idx = ohlc([(100, 101, 99, 100), (100, 102, 100, 101)])
        fut = {b["ts"]: {**b, "open": b["open"] + 50, "high": b["high"] + 50, "low": b["low"] + 50,
                         "close": b["close"] + 50, "volume": 10} for b in idx}
        vwap, source = op.session_vwap(idx, fut)
        self.assertEqual(source, "futures")
        self.assertAlmostEqual(vwap[0], 100.0)             # (101+99+100)/3 + 50 − basis 50
        self.assertAlmostEqual(vwap[1], (150 * 10 + 151 * 10) / 20 - 50)
        vwap, source = op.session_vwap(idx, {idx[0]["ts"]: fut[idx[0]["ts"]]})
        self.assertEqual(source, "twap")
        self.assertAlmostEqual(vwap[1], (100 + 101) / 2)

    def test_same_slot_volume_ratio(self):
        hist = {f"2026-12-{d:02d}": {"09:30": 100.0 + d} for d in range(1, 13)}
        ratio, n = op.slot_volume_ratio(hist, "2026-12-21", "09:30", 214.0, 20, 10)
        self.assertEqual(n, 12)
        self.assertEqual(ratio, round(214.0 / 106.5, 2))
        self.assertEqual(op.slot_volume_ratio(hist, "2026-12-05", "09:30", 200.0, 20, 10), (None, 4))

    def test_books(self):
        self.assertEqual(op.books(CFG), ["opt_pb_a", "opt_pb_a_ts", "opt_pb_b", "opt_pb_b_ts",
                                         "opt_pb_c", "opt_pb_c_ts", "opt_pb_d", "opt_pb_d_ts"])
        self.assertEqual(op.book_spec("opt_pb_c_ts"), ("c", True))


class ContractTests(unittest.TestCase):
    def test_expiry_needs_two_trading_days(self):
        # Monday 21 Dec 2026: Tuesday's expiry has one trading day left → the next weekly
        self.assertEqual(option_buy.pick_expiry(["2026-12-22", "2026-12-29"], date(2026, 12, 21), 2), "2026-12-29")
        self.assertEqual(option_buy.pick_expiry(["2026-12-22", "2026-12-29"], date(2026, 12, 18), 2), "2026-12-22")

    def test_strike_offset_is_in_the_money(self):
        self.assertEqual(option_buy.strike_for(24012, "long", 50), 24000.0)
        self.assertEqual(option_buy.strike_for(24012, "long", 50, 1), 23950.0)
        self.assertEqual(option_buy.strike_for(24012, "short", 50, 1), 24050.0)

    def test_delta_from_the_price(self):
        d, iv = option_buy.entry_delta(120.0, 24000.0, 24000.0, "CE", "2026-12-29", datetime(2026, 12, 21, 10, 0))
        self.assertTrue(0.45 < d < 0.6 and iv)
        self.assertEqual(option_buy.entry_delta(0.0, 24000.0, 24000.0, "CE", "2026-12-29",
                                                datetime(2026, 12, 21, 10, 0)), (0.5, None))


class DayLimitTests(unittest.TestCase):
    def test_limits(self):
        self.assertIsNone(option_buy.day_block([], CFG))
        self.assertEqual(option_buy.day_block([{"status": "open"}], CFG), "a position is already open")
        self.assertEqual(option_buy.day_block([{"status": "closed", "r": -1}, {"status": "closed", "r": -0.5}], CFG),
                         "2 trades already today")
        self.assertIn("losses in a row", option_buy.day_block(
            [{"status": "closed", "r": -1}, {"status": "closed", "r": -1}], {**CFG, "max_trades_day": 5}))
        self.assertIn("daily stop", option_buy.day_block([{"status": "closed", "r": -2.1}], CFG))
        self.assertIsNone(option_buy.day_block([{"status": "no_fill"}, {"status": "closed", "r": 1.0}], CFG))


def option_path(rows, day="2026-12-21", start=(10, 0)):
    return ohlc(rows, day, start)


def index_path(closes, day="2026-12-21", start=(10, 0), ema=None):
    out = []
    t = datetime.fromisoformat(f"{day}T{start[0]:02d}:{start[1]:02d}:00")
    prev = closes[0]
    for k, c in enumerate(closes):
        out.append({"ts": t.isoformat(timespec="seconds"), "open": prev, "high": max(prev, c) + 1,
                    "low": min(prev, c) - 1, "close": c, "ema": (ema[k] if ema else c - 100)})
        prev, t = c, t + timedelta(minutes=5)
    return out


def run_sim(idx, opt, *, entry=24000.0, stop=23960.0, capital=1_000_000, lot=65, time_stop=False,
            costs=NO_COSTS, cfg=None, final=True, delta=0.5):
    return option_buy.simulate(
        direction="long", entry=entry, stop=stop, atr=20.0, index_bars=idx, option_bars=opt,
        fill_after="2026-12-21T10:00:00", cfg={**CFG, **(cfg or {})}, delta_fn=lambda p, at: (delta, 0.12),
        lot_size=lot, capital=capital, time_stop=time_stop, costs=costs, symbol="NIFTY", strike=24000.0,
        kind="CE", final=final)


class PremiumSimTests(unittest.TestCase):
    def test_fill_one_r_size_and_target(self):
        # fill 100; 1R = min(40 × 0.5 = 20, 35% of 100 = 35) = 20; ₹5,000 risk → 3 lots of 65
        idx = index_path([24000, 24010, 24030, 24050])
        opt = option_path([(100, 104, 99, 103), (103, 121, 102, 120), (120, 141, 119, 140), (140, 141, 139, 140)])
        r = run_sim(idx, opt)
        self.assertEqual((r["premium_fill"], r["one_r_premium"], r["lots"]), (100.0, 20.0, 3))
        self.assertEqual(r["exit_reason"], "target")
        self.assertTrue(r["partial_booked"])           # 1 of 3 lots at +1R, 2 at +2R
        self.assertAlmostEqual(r["premium_exit"], (120 + 2 * 140) / 3, places=2)
        self.assertEqual(r["cost_r"], 0.0)
        self.assertAlmostEqual(r["premium_r_net"], (400 / 3 - 100) / 20, places=2)

    def test_no_partial_with_one_lot_and_size_zero_is_skipped(self):
        idx = index_path([24000, 24010, 24030])
        opt = option_path([(100, 104, 99, 103), (103, 121, 102, 120), (120, 141, 119, 140)])
        r = run_sim(idx, opt, capital=200_000)             # ₹1,000 budget → 0 lots of 65 × 20
        self.assertEqual((r["status"], r["lots"]), ("skipped", 0))
        r = run_sim(idx, opt, capital=300_000)             # ₹1,500 → 1 lot
        self.assertEqual(r["lots"], 1)
        self.assertFalse(r["partial_booked"])
        self.assertEqual(r["premium_exit"], 140.0)

    def test_hard_premium_stop_and_one_r_from_it(self):
        # wide index stop: 400 × 0.5 = 200 > 35 → 1R = 35% of 100 = 35, stop at 65
        idx = index_path([24000, 23990, 23980])
        opt = option_path([(100, 101, 90, 92), (92, 93, 60, 62), (62, 63, 55, 56)])
        r = run_sim(idx, opt, stop=23600.0)
        self.assertEqual((r["one_r_premium"], r["risk_basis"]), (35.0, "premium stop"))
        self.assertEqual((r["exit_reason"], r["premium_exit"]), ("premium_stop", 65.0))
        self.assertAlmostEqual(r["premium_r_gross"], -1.0)

    def test_index_stop_prices_the_option_from_delta(self):
        idx = index_path([24000, 23975, 23950])            # bar 2 opens 23975, low 23949 < stop 23960
        opt = option_path([(100, 101, 95, 96), (96, 97, 80, 82), (82, 83, 70, 72)])
        r = run_sim(idx, opt)
        self.assertEqual(r["exit_reason"], "index_stop")
        self.assertAlmostEqual(r["premium_exit"], 82 + 0.5 * (23960 - 23975), places=2)   # 74.5

    def test_breakeven_then_ema_exit(self):
        idx = index_path([24000, 24020, 24030, 24010], ema=[23950, 23990, 24020, 24015])
        opt = option_path([(100, 104, 99, 103), (103, 121, 102, 118), (118, 124, 115, 122), (122, 123, 110, 112)])
        r = run_sim(idx, opt, capital=300_000)
        self.assertEqual((r["exit_reason"], r["premium_exit"]), ("ema_exit", 112.0))
        self.assertEqual(r["stop_state"], "trailing")

    def test_time_stop_only_in_the_time_stop_books(self):
        idx = index_path([24000 + k for k in range(8)])
        opt = option_path([(100, 102, 98, 100)] * 8)
        r = run_sim(idx, opt, time_stop=True)
        self.assertEqual((r["exit_reason"], r["bars_held"]), ("time_stop", 6))
        r = run_sim(idx, opt, time_stop=False, final=False)
        self.assertEqual(r["status"], "open")

    def test_session_end_and_costs(self):
        idx = index_path([24000, 24001], start=(15, 5))
        opt = option_path([(100, 102, 98, 101), (101, 103, 99, 102)], start=(15, 5))
        r = option_buy.simulate(
            direction="long", entry=24000.0, stop=23960.0, atr=20.0, index_bars=idx, option_bars=opt,
            fill_after="2026-12-21T15:05:00", cfg=CFG, delta_fn=lambda p, at: (0.5, None), lot_size=65,
            capital=1_000_000, time_stop=False, costs=COSTS, symbol="NIFTY", strike=24000.0, kind="CE")
        self.assertEqual((r["exit_reason"], r["exit_ts"]), ("session_end", "2026-12-21T15:10:00"))
        self.assertGreater(r["cost_r"], 0.0)
        self.assertAlmostEqual(r["premium_r_net"], r["premium_r_gross"] - r["cost_r"], places=2)

    def test_no_option_bar_yet_is_pending(self):
        self.assertEqual(run_sim(index_path([24000]), [], final=False)["status"], "pending")
        self.assertEqual(run_sim(index_path([24000]), [], final=True)["status"], "no_fill")


class BacktestBookTests(unittest.TestCase):
    def test_books_keep_their_day_limits(self):
        from backend.backtest import option_pullback
        bars = []
        for day in ("2026-12-17", "2026-12-18"):
            bars += ohlc([(24000, 24001, 23999, 24000)] * 75, day=day)

        def fake_candidates(window, fut_today, fut_history, pb, atr_values=None, ema5=None):
            last = window[-1]
            return [{"setup": "opt_pb_a", "signal_ts": last["ts"], "valid": True, "trackable": True,
                     "direction": "long", "entry": 24000.0, "stop": 23980.0, "target": 24040.0, "rr": 2.0,
                     "atr": 10.0, "score": 60.0, "variant": "a", "time_stop": False, "vwap_source": "twap"}]

        def losing(c, path, fill_until, d):     # each trade loses after three bars
            return {"status": "closed", "pnl_r": -1.0, "exit_reason": "stop", "exit_ts": path[2]["ts"],
                    "fill_ts": path[0]["ts"]}

        oc = {"underlying": "NIFTY", "strike_step": 50, "pullback": {**CFG}}
        with mock.patch.object(op, "candidates", fake_candidates):
            trades = option_pullback.run(bars, date(2026, 12, 17), date(2026, 12, 18), oc, losing,
                                         lambda d: False, futures={}, price_options=False)
        per_day = {}
        for t in trades:
            per_day.setdefault(t["signal_ts"][:10], []).append(t)
        self.assertEqual(sorted(len(v) for v in per_day.values()), [2, 2])
        a, b = per_day["2026-12-17"]
        self.assertGreaterEqual(b["signal_ts"], a["exit_ts"])   # one position at a time
        self.assertTrue(all(t["shortlisted"] and t["premium_book"] for t in trades))

    def test_summary_splits(self):
        from backend.backtest.option_pullback import summary
        rows = []
        for k in range(4):
            rows.append({"setup": "opt_pb_a", "direction": "long" if k % 2 else "short", "premium_book": True,
                         "signal_ts": f"2026-12-{10 + k:02d}T10:00:00", "pnl_r": 1.0, "premium_r": -0.5 + k * 0.5,
                         "premium_r_gross": 0.0, "cost_r": 0.1, "dte": 2 + k, "vix": 12 + k, "regime": "STRONG_UP",
                         "premium_exit_reason": "target", "premium_status": "closed"})
        s = summary(rows, split_date="2026-12-12")
        book = s["books"]["opt_pb_a"]
        self.assertEqual(book["all"]["trades"], 4)
        self.assertEqual(book["index_won_option_lost"]["trades"], 2)     # index +1R, option ≤ 0
        self.assertEqual(set(book["by_side"]), {"CE", "PE"})
        self.assertEqual(set(book["by_dte"]), {"2", "3-4", "5+"})
        self.assertEqual(book["by_period"]["test"]["trades"], 2)
        self.assertFalse(book["all"]["evidence"])


class LiveConfigTests(unittest.TestCase):
    def test_shadow_revival(self):
        from backend.decision.config import get_config
        from backend.signals import nifty_options as no
        cfg = no.settings()
        self.assertTrue(cfg["enabled"] and cfg["pullback"]["enabled"])
        self.assertNotIn("opt_orb", cfg["setups"])
        self.assertIn("nifty_options", get_config().global_.shadow_strategies)
        self.assertTrue(cfg["premium_recording"]["futures"])

    def test_tracker_prices_v2_records_on_the_option(self):
        from backend.journal import tracker
        with mock.patch("backend.signals.nifty_options.track_premium", return_value={"track_status": "open"}) as tp:
            self.assertEqual(tracker.track_record({"segment": "nifty_options", "extra": {"premium_book": True}}),
                             {"track_status": "open"})
        tp.assert_called_once()


if __name__ == "__main__":
    unittest.main()


from tests._support import IsolatedStateTestCase   # noqa: E402

SPOT, FUT = 256265, 9001


class LiveScanAndTrackTests(IsolatedStateTestCase, unittest.TestCase):
    """The live v2 path on a database: the scan picks the option with 2+ trading days left and
    journals it; the tracker prices it on the stored option bars."""

    def setUp(self):
        super().setUp()
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        rows = [(SPOT, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-12-21"),
                (FUT, "NFO", "NFO-FUT", "NIFTY26DECFUT", "NIFTY", "FUT", "2026-12-29", 0, 65, 0.05, "2026-12-21")]
        tok = 5000
        self.tokens = {}
        for exp in ("2026-12-22", "2026-12-29"):
            for strike in (23950, 24000, 24050):
                for kind in ("CE", "PE"):
                    tok += 1
                    self.tokens[(exp, strike, kind)] = tok
                    rows.append((tok, "NFO", "NFO-OPT", f"NIFTY{exp}{strike}{kind}", "NIFTY", kind, exp,
                                 float(strike), 65, 0.05, "2026-12-21"))
        with self.db.get_db() as conn:
            conn.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", rows)

        def series(start, closes, base=None):
            t = datetime.fromisoformat(start)
            out, prev = [], closes[0]
            for c in closes:
                out.append({"date": t, "open": prev, "high": max(prev, c) + 1, "low": min(prev, c) - 1,
                            "close": c, "volume": 1000, "oi": 0})
                prev, t = c, t + timedelta(minutes=5)
            return out
        # the index after the 10:00 signal bar: up 10 points a bar
        save_candles(SPOT, "5minute", series("2026-12-21T10:05:00", [24000 + 10 * k for k in range(12)]))
        # the bought call (2026-12-29 24000 CE): 100 → up 4 a bar
        save_candles(self.tokens[("2026-12-29", 24000, "CE")], "5minute",
                     series("2026-12-21T10:05:00", [100 + 4 * k for k in range(12)]))

    def test_scan_journals_the_next_weekly_and_the_tracker_prices_it(self):
        from backend.journal.store import add_records, list_records
        from backend.journal.tracker import track_record
        from backend.signals import nifty_options as no
        cfg = no.settings()
        cand = {"setup": "opt_pb_a", "signal_ts": "2026-12-21T10:00:00", "valid": True, "trackable": True,
                "direction": "long", "entry": 24005.0, "stop": 23985.0, "target": 24045.0, "rr": 2.0, "atr": 10.0,
                "score": 60.0, "factors": {"variant": "a"}, "stages": [], "variant": "a", "time_stop": False,
                "vwap_source": "futures", "vol_ratio": 1.4}
        with mock.patch.object(op, "candidates", return_value=[cand]):
            rows, records = no.pullback_scan([], date(2026, 12, 21), datetime(2026, 12, 21, 10, 5),
                                             {"instrument_token": SPOT}, cfg, "STRONG_UP")
        self.assertEqual(len(records), 1, rows)
        extra = records[0]["extra"]
        self.assertEqual((extra["expiry"], extra["strike"], extra["option_type"]), ("2026-12-29", 24000.0, "CE"))
        self.assertEqual((extra["dte"], extra["futures_token"]), (5, FUT))
        add_records(records)
        rec = list_records("setup = 'opt_pb_a'")[0]
        fields = track_record(rec)
        p = fields["extra"]["premium"]
        self.assertEqual(p["premium_fill"], 100.0)               # the call's open after the signal bar
        self.assertEqual(fields["track_status"], "closed")
        self.assertEqual(fields["exit_reason"], "target")         # +2R on the premium, same day
        self.assertGreaterEqual(p["premium_r_gross"], 1.5)        # half at +1R, half at +2R (or all at +2R)
        self.assertEqual(fields["pnl_r"], p["premium_r_net"])     # journal R = premium R after costs
        self.assertLess(fields["pnl_r"], p["premium_r_gross"])
        self.assertGreater(fields["pnl_rupees"], 0)
        self.assertEqual(fields["qty"], p["lots"] * 65)
