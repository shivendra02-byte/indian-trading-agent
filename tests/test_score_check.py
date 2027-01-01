"""Alerted trades at 80+ against the rest (1 Jan 2027, read-only)."""

import unittest

from backend.backtest.batch import score_parts
from backend.journal import score_check as chk

X = {"from": "2027-01-04", "high": 80, "trades": 6, "min_side": 2}


def row(i, score, r, **kw):
    return {"id": i, "segment": "stock_futures", "symbol": f"S{i}", "signal_date": "2027-01-05", "signal_ts": f"2027-01-05T{i:04d}",
            "direction": "long", "entry": 1.0, "stop": 0.9, "target": 1.2, "told": True, "track_status": "closed", "exit_reason": "stop",
            "exit_ts": f"2027-02-{i + 1:02d}", "score": score, "net_r": r, **kw}


class CheckTests(unittest.TestCase):
    def test_only_new_alerted_closed_trades_count(self):
        keep = row(1, 85, 1.0)
        rows = [keep, {**keep, "id": 9, "setup": "twin"}, row(2, 85, 1.0, signal_date="2026-12-31"), row(3, 85, 1.0, told=False),
                row(4, 85, 1.0, track_status="open"), row(5, 85, 1.0, exit_reason="retired"), row(6, 85, 1.0, exit_reason="book retired"),
                row(7, 85, None)]
        self.assertEqual([r["id"] for r in chk.counted(rows, X)], [1])

    def test_waits_for_enough_trades_on_each_side(self):
        got = chk.check([row(i, 85, 1.0) for i in range(8)] + [row(8, 70, -1.0)], X)
        self.assertEqual((got["status"], got["judged"]), ("waiting", False))
        self.assertIn("8 at 80 or more and 1 below", got["reason"])

    def test_judged_once(self):
        first = [row(i, 85 if i % 2 else 70, 0.5 if i % 2 else -0.5) for i in range(6)]
        later = [row(i, 85, -1.0) for i in range(6, 20)]
        got = chk.check(later + first, X)
        self.assertEqual((got["status"], got["counted"], got["later"]), ("passed", 6, 14))
        self.assertEqual((got["high"]["avg_r"], got["low"]["avg_r"]), (0.5, -0.5))

    def test_better_but_losing_fails(self):
        got = chk.check([row(i, 80 if i % 2 else 79.9, -0.1 if i % 2 else -0.5) for i in range(6)], X)
        self.assertEqual(got["status"], "failed")
        self.assertEqual(got["reason"], "trades at 80 or more made no money after charges.")

    def test_sheet_and_settings(self):
        self.assertEqual(chk.settings(), {"from": "2027-01-04", "high": 80, "trades": 30, "min_side": 10})
        rows = chk.sheet([])
        self.assertEqual((rows[1][:2], rows[3]), (["80 or more", 0], ["Result", "waiting"]))

    def test_score_parts_as_text(self):
        self.assertEqual(score_parts({"level": 25.0, "sweep_volume": 15.5, "relative_strength": None}), "level 25.0, sweep volume 15.5")
        self.assertIsNone(score_parts(None))


if __name__ == "__main__":
    unittest.main()
