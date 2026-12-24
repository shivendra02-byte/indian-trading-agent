"""14 Dec 2026, after the all-setups batch #3 (2023 – 13 Dec 2026, after costs):

* pullback wide and the RSI fades shadow on stock futures only; dip in a winner and low-vol
  momentum shadow; the trend version of the liquidity sweep retired;
* the backtest workbook records how far each trade went (MFE) and a "How far trades got" sheet;
* the weekly post-mortem leaves retired-book closes out and shows ₹ per R lost / won;
* research alerts say when another research book already holds the instrument;
* rule set mcx_one_lot_2pct for the MCX replay.
"""

from __future__ import annotations

from tests._support import LineUpBeforeDec21
import sqlite3
import unittest
from unittest import mock

from tests.test_postmortem_evidence import _row


class ShadowByBookTests(LineUpBeforeDec21, unittest.TestCase):
    def test_per_book_shadow(self):
        from backend.decision.config import get_config
        g = get_config().global_
        self.assertTrue(g.is_shadow("stock_futures", "pullback_wide"))
        self.assertFalse(g.is_shadow("index_futures", "pullback_wide"))
        self.assertFalse(g.is_shadow("mcx", "pullback_wide"))
        for setup in ("rsi14_fade", "rsi2_fade"):
            self.assertTrue(g.is_shadow("stock_futures", setup))
            self.assertFalse(g.is_shadow("mcx", setup))
        self.assertFalse(g.is_shadow("stock_futures", "breakout_10"))
        self.assertTrue(g.is_shadow("winner_dip", "winner_dip"))
        self.assertTrue(g.is_shadow("lowvol_mom", "lowvol_mom"))

    def test_demoted_books_are_not_sent_as_ideas(self):
        from backend.decision.config import get_config
        exclude = set(get_config().global_.ai_panel.shadow_ideas.exclude)
        self.assertTrue({"winner_dip", "lowvol_mom", "pullback_wide", "rsi14_fade", "rsi2_fade"} <= exclude)

    def test_lowvol_momentum_is_no_longer_approved_by_rules(self):
        from backend.journal.panel import is_rules_only
        self.assertFalse(is_rules_only("lowvol_mom", "lowvol_mom"))

    def test_journal_shadow_filter_uses_the_book(self):
        from backend.routers.journal import shadow_clause
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.execute("CREATE TABLE t (segment TEXT, setup TEXT)")
        db.executemany("INSERT INTO t VALUES (?, ?)", [("stock_futures", "pullback_wide"), ("mcx", "pullback_wide"),
                                                       ("stock_futures", "breakout"), ("winner_dip", "winner_dip")])
        for book, want in (("shadow", {("stock_futures", "pullback_wide"), ("winner_dip", "winner_dip")}),
                           ("live", {("mcx", "pullback_wide"), ("stock_futures", "breakout")})):
            cond, params = shadow_clause(book)
            got = set(db.execute(f"SELECT segment, setup FROM t WHERE {cond}", params).fetchall())
            self.assertEqual(got, want, book)

    def test_sweep_trend_retired_everywhere(self):
        from backend.decision.config import get_config
        for book in ("stock_futures", "mcx"):
            p = get_config().instruments[book].model_extra["liquidity_sweep"]
            self.assertTrue(p["enabled"])              # the range version is live, rules only (23 Dec 2026)
            self.assertEqual(p["setups"], ["sweep_range"], book)

    def test_mcx_2pct_rule_set(self):
        from backend.decision.config import available_rule_sets, experiment_index, get_config, use_config
        self.assertIn("mcx_one_lot_2pct", available_rule_sets())
        self.assertIn("mcx_one_lot_2pct", experiment_index()["archived"])
        with use_config(available_rule_sets()["mcx_one_lot_2pct"]):
            self.assertEqual(get_config().instruments["mcx"].model_extra["one_lot_max_risk_pct"], 2.0)
        self.assertEqual(get_config().instruments["mcx"].model_extra["one_lot_max_risk_pct"], 3.5)


class BacktestPathTests(unittest.TestCase):
    def test_trade_row_marks_levels_reached(self):
        from backend.backtest.batch import _trade
        row = _trade("mcx", pnl_r=-1.0, mfe_r=1.2, mae_r=1.0)
        self.assertEqual([row[c] for c in ("reached_0_5r", "reached_1r", "reached_1_5r", "reached_2r")],
                         ["yes", "yes", "no", "no"])
        self.assertIsNone(_trade("momentum", pnl_r=1.0)["reached_1r"])     # no MFE recorded

    def test_path_stats_reads_entry_or_exit(self):
        from backend.backtest.batch import path_stats
        weak_entry = [{"pnl_r": -1.0, "mfe_r": 0.1, "mae_r": 1.0}] * 20 + [{"pnl_r": 2.0, "mfe_r": 2.0, "mae_r": 0.2}] * 5
        s = path_stats(weak_entry)
        self.assertEqual((s["losers"], s["losers_never_0_5r_pct"]), (20, 100.0))
        self.assertTrue(s["reading"].startswith("entry"))
        weak_exit = [{"pnl_r": -0.1, "mfe_r": 1.1, "mae_r": 0.5}] * 20
        self.assertTrue(path_stats(weak_exit)["reading"].startswith("exit"))
        self.assertIsNone(path_stats(weak_exit[:5])["reading"])      # too few losers
        self.assertEqual(path_stats([{"pnl_r": 1.0}]), {"trades_with_mfe": 0})

    def test_workbook_has_the_sheet(self):
        from datetime import date

        from backend.backtest.batch import _trade, build_sheets
        rows = [_trade("mcx", setup="breakout", direction="short", pnl_r=-1.0, mfe_r=0.2, mae_r=1.0, shortlisted=True)]
        jobs = [{"key": "mcx", "label": "MCX", "status": "done"}]
        sheets = dict(build_sheets(jobs, rows, {}, date(2026, 1, 1), date(2026, 12, 1), None))
        self.assertIn("How far trades got", sheets)
        self.assertEqual(sheets["How far trades got"][1][:3], ["MCX", "all", 1])
        self.assertIn("mfe_r", sheets["Trades"][0])


class PostmortemTests(unittest.TestCase):
    def test_rupees_per_r(self):
        from backend.journal.postmortem import _stats
        rows = [_row(-1.0, "2026-12-01", pnl_rupees=-30000), _row(-1.0, "2026-12-02", pnl_rupees=-10000),
                _row(2.0, "2026-12-03", pnl_rupees=16000)]
        s = _stats(rows)
        self.assertEqual((s["rupees_per_r_loss"], s["rupees_per_r_win"]), (20000, 8000))

    def test_retired_closes_are_left_out(self):
        from backend.journal import postmortem
        recs = [_row(1.0, "2026-12-08", symbol="A", exit_reason="target"),
                _row(-0.8, "2026-12-09", symbol="B", exit_reason="retired", setup="vcp", segment="vcp")]
        with mock.patch.object(postmortem, "list_records", return_value=recs):
            from datetime import date
            kept = postmortem._closed_between(date(2026, 12, 7), date(2026, 12, 13))
            gone = postmortem._closed_between(date(2026, 12, 7), date(2026, 12, 13), retired=True)
        self.assertEqual([r["symbol"] for r in kept], ["A"])
        self.assertEqual([r["symbol"] for r in gone], ["B"])

    def test_prompt_and_excel_explain_it(self):
        from backend.journal import postmortem
        from backend.journal.postmortem_file import STAT_HEADER
        prompt = postmortem._prompt({"week_start": "2026-12-07"}, [])
        self.assertIn("retired_closes", prompt)
        self.assertIn("rupees_per_r_loss", prompt)
        self.assertIn("₹ per R lost", STAT_HEADER)


class AlsoHeldTests(unittest.TestCase):
    def test_names_other_books(self):
        from backend.research.alerts import also_held
        open_rows = [{"strategy": "tsmom", "symbol": "SILVERM", "direction": "short", "status": "open"},
                     {"strategy": "tsmom_metals", "symbol": "SILVERM", "direction": "short", "status": "open"},
                     {"strategy": "trend_ewma", "symbol": "GOLDM", "direction": "long", "status": "open"}]
        line = also_held("tsmom_metals", "SILVERM", open_rows)
        self.assertIn("short", line)
        self.assertNotIn("GOLD", line)
        self.assertEqual(line.count(";"), 0)              # only the other book, not its own
        self.assertIsNone(also_held("tsmom_metals", "CRUDEOILM", open_rows))

    def test_alert_carries_the_line(self):
        from backend.research import alerts
        sent = []
        trade = {"strategy": "tsmom_metals", "symbol": "SILVERM", "direction": "short", "status": "open",
                 "entry_date": "2026-12-14", "entry_price": 80000.0, "stop": 82000.0, "target": 74000.0,
                 "lots": 1, "extra": {}}
        other = [{"strategy": "tsmom", "symbol": "SILVERM", "direction": "short", "status": "open"}]
        p = {"label": "Metals momentum", "instruments": ["SILVERM"], "alerts": {"enabled": True, "from": "2026-12-11"}}
        with mock.patch.object(alerts, "_sent", return_value={}), mock.patch.object(alerts, "_record"), \
                mock.patch.object(alerts, "decisions_for", return_value=None), \
                mock.patch.object(alerts, "ensure_table"):
            alerts.notify("tsmom_metals", p, trades=[trade], ctx_for=lambda s: {"pv": 5, "contract": None},
                          send=lambda text: sent.append(text) or "sent", open_elsewhere=other)
        self.assertTrue(any("Already held in" in t for t in sent))


if __name__ == "__main__":
    unittest.main()
