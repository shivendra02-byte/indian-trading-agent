"""Where the live strategies' trades stop (30 Dec 2026): right counts, every live strategy covered, nothing written."""

import hashlib
import sqlite3
import unittest
from datetime import date, datetime
from pathlib import Path

from backend import live_funnel as lf
from tests._support import IsolatedStateTestCase
from tests.test_regime_lab import wave
from tests.test_signals import make_bars, trading_days, uptrend

END = date(2026, 12, 18)
SWEEP = "liquidity sweep, range (shadow)"


class TextTests(unittest.TestCase):
    def test_parts_splits_setups_not_reasons(self):
        text = (f"long {SWEEP}: own regime UNSTABLE: range fades only in SIDEWAYS; short breakdown: volume 1.1x < 1.5x; no room for 2R; "
                "short 10-bar breakdown: too far")
        got = lf.parts(text)
        self.assertEqual([a for a, _ in got], [SWEEP, "breakdown", "10-bar breakdown"])
        self.assertEqual(got[1][1], "volume 1.1x < 1.5x; no room for 2R")
        self.assertEqual(lf.parts("US inventory report window"), [(None, "US inventory report window")])
        self.assertFalse(lf.LABELS["breakout"]("10-bar breakdown"))
        self.assertFalse(lf.LABELS["sweep_range"]("liquidity sweep, trend (shadow)"))

    def test_kinds(self):
        for text, want in (("1 lot risks ₹18,500, more than the per-trade limit (₹10,000)", "one lot is too big"),
                           ("own regime UNSTABLE: range fades only in SIDEWAYS", "market regime"), ("sweep bar volume 1.1x (need 1.5x)", "volume"),
                           ("stop only 0.40% away (minimum 1%)", "stop or target"), ("US inventory report window", "news or US data"),
                           ("only 0.05 ATR under the swing low 101.00 (minimum 0.1)", "no pattern")):
            self.assertEqual(lf.kind(text), want, text)

    def test_every_live_strategy_has_a_section(self):
        from backend.groups import STRATEGIES, is_live
        names = " ".join(n for n, _ in lf.SECTIONS).lower()
        for key, name, source, ref, *_ in STRATEGIES:
            if is_live(source, ref):
                word = {"breakout": "20-bar breakout", "breakout_tight": "tight breakout", "sweep": "liquidity sweep"}.get(key, name.lower())
                self.assertIn(word, names, key)


class ReportTests(IsolatedStateTestCase, unittest.TestCase):
    def seed(self):
        from backend.books import journal as bj
        from backend.journal.store import ensure_journal_table
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.cash_universe import ensure_tables as universe_tables
        from backend.marketdata.candles import save_candles
        from backend.options import spreads, store
        from backend.research import intraday, journal as rj
        from backend.signals.cash_swing import ensure_scan_tables
        for fn in (ensure_marketdata_tables, ensure_scan_tables, ensure_journal_table, spreads.ensure_table, store.ensure_option_tables, universe_tables,
                   bj.ensure_tables, rj.ensure_tables, intraday.ensure_table):
            fn()
        spreads._log_scan(datetime(2026, 12, 15, 11, 16), False, {"NIFTY": "4H check: close not above EMA20", "SENSEX": "bull_put shortlisted (pullback)"},
                          {"SENSEX": {"signal": {"signal_ts": "x"}, "regime": "STRONG_UP"}})
        n = 420
        daily = make_bars(uptrend(n), end=END)
        with self.db.get_db() as conn:
            for tok, name in ((11, "GOLDM"), (12, "SILVERM"), (13, "CRUDEOILM"), (14, "NATGASMINI"), (15, "ZINCMINI")):
                conn.execute("INSERT INTO instruments VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                             (tok, "MCX", "MCX-FUT", f"{name}27FEBFUT", name, "FUT", "2027-02-26", 0, 1, 1, END.isoformat()))
            for tok, name in ((1, "NIFTY 50"), (2, "RELIANCE")):
                conn.execute("INSERT INTO instruments VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                             (tok, "NSE", "INDICES" if tok == 1 else "NSE", name, name, "EQ", None, 0, 1, 0.05, END.isoformat()))
            conn.execute("INSERT INTO instruments VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                         (3, "NFO", "NFO-FUT", "RELIANCE27JANFUT", "RELIANCE", "FUT", "2027-01-28", 0, 500, 0.05, END.isoformat()))
            for i, seg in enumerate(("fno_1h", "mcx_1h"), 1):
                conn.execute("INSERT INTO scan_runs (id, segment, signal_date, started_at, status) VALUES (?,?,?,?,?)",
                             (i, seg, "2026-12-15", "2026-12-15T11:17:00", "ok"))

            def cand(run, seg, sym, setup, valid, why):
                conn.execute("INSERT INTO scan_candidates (run_id, segment, signal_date, symbol, setup, valid, shortlisted, reject_reason) VALUES (?,?,?,?,?,?,?,?)",
                             (run, seg, "2026-12-15", sym, setup, valid, valid, why))
            cand(1, "fno_1h", "RELIANCE", None, 0, f"long {SWEEP}: 1 lot risks ₹18,500, more than the per-trade limit (₹10,000); short breakdown: volume low")
            cand(1, "fno_1h", "TCS", "sweep_range", 1, None)
            cand(1, "fno_1h", "NIFTY", None, 0, "long breakout: volume 1.1x < 1.5x")
            cand(2, "mcx_1h", "CRUDEOILM", None, 0, "US inventory report window")
            cand(2, "mcx_1h", "GOLDM", "breakout", 0, "breakout long not allowed in UNSTABLE")
        for tok, bars in ((1, make_bars(wave(n), end=END)), (2, daily), *((t, daily) for t in range(11, 16))):
            save_candles(tok, "day", [{**b, "date": b["ts"]} for b in bars])
        hours = [{"date": f"{d}T{h:02d}:00:00", "open": 100 + i, "high": 101 + i, "low": 99 + i, "close": 100.5 + i, "volume": 5}
                 for i, d in enumerate(trading_days(END, 60)) for h in range(9, 23)]
        for t in range(11, 16):
            save_candles(t, "60minute", hours)

    def test_report_covers_everything_and_writes_nothing(self):
        self.seed()
        path = Path(self.db.get_db_path())
        before = hashlib.sha256(path.read_bytes()).hexdigest()
        text = lf.report(10, END)
        self.assertEqual(hashlib.sha256(path.read_bytes()).hexdigest(), before)
        self.assertIs(self.db.sqlite3, sqlite3)                        # normal connections are back
        self.assertNotIn("could not be read", text)
        part = {p.split(" ==")[0]: p for p in text.split("\n== ")[1:]}
        self.assertEqual(len(part), len(lf.SECTIONS))
        self.assertIn("passed every rule 1, shortlisted 1", part["Liquidity sweep, stock futures"])
        self.assertIn("one lot is too big 1 (100%)", part["Liquidity sweep, stock futures"])
        self.assertIn("₹18,500", part["Liquidity sweep, stock futures"])
        self.assertIn("US inventory report window", part["Liquidity sweep, MCX"])
        self.assertIn("market regime 1 (100%)", part["20-bar breakout, MCX"])
        self.assertIn("volume 1 (100%)", part["20-bar breakout, index futures"])
        self.assertIn("chart signal in 1", part["Option spreads"])
        for name in ("EWMA trend, buys only", "Donchian 20/10-day, buys"):   # a steady rise: held, or a buy signal
            self.assertRegex(part[name], r"already in a trade|long signal")

    def test_connections_refuse_writes(self):
        self.seed()
        with lf.read_only(), self.assertRaises(sqlite3.OperationalError), self.db.get_db() as conn:
            conn.execute("DELETE FROM candles")

    def test_an_empty_database_says_so(self):
        text = lf.report(5, END)
        self.assertIn("no scans stored", text)


if __name__ == "__main__":
    unittest.main()
