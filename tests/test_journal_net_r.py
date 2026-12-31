"""R after charges in the trade journal, and the duplicate rule keeps the trade you were told about (31 Dec 2026)."""

import json
import unittest

from backend.journal.dedupe import dedupe_same_trade
from backend.journal.net import after_charges, net_r
from tests._support import IsolatedStateTestCase


def rec(**kw):
    return {"segment": "stock_futures", "setup": "sweep_range", "symbol": "PGEL", "direction": "long", "entry": 535.2,
            "stop": 527.35, "fill_price": 535.2, "pnl_r": -1.0, "qty": 1, "charges": 329.66, "extra": {"value_per_point": 950}, **kw}


class NetRTests(unittest.TestCase):
    def test_r_and_rupees_agree(self):
        r = rec()
        risked = 950 * (535.2 - 527.35)
        rupees = -risked - 329.66
        self.assertAlmostEqual(net_r(r), rupees / risked, places=3)
        self.assertEqual(r["pnl_r"], -1.0)                       # the record itself is untouched

    def test_a_small_winner_can_be_a_loss_after_charges(self):
        self.assertLess(net_r(rec(pnl_r=0.017)), 0)

    def test_shares_use_the_quantity_alone(self):
        r = rec(segment="winner_dip", entry=100.0, fill_price=100.0, stop=95.0, qty=200, charges=100.0, pnl_r=0.0, extra={})
        self.assertEqual(net_r(r), -0.1)

    def test_the_actual_fill_sets_the_risk(self):
        r = rec(segment="winner_dip", entry=100.0, fill_price=98.0, stop=95.0, qty=100, charges=30.0, pnl_r=1.0, extra={})
        self.assertEqual(net_r(r), 0.9)

    def test_real_premium_option_buying_is_already_after_charges(self):
        r = rec(segment="nifty_options", pnl_r=-1.114, extra={"premium": {"entry": 100}, "value_per_point": 65})
        self.assertEqual(net_r(r), -1.114)

    def test_no_size_or_charges_uses_the_estimate(self):
        for kw in ({"qty": 0, "charges": 0.0}, {"qty": None, "charges": None}):
            out = net_r(rec(pnl_r=1.0, **kw))                    # 4 bps a side over a 1.47% stop
            self.assertAlmostEqual(out, 1.0 - 0.0008 * 535.2 / 7.85, places=2)

    def test_open_trades_have_none(self):
        self.assertIsNone(net_r(rec(pnl_r=None)))
        self.assertEqual(after_charges([rec(pnl_r=None)])[0]["pnl_r"], None)


class DuplicateTests(unittest.TestCase):
    def pair(self, first, second):
        base = {"segment": "mcx", "symbol": "CRUDEOILM", "signal_ts": "2026-12-11T13:00:00", "direction": "short",
                "entry": 7190.0, "stop": 7411.52, "target": 6525.43}
        return dedupe_same_trade([{**base, "id": 1, **first}, {**base, "id": 2, **second}])

    def test_the_alerted_twin_is_kept(self):
        out = self.pair({"decision": "soft_rejected"}, {"decision": "soft_rejected", "panel": {"alert": "sent"}})
        self.assertEqual([r["id"] for r in out], [2])
        out = self.pair({"decision": "shortlisted", "panel": {}}, {"decision": "soft_rejected", "panel": {"alert": "sent"}})
        self.assertEqual([r["id"] for r in out], [2])

    def test_without_an_alert_the_decision_still_ranks(self):
        out = self.pair({"decision": "soft_rejected"}, {"decision": "rejected_panel", "panel": None})
        self.assertEqual([r["id"] for r in out], [2])
        out = self.pair({"decision": "soft_rejected"}, {"decision": "soft_rejected"})
        self.assertEqual([r["id"] for r in out], [1])


class ReadersTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.db import get_db
        from backend.journal.store import ensure_journal_table
        ensure_journal_table()
        with get_db() as conn:
            for setup, panel in (("breakout", None), ("breakout_10", json.dumps({"alert": "sent"}))):
                row = {"segment": "mcx", "symbol": "CRUDEOILM", "instrument_token": 1, "exchange": "MCX",
                       "signal_date": "2026-12-11", "signal_ts": "2026-12-11T13:00:00", "setup": setup, "direction": "short",
                       "decision": "soft_rejected", "entry": 100.0, "stop": 110.0, "target": 70.0, "entry_date": "2026-12-11",
                       "fill_until": "x", "time_stop_date": "x", "track_status": "closed", "fill_price": 100.0,
                       "exit_ts": "2026-12-15T23:00:00", "exit_price": 91.0, "exit_reason": "time_stop", "pnl_r": 0.9,
                       "pnl_rupees": 850.0, "charges": 50.0, "qty": 10, "extra": json.dumps({"value_per_point": 10}), "panel": panel}
                conn.execute(f"INSERT INTO trade_journal ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})", tuple(row.values()))

    def test_export_page_and_report(self):
        from backend.journal.export_file import journal_sheets
        from backend.journal.learning import report
        from backend.routers.journal import journal
        sheets = dict(journal_sheets())
        head, *rows = sheets["Trade journal"]
        self.assertEqual([(r[head.index("R after charges")], r[head.index("R before charges")]) for r in rows], [(0.85, 0.9)] * 2)
        head, *rows = sheets["Summary"]
        self.assertEqual([(r[head.index("Told to you")], r[head.index("Closed")], r[head.index("Total R")], r[head.index("₹")])
                          for r in rows], [(True, 1, 0.85, 850.0)])
        got = journal(segment=None, decision=None, status=None, book="all", date_from=None, date_to=None, limit=10)["records"]
        self.assertEqual({(r["net_r"], r["pnl_r"]) for r in got}, {(0.85, 0.9)})
        rep = report()
        self.assertEqual((rep["overall"]["avg_r"], rep["trailing_vs_fixed"]["fixed"]["avg_r"]), (0.85, 0.9))


if __name__ == "__main__":
    unittest.main()
