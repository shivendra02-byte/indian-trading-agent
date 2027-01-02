"""Live line-up of 21 Dec 2026: EWMA trend, gold/silver momentum, option spreads, dip in a winner,
the range liquidity sweep are live (the 4H trend crossover was too, until 23 Dec 2026); everything else is tracked as shadow,
without AI review or Telegram. Auto-Tune runs the live books only."""

import unittest
from unittest import mock

from backend.decision.config import get_config


class ShadowRuleTests(unittest.TestCase):
    def test_only_the_listed_books_and_setups_are_live(self):
        g = get_config().global_
        live = [("option_spreads", None), ("stock_futures", "sweep_range"),
                ("mcx", "sweep_range"), ("mcx", "breakout")]     # breakout: 29 Dec 2026
        shadow = [("winner_dip", "winner_dip"), ("stock_futures", "pullback"), ("stock_futures", "breakout"), ("index_futures", "pullback"), ("index_futures", "breakout"),
                  ("mcx", "breakout_10"), ("mcx", "mcx_trend"), ("mcx", "expansion_breakout"), ("mcx", "rsi14_fade"),
                  ("momentum", None), ("cash_swing", "pullback"), ("sector_leaders", "sector_leaders"),
                  ("lowvol_mom", "lowvol_mom"), ("mcx", "fhm"),
                  ("stock_futures", "sweep_trend"), ("mcx", "sweep_trend")]
        for seg, setup in live:
            self.assertFalse(g.is_shadow(seg, setup), (seg, setup))
        for seg, setup in shadow:
            self.assertTrue(g.is_shadow(seg, setup), (seg, setup))

    def test_older_records_keep_their_label(self):
        g = get_config().global_
        self.assertFalse(g.is_shadow("mcx", "breakout", on="2026-12-18"))         # live then
        self.assertTrue(g.is_shadow("winner_dip", "winner_dip", on="2026-12-18"))  # shadow then
        self.assertFalse(g.is_shadow("winner_dip", "winner_dip", on="2026-12-28"))  # live 21-28 Dec
        self.assertTrue(g.is_shadow("winner_dip", "winner_dip", on="2026-12-29"))   # tracked only again
        self.assertFalse(g.is_shadow("momentum", on="2026-12-15"))
        self.assertTrue(g.is_shadow("mcx", "breakout", on="2026-12-21"))
        self.assertTrue(g.is_shadow("mcx", "breakout", on="2026-12-28"))
        self.assertFalse(g.is_shadow("mcx", "breakout", on="2026-12-29"))          # live again
        for day, shadow in (("2026-12-28", True), ("2026-12-30", False), ("2027-01-02", True)):    # index futures: live 29 Dec - 1 Jan
            self.assertEqual(g.is_shadow("index_futures", "breakout", on=day), shadow, day)

    def test_replays_of_the_rules_ignore_the_line_up(self):
        g = get_config().global_
        self.assertFalse(g.is_shadow("mcx", "breakout", rules_only=True))
        self.assertTrue(g.is_shadow("mcx", "fhm", rules_only=True))               # shadow by its own rule

    def test_no_alerts_for_shadow_books(self):
        cfg = get_config()
        self.assertEqual(cfg.global_.ai_panel.shadow_ideas.setups, ["asc_triangle", "desc_triangle"])   # 24 Dec: only these
        for name in ("stock_futures", "index_futures", "mcx"):
            self.assertFalse(cfg.instruments[name].near_miss["alert"], name)
            self.assertTrue(cfg.instruments[name].near_miss["enabled"], name)     # still tracked

    def test_momentum_positions_keep_the_label_of_their_entry_day(self):
        from backend.journal.other_books import momentum_row
        before = {"entry_ts": "2026-12-15T10:15", "symbol": "X", "side": "long", "status": "closed"}
        after = {**before, "entry_ts": "2026-12-22T10:15"}
        self.assertEqual(momentum_row(before)["book"], "momentum")
        self.assertEqual(momentum_row(after)["book"], "momentum_trial")


    def test_journal_filter_agrees_with_the_rule(self):
        import sqlite3
        from backend.routers.journal import shadow_clause
        g = get_config().global_
        rows = [("mcx", "breakout", "2026-12-18"), ("mcx", "breakout", "2026-12-22"), ("mcx", "sweep_range", "2026-12-22"),
                ("winner_dip", "winner_dip", "2026-12-18"), ("winner_dip", "winner_dip", "2026-12-22"),
                ("winner_dip", "winner_dip", "2026-12-29"), ("stock_futures", "sweep_range", "2026-12-29"),
                ("cash_swing", "pullback", "2026-12-10"), ("mcx", "breakout", "2026-12-30"), ("index_futures", "breakout", "2026-12-28"),
                ("index_futures", "pullback", "2026-12-22"), ("index_futures", "breakout", "2026-12-31"), ("index_futures", "breakout", "2027-01-04")]
        db = sqlite3.connect(":memory:")
        db.execute("CREATE TABLE t (segment, setup, signal_date)")
        db.executemany("INSERT INTO t VALUES (?, ?, ?)", rows)
        cond, params = shadow_clause("shadow")
        shadow = set(db.execute(f"SELECT * FROM t WHERE {cond}", params))
        for r in rows:
            self.assertEqual(r in shadow, g.is_shadow(r[0], r[1], on=r[2]), r)
        cond, params = shadow_clause("live")
        self.assertEqual(set(db.execute(f"SELECT * FROM t WHERE {cond}", params)), set(rows) - shadow)


class ResearchBooksTests(unittest.TestCase):
    def test_live_research_books(self):
        from backend.research import config as rcfg
        from backend.research.live_book import LABELS, live_from
        self.assertEqual(set(LABELS), {"trend_ewma", "tsmom_metals", "donchian_squeeze", "donchian_1h"})       # the last two since 30 Dec 2026
        for key in LABELS:
            self.assertTrue(live_from(key), key)
            self.assertTrue(rcfg.strategy(key)["alerts"]["enabled"], key)
        for key in ("tsmom", "trend_portfolio", "ewma_long", "ewma_both", "ewma_base_metals", "ewma_micro", "tsmom_metals_stop3", "ma_cross_1h", "trend_4h"):
            self.assertFalse((rcfg.strategy(key).get("alerts") or {}).get("enabled"), key)
            self.assertIsNone(live_from(key), key)

    def test_trend_4h_is_research_only_again(self):
        from backend.research import config as rcfg
        self.assertTrue(rcfg.strategy("trend_4h")["enabled"])      # still runs and is journaled
        out, notify = self.run_hourly()
        self.assertNotIn("alerts", out)
        notify.assert_not_called()

    def test_hourly_book_sends_its_alerts_when_switched_on(self):
        from backend.research import config as rcfg
        p = rcfg.strategy("trend_4h")
        with mock.patch.object(rcfg, "strategy", return_value={**p, "alerts": {**p["alerts"], "enabled": True}}):
            out, notify = self.run_hourly()
        self.assertEqual(out["alerts"], {"sent": 0})
        self.assertEqual(notify.call_args[0][1]["instruments"], ["GOLDM"])

    def run_hourly(self):
        from backend.research import alerts, intraday, journal
        with mock.patch.object(intraday, "record_mcx_hourly"), \
                mock.patch.object(intraday, "universe", return_value=["GOLDM"]), \
                mock.patch.object(intraday, "run_symbol", return_value=([], {})), \
                mock.patch.object(journal, "list_trades", return_value=[]), \
                mock.patch.object(journal, "add", return_value=0), \
                mock.patch.object(alerts, "notify", return_value={"sent": 0}) as notify:
            return intraday.live("trend_4h", group="mcx"), notify


class AutoTuneTests(unittest.TestCase):
    def test_runs_the_live_books_only(self):
        from backend.autotune import engine
        self.assertEqual(engine.active_strategies(), ["tsmom_metals", "trend_ewma", "option_spreads", "trend_spreads",
                                                         "sweep_range", "mcx_breakout", "donchian_squeeze", "donchian_1h"])


if __name__ == "__main__":
    unittest.main()
