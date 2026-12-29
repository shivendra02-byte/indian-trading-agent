"""Donchian squeeze breakout research book (asked 14 Dec 2026): ATR compression, then a close beyond
the 20-day channel on an expanding bar; entry next open, 2 ATR stop, breakeven at 1R, 10-day Donchian
trail, 3R target, 15-session time stop."""

import unittest
from datetime import date, timedelta

from backend.research import alerts, trend
from backend.research import config as rcfg

CTX = {"kind": "mcx", "pv": 10.0, "contract": "TESTM", "cost_bps": 0.0, "roll_bps": 0.0, "one_r": 10_000.0}


def _days(n: int, start: date = date(2025, 1, 1)) -> list[str]:
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def bars_with(squeeze: bool = True, after: list[tuple[float, float, float, float]] | None = None) -> list[dict]:
    """140 noisy sessions (range 4) around 100, then 12 quiet ones (range 0.6 if ``squeeze`` else 4),
    then a breakout bar closing at 104 with range 5, then ``after`` (open, high, low, close)."""
    rows = []
    for i in range(140):
        c = 100 + (1.0 if i % 2 else -1.0)
        rows.append((c, c + 2, c - 2, c))
    for _ in range(12):
        w = 0.3 if squeeze else 2.0
        rows.append((100.0, 100 + w, 100 - w, 100.0))
    rows.append((100.0, 104.5, 99.5, 104.0))
    rows += after or []
    days = _days(len(rows))
    return [{"ts": f"{d}T00:00:00", "open": o, "high": h, "low": l, "close": c, "volume": 1}
            for d, (o, h, l, c) in zip(days, rows)]


def params(**over) -> dict:
    return {**rcfg.strategy("donchian_squeeze"), **over}


class SqueezeSignalTests(unittest.TestCase):
    def test_break_after_a_squeeze_enters_next_open_with_a_two_atr_stop(self):
        bars = bars_with(after=[(104.5, 105.0, 104.0, 104.8)])
        trades = trend.simulate_squeeze(bars, params(), "TESTM", dict(CTX))
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual((t["direction"], t["status"], t["entry_price"]), ("long", "open", 104.5))
        atr = t["extra"]["atr"]
        self.assertAlmostEqual(t["entry_price"] - t["stop"], 2 * atr, places=1)
        self.assertLessEqual(t["extra"]["squeeze_rank"], 25)
        self.assertEqual(t["extra"]["signal_date"], bars[-2]["ts"][:10])

    def test_no_squeeze_no_trade_unless_the_filter_is_off(self):
        bars = bars_with(squeeze=False, after=[(104.5, 105.0, 104.0, 104.8)])
        self.assertEqual(trend.simulate_squeeze(bars, params(), "TESTM", dict(CTX)), [])
        self.assertEqual(len(trend.simulate_squeeze(bars, params(squeeze_pct=100), "TESTM", dict(CTX))), 1)

    def test_bar_without_range_expansion_is_not_a_signal(self):
        bars = bars_with()
        bars[-1].update(high=104.1, low=103.9)          # closes above the channel on a tiny bar
        self.assertEqual(trend.simulate_squeeze(bars + bars_with(after=[(104, 104, 104, 104)])[-1:],
                                                params(), "TESTM", dict(CTX)), [])

    def test_target_and_breakeven_and_shorts(self):
        up = [(104.5 + 2 * i, 106.5 + 2 * i, 104 + 2 * i, 106 + 2 * i) for i in range(14)]
        t = trend.simulate_squeeze(bars_with(after=up), params(), "TESTM", dict(CTX))[0]
        self.assertEqual((t["status"], t["exit_reason"]), ("closed", "target"))
        self.assertAlmostEqual(t["pnl_r"], 3.0, places=2)
        # +1R then back to the entry: closed at breakeven
        risk = 2 * t["extra"]["atr"]
        back = [(104.5, 104.5 + risk * 1.2, 104.4, 104.5 + risk * 1.1), (105, 105, 104.0, 104.2)]
        t2 = trend.simulate_squeeze(bars_with(after=back), params(target_r=None), "TESTM", dict(CTX))[0]
        self.assertEqual(t2["exit_reason"], "breakeven_stop")
        self.assertAlmostEqual(t2["pnl_r"], 0.0, places=2)
        # mirror: a break below the channel is a short
        down = [{**b, "open": 200 - b["open"], "close": 200 - b["close"], "high": 200 - b["low"],
                 "low": 200 - b["high"]} for b in bars_with(after=[(104.5, 105.0, 104.0, 104.8)])]
        self.assertEqual(trend.simulate_squeeze(down, params(), "TESTM", dict(CTX))[0]["direction"], "short")

    def test_time_stop_after_max_hold(self):
        flat = [(104.6, 105.2, 104.3, 104.8)] * 20
        t = trend.simulate_squeeze(bars_with(after=flat), params(target_r=None, trail_days=30, max_hold_days=5),
                                   "TESTM", dict(CTX))[0]
        self.assertEqual(t["exit_reason"], "time_stop")
        self.assertEqual(t["exit_date"], bars_with(after=flat)[-20 + 5]["ts"][:10])   # next open after 5 sessions

    def test_state_and_entry_alert(self):
        bars = bars_with()
        st = trend.squeeze_state(bars, params())
        self.assertEqual(st["signal"], "long")
        p = params(instruments=["TESTM"])
        d = alerts.squeeze_decisions(p, lambda s: bars, {})
        self.assertEqual([(x["symbol"], x["want"]) for x in d], [("TESTM", "long")])
        self.assertIn("20-day high", d[0]["signal_text"])
        self.assertEqual(alerts.squeeze_decisions(p, lambda s: bars, {"TESTM": "long"}), [])
        self.assertIs(alerts.decisions_for("donchian_squeeze", p), alerts.squeeze_decisions)


class RegisteredTests(unittest.TestCase):
    def test_registered_research_book_on_the_five_minis(self):
        from backend.research.registry import _entries
        self.assertIn("donchian_squeeze", _entries())
        p = rcfg.strategy("donchian_squeeze")
        self.assertEqual(p["instruments"], ["GOLDM", "SILVERM", "CRUDEOILM", "NATGASMINI", "ZINCMINI"])
        self.assertTrue(p["alerts"]["enabled"])          # live since 30 Dec 2026
        self.assertIn("squeeze_pct", trend.GRID_KEYS["donchian_squeeze"])


if __name__ == "__main__":
    unittest.main()
