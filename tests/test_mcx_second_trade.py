"""Half-size second MCX trade before breakeven + momentum live at half risk (10 Dec 2026)."""

from tests._support import LineUpBeforeDec21
import unittest

from backend.decision.config import available_rule_sets, get_config, use_config
from backend.signals import selection


def row(sym="GOLDM", seg="mcx", **kw):
    return {"symbol": sym, "segment": seg, "stages": [], **kw}


class SecondTradeTests(LineUpBeforeDec21, unittest.TestCase):
    def test_live_switches(self):
        self.assertEqual(selection.second_trade("mcx"), {"enabled": True, "size_mult": 0.5})
        self.assertIsNone(selection.second_trade("stock_futures"))
        self.assertFalse(get_config().global_.is_shadow("momentum"))

    def test_one_open_trade_allows_a_half_size_second(self):
        r = row(second_trade_lots=1)
        out = selection.choose_shortlist([r], 2, lambda x: x["segment"], busy={("mcx", "GOLDM"): 1})
        self.assertEqual(out, [r])
        self.assertTrue(r["second_trade"])

    def test_under_one_lot_at_half_size_stays_skipped(self):
        r = row(second_trade_lots=0)
        out = selection.choose_shortlist([r], 2, lambda x: x["segment"], busy={("mcx", "GOLDM"): 1})
        self.assertEqual(out, [])
        self.assertIn("under one lot", r["selection_skip"])

    def test_two_open_trades_block(self):
        r = row(second_trade_lots=2)
        out = selection.choose_shortlist([r], 2, lambda x: x["segment"], busy={("mcx", "GOLDM"): 2})
        self.assertEqual(out, [])
        self.assertIn("already in a trade", r["selection_skip"])

    def test_only_one_second_per_scan(self):
        a, b = row(second_trade_lots=1), row(second_trade_lots=1)
        out = selection.choose_shortlist([a, b], 3, lambda x: x["segment"], busy={("mcx", "GOLDM"): 1})
        self.assertEqual(out, [a])

    def test_plain_set_busy_still_blocks(self):
        r = row(second_trade_lots=1)
        out = selection.choose_shortlist([r], 2, lambda x: x["segment"], busy={("mcx", "GOLDM")})
        self.assertEqual(out, [r])   # a set counts as one open trade

    def test_other_books_unchanged(self):
        r = row(sym="RELIANCE", seg="stock_futures", second_trade_lots=3)
        out = selection.choose_shortlist([r], 2, lambda x: x["segment"], busy={("stock_futures", "RELIANCE"): 1})
        self.assertEqual(out, [])
        self.assertNotIn("half size", r["selection_skip"])

    def test_baseline_rule_set(self):
        with use_config(available_rule_sets()["mcx_no_second_trade"]):
            self.assertIsNone(selection.second_trade("mcx"))


if __name__ == "__main__":
    unittest.main()
