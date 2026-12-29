"""Closed trades behind the Trade History page (27 Dec 2026)."""

import json
import unittest

from backend import my_trades, system_performance, trade_history as th
from backend.db import get_db
from backend.journal.store import ensure_journal_table
from backend.momentum import book as momentum
from backend.options import spreads
from backend.research import journal as research
from tests._support import IsolatedStateTestCase


def insert(table: str, **cols) -> None:
    with get_db() as conn:
        conn.execute(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})", tuple(cols.values()))


def journal(symbol, day, pnl, *, segment="mcx", setup="sweep_range", decision="approved", at="10:15:00", **more):
    insert("trade_journal", **{
        "segment": segment, "symbol": symbol, "instrument_token": 1, "exchange": "MCX", "signal_date": day,
        "signal_ts": f"{day}T{at}", "setup": setup, "direction": "long", "decision": decision, "entry": 100, "stop": 90,
        "target": 120, "entry_date": day, "fill_until": day, "time_stop_date": day, "track_status": "closed",
        "fill_ts": f"{day}T{at}", "fill_price": 100, "exit_ts": f"{day}T14:00:00", "exit_price": 110, "exit_reason": "target",
        "pnl_r": 1, "pnl_rupees": pnl, "charges": 50, "qty": 1, **more})


class TradeHistoryTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        ensure_journal_table()
        spreads.ensure_table()
        momentum.ensure_tables()
        my_trades.ensure_table()
        research.ensure_tables()

    def test_empty(self):
        for book in th.BOOKS:
            self.assertEqual(th.history(book), {"book": book, "trades": [], "before_costs": 0})

    def test_live_book_matches_system_performance(self):
        journal("GOLDM", "2026-12-22", 9_950)
        journal("SILVERM", "2026-12-22", -4_000, decision="shortlisted")                 # never sent: not live
        insert("option_spreads", symbol="NIFTY", signal_date="2026-12-10", signal_ts="2026-12-10T11:15:00", expiry="2026-12-17",
               strategy="bull_put", legs="[]", decision="approved", status="closed", exit_date="2026-12-15", pnl_r=.5, pnl_inr=2_500)
        insert("option_spreads", symbol="NIFTY", signal_date="2026-12-11", expiry="2026-12-17", strategy="bull_put", legs="[]",
               decision="rejected", status="closed", exit_date="2026-12-15", pnl_r=1, pnl_inr=9_999)
        insert("momentum_positions", symbol="TRENT", side="long", entry_ts="2026-12-14T09:15:00", entry=1, stop=1, status="closed",
               exit_ts="2026-12-18T15:15:00", pnl_r=-1, pnl_inr=-5_000)
        research.sync("trend_ewma", [{"symbol": "GOLDM", "direction": "long", "entry_date": "2026-12-01", "entry_price": 1, "stop": 0,
                                      "exit_date": "2026-12-21", "exit_price": 2, "status": "closed", "pnl_r": 1.5}], "2026-01-01")
        out = th.history("live")
        rows = {r["key"][0]: r for r in out["trades"]}
        self.assertEqual(sorted(rows), ["j", "m", "s", "t"])
        self.assertEqual(round(sum(r["pnl"] for r in out["trades"])), system_performance.performance()["books"][0]["pnl"])
        self.assertEqual({r["book"] for r in out["trades"]}, {b["label"] for b in system_performance.performance()["books"]} - {"All live strategies"})
        self.assertEqual((rows["s"]["dte"], rows["s"]["option"], rows["s"]["entry"]), (7, "spread", "2026-12-10T11:15:00"))
        self.assertEqual((rows["j"]["charges"], rows["j"]["after_costs"], rows["m"]["after_costs"], rows["t"]["after_costs"]), (50, True, False, True))
        self.assertEqual(out["before_costs"], 2)
        self.assertEqual([r["exit"] for r in out["trades"]], sorted(r["exit"] for r in out["trades"]))

    def test_shadow_book_counts_one_signal_once_and_reads_the_option(self):
        extra = json.dumps({"option_type": "PE", "expiry": "2026-12-29"})
        journal("NIFTY", "2026-12-23", -1_200, segment="nifty_options", setup="opt_pb_a", decision="shortlisted", extra=extra)
        journal("NIFTY", "2026-12-23", -1_200, segment="nifty_options", setup="opt_pb_b", decision="shortlisted", extra=extra)
        journal("GOLDM", "2026-12-23", 3_000)                                             # live setup, not shadow
        rows = th.history("shadow")["trades"]
        self.assertEqual([(r["symbol"], r["option"], r["dte"], r["pnl"]) for r in rows], [("NIFTY", "PE", 6, -1_200)])

    def test_my_trades_use_my_exit(self):
        insert("my_trades", symbol="NIFTY", exchange="NFO", contract="NIFTY26DECFUT", instrument_token=1, direction="long", lots=1,
               entry_price=1, entry_time="2026-12-21 10:00:00", initial_stop=0, interval="60minute", atr_period=14, breakeven_at_r=1,
               breakeven_lock_r=0, trail_start_r=1, trail_atr=1.5, status="closed", exit_price=2, exit_time="2026-12-22 12:00:00",
               realised_r=1, realised_pnl=6_500)
        cash = dict(segment="winner_dip", setup="winner_dip", exchange="NSE", user_action="taken", user_fill_price=100)
        journal("INFY", "2026-12-22", 1, qty=10, user_exit_price=105, **cash)
        journal("TCS", "2026-12-22", 1, qty=10, **cash)                                  # no exit price from you yet
        rows = th.history("mine")["trades"]
        self.assertEqual([(r["symbol"], r["pnl"], r["entry"]) for r in rows],
                         [("NIFTY", 6_500, "2026-12-21T10:00:00"), ("INFY", 50, "2026-12-22T10:15:00")])


if __name__ == "__main__":
    unittest.main()
