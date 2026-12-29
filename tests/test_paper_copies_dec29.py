"""29 Dec 2026: three paper copies added; dip in a winner and the original breakout strategy switched off."""

from __future__ import annotations

import unittest
from unittest import mock

from tests._support import IsolatedStateTestCase


class CopyTests(unittest.TestCase):
    def test_trend_copies_change_one_thing(self):
        from backend.research import config as rcfg
        from backend.research.exposure import comparison_copies
        from backend.research.live_book import LABELS, live_from
        from backend.research.registry import all_entries
        for key, base, change in (
                ("ewma_base_metals", "trend_ewma",
                 {"instruments": ["GOLDM", "SILVERM", "CRUDEOILM", "NATGASMINI", "ZINCMINI", "COPPER"]}),
                ("tsmom_metals_stop3", "tsmom_metals", {"stop_atr": 3.0})):
            copy, live = rcfg.strategy(key), rcfg.strategy(base)
            own = {"label", "model", "compare_to", "alerts", "live"}
            diff = {k: copy.get(k) for k in (set(copy) | set(live)) - own if copy.get(k) != live.get(k)}
            self.assertEqual(diff, change, key)
            self.assertEqual(copy["compare_to"], base)
            self.assertFalse(copy["alerts"]["enabled"])       # research: no alerts, not in the live totals
            self.assertIsNone(live_from(key))
            self.assertNotIn(key, LABELS)
            self.assertIn(key, comparison_copies())
            self.assertTrue(all_entries()[key]["enabled"])

    def test_the_butterfly_copy_builds_a_butterfly(self):
        from backend.books import config as bcfg
        from backend.books import journal
        seen = []

        class Data:
            def __init__(self, today):
                pass

            def days(self, symbol, start, end):
                return ["2026-12-29"]
        with mock.patch.object(journal.opt, "Data", Data), mock.patch.object(journal, "trades", return_value=[]), \
                mock.patch.object(journal, "_todo", return_value=["2026-12-29"]), mock.patch.object(journal, "state", return_value={}), \
                mock.patch.object(journal, "_each", side_effect=lambda kind, one: [one(k, bcfg.strategy(k)) for k in bcfg.keys("options")]), \
                mock.patch.object(journal.opt, "entry", side_effect=lambda key, s, day, cfg, data: (seen.append((key, cfg["key"], cfg["max_days"])), (None, "x"))[1]):
            journal._run_options()
        self.assertIn(("iron_butterfly", "iron_butterfly_3_12", 12), seen)
        self.assertIn(("iron_butterfly", "iron_butterfly", 9), seen)
        self.assertIn(("calendar_spread", "calendar_spread", 9), seen)

    def test_the_breakout_copy_outlives_the_original(self):
        from backend.books import config as bcfg
        self.assertFalse(bcfg.strategy("breakout_dip")["enabled"])
        self.assertTrue(bcfg.strategy("breakout_tight")["enabled"])
        self.assertIsNone(bcfg.strategy("breakout_tight")["off_since"])


class DipRetiredTests(IsolatedStateTestCase, unittest.TestCase):
    def test_off_everywhere(self):
        from backend.autotune import engine as auto
        from backend.backtest import batch, engine
        from backend.retire import retired_books
        from backend.signals.winner_dip import settings
        self.assertFalse(settings()["enabled"])
        self.assertIn("winner_dip", retired_books()[0])
        self.assertIn("winner_dip", engine.RETIRED_SEGMENTS)
        self.assertNotIn("winner_dip", engine.SEGMENTS)
        self.assertNotIn("winner_dip", dict(batch.JOBS))
        self.assertNotIn("winner_dip", auto.active_strategies())

    def test_trades_you_were_told_about_or_took_are_still_followed(self):
        from backend.journal.store import add_records, list_records, update_record
        from backend.retire import close_retired_journal
        base = {"segment": "winner_dip", "instrument_token": 1, "exchange": "NSE", "signal_date": "2026-12-22",
                "signal_ts": "2026-12-22T15:30:00", "setup": "winner_dip", "direction": "long", "regime": None, "score": 60,
                "factors": {}, "soft_checks": None, "reject_reason": None, "entry": 100.0, "stop": 95.0, "target": 110.0, "rr": 2.0,
                "atr": 1.0, "entry_date": "2026-12-23", "fill_until": "2026-12-23T15:30:00", "time_stop_date": "2027-01-20",
                "extra": {}, "stages": [], "rule_version": "t"}
        add_records([{**base, "symbol": s, "decision": d} for s, d in
                     (("TOLD", "approved"), ("TAKEN", "shortlisted"), ("OTHER", "shortlisted"), ("WAITS", "rejected_panel"))])
        rows = {r["symbol"]: r for r in list_records("1 = 1")}
        update_record(rows["TAKEN"]["id"], {"user_action": "taken"})
        for s in ("TOLD", "TAKEN", "OTHER"):
            update_record(rows[s]["id"], {"track_status": "open", "fill_price": 100.0})
        self.assertEqual(close_retired_journal(), {"closed": 1, "cancelled": 1})
        self.assertEqual({r["symbol"]: r["track_status"] for r in list_records("1 = 1")},
                         {"TOLD": "open", "TAKEN": "open", "OTHER": "closed", "WAITS": "no_fill"})


if __name__ == "__main__":
    unittest.main()
