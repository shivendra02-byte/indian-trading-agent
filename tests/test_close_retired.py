"""Retired books close their trades (asked 11 Dec 2026: "close everything which is retired")."""

from __future__ import annotations

import json
import unittest
from datetime import date, datetime

from tests._support import IsolatedStateTestCase


def _rec(segment, setup, symbol, status, **extra_fields):
    from backend.journal.store import add_records, list_records, update_record
    add_records([{"segment": segment, "symbol": symbol, "instrument_token": 1, "exchange": "NSE",
                  "signal_date": "2026-12-01", "signal_ts": "2026-12-01T15:30:00", "setup": setup,
                  "direction": "long", "regime": "STRONG_UP", "score": 70, "decision": "approved",
                  "entry": 100.0, "stop": 95.0, "target": 115.0, "rr": 3.0, "atr": 2.0,
                  "entry_date": "2026-12-02", "fill_until": "2026-12-02T15:30:00", "time_stop_date": "2027-01-29",
                  "extra": {"value_per_point": 1}}])
    rec = [r for r in list_records("symbol = ?", (symbol,))][0]
    update_record(rec["id"], {"track_status": status, **extra_fields})
    return rec["id"]


class JournalTests(IsolatedStateTestCase, unittest.TestCase):
    def test_retired_books_close_and_live_ones_stay(self):
        from backend.journal.store import get_record
        from backend.retire import close_retired_journal, retired_books
        segments, setups = retired_books()
        self.assertIn("vcp", segments)
        self.assertIn(("stock_futures", "nr7"), setups)
        self.assertIn(("stock_futures", "pullback_wide"), setups)        # 18 Dec 2026: off stock futures only
        for pair in (("mcx", "pullback_wide"), ("index_futures", "range_reversal"), ("mcx", "mcx_trend"),
                     ("index_futures", "trend_pullback")):               # 29 Dec 2026: switched off everywhere
            self.assertIn(pair, setups)
        self.assertNotIn(("mcx", "breakout"), setups)
        vcp_open = _rec("vcp", "vcp", "AAA", "open", fill_price=100.0,
                        extra={"value_per_point": 1, "stop_now": {"last_close": 103.0}})
        vcp_wait = _rec("vcp", "vcp", "BBB", "pending")
        nr7 = _rec("stock_futures", "nr7", "CCC", "open", fill_price=100.0,
                   extra={"value_per_point": 1, "stop_now": {"last_close": 98.0}})
        live = _rec("winner_dip", "winner_dip", "DDD", "open", fill_price=100.0)
        out = close_retired_journal(datetime(2026, 12, 11, 12, 0))
        self.assertEqual(out, {"closed": 2, "cancelled": 1})
        a = get_record(vcp_open)
        self.assertEqual((a["track_status"], a["exit_reason"], a["exit_price"]), ("closed", "retired", 103.0))
        self.assertAlmostEqual(a["pnl_r"], 0.6)
        self.assertEqual(get_record(vcp_wait)["track_status"], "no_fill")
        self.assertAlmostEqual(get_record(nr7)["pnl_r"], -0.4)
        self.assertEqual(get_record(live)["track_status"], "open")
        self.assertEqual(close_retired_journal(), {"closed": 0, "cancelled": 0})       # once only


class ResearchTests(IsolatedStateTestCase, unittest.TestCase):
    def test_retired_research_trades_close(self):
        from backend.db import get_db
        from backend.research import config as rcfg
        from backend.research.journal import ensure_tables, list_trades, sync
        from backend.retire import close_retired_research
        rcfg.set_override(None)
        ensure_tables()
        base = {"direction": "long", "entry_date": "2026-12-02", "entry_price": 100.0, "stop": 95.0,
                "status": "open", "pnl_r": 0.4, "extra": {"last_close": 102.0}}
        sync("htf_pullback", [{**base, "symbol": "INFY"}], "2026-11-27")
        sync("tsmom_metals", [{**base, "symbol": "GOLDM"}], "2026-11-27")
        self.assertEqual(close_retired_research(date(2026, 12, 11)), {"closed": 1})
        infy = list_trades("htf_pullback")[0]
        self.assertEqual((infy["status"], infy["exit_reason"], infy["exit_price"], infy["exit_date"]),
                         ("closed", "retired", 102.0, "2026-12-11"))
        self.assertEqual(list_trades("tsmom_metals")[0]["status"], "open")
        with get_db() as conn:
            extra = json.loads(conn.execute("SELECT extra FROM research_trades WHERE symbol='INFY'").fetchone()[0])
        self.assertEqual(extra["retired_on"], "2026-12-11")


if __name__ == "__main__":
    unittest.main()
