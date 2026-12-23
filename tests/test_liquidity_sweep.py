"""Liquidity sweep + reclaim + volume (asked 14 Dec 2026): a level swept by 0.1–0.5 ATR and closed
back within 3 bars, with volume; trend and range setups; shadow on stock futures and MCX only."""

from tests._support import IsolatedStateTestCase, LineUpBeforeDec21, SweepOn
import unittest
from datetime import date, timedelta
from unittest import mock

from backend.signals import liquidity_sweep as ls

P = ls.params(None)
HOURS = ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]


def _weekdays(start: date, n: int) -> list[date]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def scenario(depth: float = 0.3, sweep_volume: float = 2500, reclaim: bool = True):
    """80 rising daily bars (daily trend up); 10 sessions of 1H bars stepping up 1 a day; on the
    last session three quiet bars, then a bar that dips ``depth`` under the previous session's low
    and closes back above it (``reclaim``) on ``sweep_volume`` (others 1000)."""
    days = _weekdays(date(2026, 6, 1), 81)
    daily = []
    for i, d in enumerate(days[:-1]):
        c = 100 + 0.5 * i + (0.3 if i % 2 else -0.3)
        daily.append({"ts": f"{d}T00:00:00", "open": c - 0.2, "high": c + 1.0, "low": c - 1.0, "close": c,
                      "volume": 1e6})
    hourly = []
    base = 140.0
    for d in days[-11:-1]:
        base += 1.0
        for k, h in enumerate(HOURS):
            c = base + [0, 0.5, 1.0, 0.6, 0.2, 0.7, 1.0][k]
            hourly.append({"ts": f"{d}T{h}:00", "open": c - 0.1, "high": c + 0.4, "low": c - 0.4, "close": c,
                           "volume": 1000})
    prev_low = min(b["low"] for b in hourly[-7:])
    today = days[-1]
    for h in HOURS[:3]:
        c = prev_low + 0.9
        hourly.append({"ts": f"{today}T{h}:00", "open": c, "high": c + 0.3, "low": c - 0.3, "close": c,
                       "volume": 1000})
    sweep = {"ts": f"{today}T12:15:00", "open": prev_low + 0.6, "high": prev_low + 0.9,
             "low": prev_low - depth, "close": prev_low + (0.5 if reclaim else -0.1), "volume": sweep_volume}
    return daily, hourly + [sweep], prev_low


def mirror(bars):
    return [{**b, "open": 400 - b["open"], "close": 400 - b["close"], "high": 400 - b["low"],
             "low": 400 - b["high"]} for b in bars]


class SweepTests(unittest.TestCase):
    def test_previous_session_low_swept_and_reclaimed_is_a_trend_long(self):
        daily, hourly, prev_low = scenario()
        row = ls.build(hourly, daily, "sweep_trend", "long", P, own_regime="STRONG_UP")
        self.assertTrue(row["valid"], row.get("reject_reason"))
        pat = row["pattern"]
        self.assertEqual(pat["level_kind"], "prev_day")
        self.assertAlmostEqual(pat["level"], round(prev_low, 2))
        self.assertTrue(P["min_depth_atr"] <= pat["depth_atr"] <= P["max_depth_atr"])
        self.assertLess(row["stop"], prev_low - 0.3)            # beyond the sweep extreme
        self.assertAlmostEqual(row["rr"], 2.0)
        self.assertAlmostEqual(row["target"] - row["entry"], 2 * (row["entry"] - row["stop"]), places=1)
        self.assertGreaterEqual(pat["volume_sweep"], 1.5)

    def test_range_sweep_needs_a_sideways_own_regime(self):
        daily, hourly, _ = scenario()
        row = ls.build(hourly, daily, "sweep_range", "long", P, own_regime="STRONG_UP")
        self.assertFalse(row["valid"])
        self.assertIn("own regime", row["reject_reason"])
        self.assertTrue(ls.build(hourly, daily, "sweep_range", "long", P, own_regime="SIDEWAYS")["valid"])

    def test_too_deep_is_a_real_break_and_low_volume_fails(self):
        daily, hourly, _ = scenario(depth=2.5)
        row = ls.build(hourly, daily, "sweep_trend", "long", P)
        self.assertFalse(row["valid"])
        self.assertIn("real break", row["reject_reason"])
        daily, hourly, _ = scenario(sweep_volume=1000)
        row = ls.build(hourly, daily, "sweep_trend", "long", P)
        self.assertIn("volume", row["reject_reason"])
        self.assertTrue(ls.build(hourly, daily, "sweep_trend", "long", ls.params({"volume": "none"}))["valid"])

    def test_no_reclaim_is_quiet_and_left_out(self):
        daily, hourly, _ = scenario(reclaim=False)
        row = ls.build(hourly, daily, "sweep_trend", "long", P)
        self.assertTrue(row.get("quiet"))
        self.assertEqual(ls.candidates(hourly, daily, P), [])

    def test_reclaim_within_three_bars_and_only_once(self):
        daily, hourly, prev_low = scenario(reclaim=False)
        nxt = {"ts": hourly[-1]["ts"][:10] + "T13:15:00", "open": prev_low - 0.1, "high": prev_low + 0.6,
               "low": prev_low - 0.2, "close": prev_low + 0.4, "volume": 1000}
        row = ls.build(hourly + [nxt], daily, "sweep_trend", "long", P)
        self.assertTrue(row["valid"], row.get("reject_reason"))
        self.assertEqual(row["pattern"]["sweep_ts"], hourly[-1]["ts"][:16])
        later = {**nxt, "ts": nxt["ts"][:10] + "T14:15:00", "close": prev_low + 0.6}
        self.assertTrue(ls.build(hourly + [nxt, later], daily, "sweep_trend", "long", P).get("quiet"))

    def test_trend_sweep_against_the_daily_trend_is_rejected(self):
        daily, hourly, _ = scenario()
        down = mirror(daily)
        row = ls.build(hourly, down, "sweep_trend", "long", P)
        self.assertIn("daily trend", row["reject_reason"])

    def test_shorts_mirror(self):
        daily, hourly, _ = scenario()
        row = ls.build(mirror(hourly), mirror(daily), "sweep_trend", "short", P)
        self.assertTrue(row["valid"], row.get("reject_reason"))
        self.assertGreater(row["stop"], row["entry"])
        self.assertLess(row["target"], row["entry"])

    def test_confirm_entry_waits_for_the_next_bar(self):
        daily, hourly, prev_low = scenario()
        p = ls.params({"entry": "confirm"})
        self.assertTrue(ls.build(hourly, daily, "sweep_trend", "long", p).get("quiet"))
        sweep = hourly[-1]
        weak = {"ts": sweep["ts"][:10] + "T13:15:00", "open": sweep["close"], "high": sweep["high"],
                "low": sweep["close"] - 0.2, "close": sweep["high"] - 0.1, "volume": 1000}
        self.assertIn("no confirmation", ls.build(hourly + [weak], daily, "sweep_trend", "long", p)["reject_reason"])
        strong = {**weak, "high": sweep["high"] + 0.5, "close": sweep["high"] + 0.3}
        row = ls.build(hourly + [strong], daily, "sweep_trend", "long", p)
        self.assertTrue(row["valid"], row.get("reject_reason"))
        self.assertEqual(row["entry"], round(strong["close"], 2))

    def test_rbi_day_blocks_nse_only(self):
        daily, hourly, _ = scenario()
        with mock.patch.object(ls, "_event_day", return_value="RBI policy"):
            self.assertIn("RBI", ls.build(hourly, daily, "sweep_trend", "long", P)["reject_reason"])
            self.assertTrue(ls.build(hourly, daily, "sweep_trend", "long", P, nse=False)["valid"])

    def test_prefilter_finds_the_sweep_bar(self):
        _, hourly, _ = scenario()
        self.assertIn(len(hourly) - 1, ls.sweep_bars(hourly, "long", P))

    def test_bad_settings_are_refused(self):
        for bad in ({"volume": "huge"}, {"entry": "now"}, {"setups": ["sweep_x"]},
                    {"min_depth_atr": 0.5, "max_depth_atr": 0.1}):
            with self.assertRaises(ValueError):
                ls.params(bad)


class LiveConfigTests(SweepOn, LineUpBeforeDec21, unittest.TestCase):
    def test_shadow_on_stock_futures_and_mcx_not_index_futures(self):
        from backend.decision.config import get_config
        cfg = get_config()
        for seg in ("stock_futures", "mcx"):
            self.assertIsNotNone(ls.config_for(cfg.instrument(seg).model_extra), seg)
        self.assertIsNone(ls.config_for(cfg.instrument("index_futures").model_extra))
        for setup in ls.SETUPS:
            self.assertTrue(cfg.global_.is_shadow("stock_futures", setup))
            self.assertTrue(cfg.global_.is_shadow("mcx", setup))
            self.assertIn(setup, cfg.global_.ai_panel.shadow_ideas.exclude)   # quiet: no Telegram ideas


class BacktestTests(SweepOn, unittest.TestCase):
    def test_runner_trades_the_sweep_one_book_per_setup(self):
        from backend.backtest import engine
        daily, hourly, _ = scenario()
        price = hourly[-1]["close"]
        day = date.fromisoformat(hourly[-1]["ts"][:10])
        after = [{"ts": f"{day}T13:15:00", "open": price, "high": price + 0.3, "low": price - 0.1,
                  "close": price + 0.2, "volume": 1000}]   # back to the limit entry: filled
        for d in _weekdays(day + timedelta(days=1), 3):    # a rally
            for h in HOURS:
                price += 0.5
                after.append({"ts": f"{d}T{h}:00", "open": price - 0.3, "high": price + 0.2,
                              "low": price - 0.4, "close": price, "volume": 1000})
        bars = {"day": daily, "60minute": hourly + after}
        real = ls.config_for
        both = lambda extra: {**real(extra), "setups": list(ls.SETUPS)}   # 14 Dec 2026: sweep_trend retired live
        with mock.patch.object(engine, "get_candles", lambda token, interval, limit=0: bars[interval]), \
                mock.patch.object(ls, "config_for", both):
            trades = engine.run_sweep(date(2026, 1, 1), date(2027, 1, 1), [{"symbol": "TEST", "spot_token": 1}], [])
        mine = [t for t in trades if t["signal_ts"] == hourly[-1]["ts"]]
        self.assertEqual([t["setup"] for t in mine], ["sweep_trend"])   # range: the stock isn't sideways
        t = mine[0]
        self.assertEqual(t["book"], "sweep_trend:TEST")
        self.assertEqual(t["level_kind"], "prev_day")
        self.assertEqual(t["status"], "closed")
        self.assertGreater(t["pnl_r"], 0)

    def test_only_current_segments_are_offered(self):
        from backend.backtest import batch, engine
        from backend.routers.rule_backtests import RunRequest
        self.assertIn("sweep_proxy", engine.RETIRED_SEGMENTS)
        offered = set(RunRequest.model_fields["segment"].annotation.__args__)
        self.assertEqual(offered, set(engine.SEGMENTS))
        for seg in engine.RETIRED_SEGMENTS:
            self.assertNotIn(seg, engine.SEGMENTS)
            self.assertNotIn(seg, dict(batch.JOBS))
        with self.assertRaises(ValueError):
            engine.start_backtest("orb_proxy", "current", date(2026, 1, 1), date(2026, 2, 1))


if __name__ == "__main__":
    unittest.main()


class SweepRetiredTests(IsolatedStateTestCase, unittest.TestCase):
    """Liquidity sweep retired 23 Dec 2026: not scanned, not live, open trades closed, dip in a winner kept."""

    def test_off_in_the_live_config(self):
        from backend.decision.config import get_config
        from backend.retire import retired_books
        cfg, setups = get_config(), retired_books()[1]
        for seg in ("stock_futures", "mcx"):
            self.assertIsNone(ls.config_for(cfg.instrument(seg).model_extra), seg)
            self.assertTrue(cfg.global_.is_shadow(seg, "sweep_range"), seg)
            self.assertIn((seg, "sweep_range"), setups)
        self.assertNotIn(("mcx", "rsi14_fade"), setups)
        self.assertFalse(cfg.global_.is_shadow("winner_dip", "winner_dip"))

    def test_waiting_trades_are_cancelled_and_others_kept(self):
        from backend.journal.store import add_records, list_records
        from backend.retire import close_retired_journal
        from tests.test_retire_dec22 import CloseTests
        rec = lambda seg, setup: CloseTests._rec(self, seg, setup)
        add_records([rec("stock_futures", "sweep_range"), rec("mcx", "sweep_range"), rec("mcx", "breakout"),
                     rec("winner_dip", "winner_dip")])
        close_retired_journal()
        got = {(r["segment"], r["setup"]): r["track_status"] for r in list_records("1 = 1")}
        self.assertEqual(got, {("stock_futures", "sweep_range"): "no_fill", ("mcx", "sweep_range"): "no_fill",
                               ("mcx", "breakout"): "pending", ("winner_dip", "winner_dip"): "pending"})


class OrbRetiredTests(unittest.TestCase):
    """ORB retired 14 Dec 2026: not scheduled, open trades closed by retire.py, off the backtest menu."""

    def test_orb_is_retired_in_the_live_config(self):
        from backend.retire import retired_books
        from backend.signals import orb
        self.assertFalse(orb.settings()["enabled"])
        self.assertIn(("stock_futures", "orb"), retired_books()[1])

    def test_scheduler_skips_the_orb_scan(self):
        from datetime import datetime
        from backend.scheduler import due_jobs, latest_closed_bar
        now = datetime(2026, 11, 23, 11, 17)
        bar = latest_closed_bar("NSE", "10minute", now)
        base = {"paused": False, "kite_connected": True, "instruments_fresh": True, "last_morning_attempt": None,
                "done": {"candles:NSE:10minute": bar}}
        self.assertIn("scan:orb", due_jobs(now, base))
        self.assertNotIn("scan:orb", due_jobs(now, {**base, "orb": False}))
