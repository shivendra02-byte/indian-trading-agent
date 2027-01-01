"""Trade, option-spread and research journals in one Excel file (23 Dec 2026)."""

import json
import os
import re
import unittest
import zipfile
from datetime import datetime
from xml.etree import ElementTree

from tests._support import IsolatedStateTestCase


NS = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def read(path):
    """{sheet name: (header, rows as dicts, has filter)}; parsing fails if the XML isn't valid."""
    out = {}
    with zipfile.ZipFile(path) as z:
        names = [s.get("name") for s in ElementTree.fromstring(z.read("xl/workbook.xml")).iter(NS + "sheet")]
        for i, name in enumerate(names, 1):
            root = ElementTree.fromstring(z.read(f"xl/worksheets/sheet{i}.xml"))
            grid = []
            for row in root.iter(NS + "row"):
                cells = {}
                for c in row.iter(NS + "c"):
                    col = re.match("[A-Z]+", c.get("r")).group()
                    num = c.find(NS + "v")
                    cells[col] = float(num.text) if num is not None else c.find(f"{NS}is/{NS}t").text
                grid.append(cells)
            header, rows = grid[0], grid[1:]
            out[name] = (list(header.values()), [{h: r.get(c) for c, h in header.items()} for r in rows],
                         root.find(NS + "autoFilter") is not None)
    return out


class JournalExportTests(IsolatedStateTestCase, unittest.TestCase):
    def trade(self, conn, **kw):
        row = {"segment": "winner_dip", "symbol": "ABDL", "instrument_token": 1, "exchange": "NSE",
               "signal_date": "2026-12-22", "signal_ts": "2026-12-22T15:30:00", "setup": "winner_dip",
               "direction": "long", "decision": "approved", "entry": 100.0, "stop": 95.0, "target": 112.5,
               "entry_date": "2026-12-23", "fill_until": "x", "time_stop_date": "x", "track_status": "closed",
               "exit_reason": "target", "pnl_r": 2.0, "pnl_rupees": 900.0, **kw}
        conn.execute(f"INSERT INTO trade_journal ({', '.join(row)}) VALUES ({', '.join('?' * len(row))})",
                     tuple(row.values()))

    def fill(self):
        from backend.db import get_db
        from backend.journal.store import ensure_journal_table
        from backend.options import spread_v2, spreads
        from backend.research import journal
        ensure_journal_table()
        spreads.ensure_table()
        spread_v2.ensure_table()
        journal.ensure_tables()
        leg = json.dumps([{"side": "short", "strike": 26000, "type": "PE", "price": 40.5}])
        with get_db() as conn:
            self.trade(conn, panel=json.dumps({"confidence": 71, "reasons": ["a \x07 <b> & c", "z" * 40_000]}))
            self.trade(conn, symbol="TITAN", exit_reason="retired", pnl_r=-1.0)
            # one order, two setups: two rows, counted once
            for setup in ("pullback", "breakout"):
                self.trade(conn, segment="stock_futures", symbol="RADICO", setup=setup, decision="soft_rejected",
                           pnl_r=-1.0, pnl_rupees=-500.0)
            for i in range(250):
                conn.execute("INSERT INTO option_spreads (symbol, signal_date, expiry, strategy, legs, decision, status, "
                             "pnl_r, pnl_inr) VALUES ('NIFTY', ?, 'e', 'bull_put', ?, 'approved', 'closed', 0.5, 100)",
                             (f"d{i}", leg))
            conn.execute("INSERT INTO option_spreads_shadow (book, variant, symbol, signal_date, signal_ts, expiry, "
                         "strategy, legs, status, pnl_r, extra) VALUES ('mr_a', 'mr_a', 'NIFTY', 'd', 't', 'e', "
                         "'bear_call', ?, 'closed', -1.0, ?)", (leg, json.dumps({"cost_points": 3.2})))
        journal.sync("trend_ewma", [{"symbol": "GOLDM", "direction": "long", "entry_date": "2026-12-20",
                                     "entry_price": 1.0, "exit_date": "2026-12-22", "status": "closed", "pnl_r": 0.5,
                                     "exit_reason": "stop"}], since="2026-11-27")
        journal.sync("pairs_stocks", [{"symbol": "A/B", "entry_date": "2026-12-01", "status": "open", "pnl_r": 0.1}],
                     since="2026-11-27")

    def rows(self, wb, name):
        return wb[name][1]

    def test_every_journal_is_in_the_file(self):
        from backend.journal.export_file import write_journals
        self.fill()
        old = write_journals(datetime(2026, 12, 23, 21, 0))
        path = write_journals(datetime(2026, 12, 23, 21, 5))
        self.assertFalse(os.path.exists(old))
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        wb = read(path)
        self.assertEqual(list(wb), ["Summary", "Trade journal", "Option spreads", "Shadow spreads",
                                         "Research journal", "Strategy from Books", "Score 80+ check", "Notes"])
        self.assertTrue(wb["Trade journal"][2])
        trades = self.rows(wb, "Trade journal")
        self.assertEqual(len(trades), 4)
        abdl = next(t for t in trades if t["Symbol"] == "ABDL")
        self.assertEqual((abdl["R before charges"], abdl["Live or research"], abdl["Told to you"], abdl["AI confidence"]),
                         (2, "live", "yes", 71))
        self.assertIn("<b> & c", abdl["AI reasons"])
        self.assertLessEqual(len(abdl["AI reasons"]), 32_767)
        spreads = self.rows(wb, "Option spreads")
        self.assertEqual(len(spreads), 250)           # the pages' 200-row limit does not apply
        self.assertEqual(spreads[0]["Legs"], "Sell 26000 PE @ 40.5")
        self.assertEqual(self.rows(wb, "Shadow spreads")[0]["Costs (points)"], 3.2)
        books = {r["Symbol"]: (r["Book"], r["₹ at 1% risk"]) for r in self.rows(wb, "Research journal")}
        self.assertEqual(books["GOLDM"], ("live paper", 5000))
        self.assertEqual(books["A/B"], ("research, retired", None))

        summary = self.rows(wb, "Summary")
        closed = {(r["Journal"], r["Strategy"]): r["Closed"] for r in summary}
        self.assertEqual(sum(n for (j, _), n in closed.items() if j == "Trade journal"), 2)   # retired out, order once
        self.assertEqual(closed[("Option spreads", "bull_put")], 250)

    def test_empty_journals_and_route(self):
        from backend.routers.journal import journals_file, router
        self.assertIn("/api/journal/export/file", [r.path for r in router.routes])
        res = journals_file()
        self.assertTrue(os.path.basename(res.path).startswith("journals-"))
        header, rows, _ = read(res.path)["Trade journal"]
        self.assertIn("Symbol", header)
        self.assertEqual(rows, [])


if __name__ == "__main__":
    unittest.main()
