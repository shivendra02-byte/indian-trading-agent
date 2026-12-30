"""Trade Journal period / Live-Shadow filters, the "why no trade" funnel and the Rule Backtest period
filter (asked 2 Dec 2026)."""

import json
import unittest

from tests._support import BeforeDec8, IsolatedStateTestCase


def rec(**kw):
    base = dict(instrument_token=1, exchange="NFO", signal_date="2026-12-01", signal_ts="2026-12-01T10:15:00",
                direction="long", regime="STRONG_UP", score=70, entry=100.0, stop=96.0, target=108.0,
                entry_date="2026-12-01", fill_until="2026-12-01T12:15:00", time_stop_date="2026-12-29",
                segment="stock_futures", symbol="AAA", setup="pullback", decision="shortlisted")
    return {**base, **kw}


class JournalFilterTests(BeforeDec8, IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.journal.store import add_records
        add_records([
            rec(symbol="AAA"),                                                         # live, this week
            rec(symbol="BBB", setup="orb", decision="soft_rejected"),                  # shadow by setup
            rec(symbol="NIFTY", segment="nifty_options", setup="opt_vwap_ema"),        # shadow by segment
            rec(symbol="OLD", signal_date="2026-11-10", signal_ts="2026-11-10T10:15:00"),
        ])

    def get(self, **kw):
        from backend.routers.journal import journal
        args = dict(segment=None, decision=None, status=None, book="all", date_from=None, date_to=None, limit=200)
        return {r["symbol"] for r in journal(**{**args, **kw})["records"]}

    def test_a_signal_again_while_the_first_still_runs_is_a_repeat(self):
        from backend.journal.dedupe import mark_repeats
        def r(i, hour, **kw):
            return {**rec(signal_ts=f"2026-12-29T{hour}:15:00", decision="soft_rejected", setup="breakout_10"),
                    "id": i, "track_status": "open", "exit_ts": None, "panel": None, "user_action": None, **kw}
        def marks(*rows):
            return {x["id"]: x["repeat_of"] for x in mark_repeats(rows)}
        self.assertEqual(marks(r(3, 13), r(2, 12), r(1, 11)), {3: 1, 2: 1, 1: None})      # newest first, as listed
        ended = {"track_status": "closed", "exit_ts": "2026-12-29T12:00:00"}
        self.assertEqual(marks(r(1, 11, **ended), r(2, 12)), {1: None, 2: None})          # the first had ended
        self.assertEqual(marks(r(1, 11, track_status="no_fill"), r(2, 12)), {1: None, 2: None})
        self.assertEqual(marks(r(1, 11), r(2, 12, setup="trend_pullback")), {1: None, 2: None})
        for told in ({"decision": "approved"}, {"panel": {"alert": "sent"}}, {"user_action": "taken"}):
            self.assertEqual(marks(r(1, 11), r(2, 12, **told)), {1: None, 2: None})       # never hidden

    def test_book_selector(self):
        self.assertEqual(self.get(), {"AAA", "BBB", "NIFTY", "OLD"})
        self.assertEqual(self.get(book="live"), {"AAA", "OLD"})
        self.assertEqual(self.get(book="shadow"), {"BBB", "NIFTY"})

    def test_period(self):
        self.assertEqual(self.get(book="live", date_from="2026-11-30", date_to="2026-12-06"), {"AAA"})
        self.assertEqual(self.get(date_from="2026-11-01", date_to="2026-11-30"), {"OLD"})


class LiveLineUpFunnelTests(IsolatedStateTestCase, unittest.TestCase):
    def test_live_sweeps_are_not_counted_as_shadow(self):
        from backend.db import get_db
        from backend.journal.funnel import funnel
        from backend.signals.cash_swing import ensure_scan_tables
        ensure_scan_tables()
        day = "2026-12-28"
        with get_db() as conn:
            conn.executemany("INSERT INTO scan_runs (segment, signal_date, started_at, status) VALUES (?, ?, ?, 'ok')",
                             [(s, day, f"{day}T10:17:00") for s in ("fno_1h", "mcx_1h")])
            conn.executemany(
                "INSERT INTO scan_candidates (run_id, segment, signal_date, symbol, setup, valid, shortlisted) "
                "VALUES (1, ?, ?, ?, ?, 1, ?)",
                [("fno_1h", day, "TCS", "sweep_range", 1), ("fno_1h", day, "INFY", "sweep_range", 0),
                 ("fno_1h", day, "ITC", "breakout_10", 1),          # tracked only
                 ("fno_1h", day, "NIFTY", "sweep_range", 1),        # not live on index futures
                 ("mcx_1h", day, "GOLDM", "sweep_range", 1), ("mcx_1h", day, "ZINCMINI", "breakout", 1)])
        got = {s["segment"]: (s["valid"], s["valid_shadow"], s["shortlisted"]) for s in funnel(day, day)["scans"]}
        self.assertEqual(got, {"fno_1h": (2, 2, 1), "mcx_1h": (1, 1, 1)})


class FunnelTests(BeforeDec8, IsolatedStateTestCase, unittest.TestCase):
    def test_scans_and_books(self):
        from backend.db import get_db
        from backend.journal.funnel import funnel
        from backend.journal.store import add_records, list_records, update_record
        from backend.signals.cash_swing import ensure_scan_tables
        ensure_scan_tables()
        with get_db() as conn:
            conn.execute("INSERT INTO scan_runs (segment, signal_date, started_at, status) VALUES "
                         "('fno_1h', '2026-12-01', '2026-12-01T10:17:00', 'ok'), "
                         "('fno_1h', '2026-12-01', '2026-12-01T11:17:00', 'blocked'), "
                         "('mcx_1h', '2026-11-20', '2026-11-20T10:17:00', 'ok')")
            rows = [(1, "fno_1h", "2026-12-01", "AAA", "pullback", 0,
                     "long pullback: higher-timeframe trend does not agree; long breakout: no close beyond the 20-bar high", 0),
                    (1, "fno_1h", "2026-12-01", "BBB", "pullback", 0, "long pullback: higher-timeframe trend does not agree", 0),
                    (1, "fno_1h", "2026-12-01", "CCC", "breakout", 1, None, 1),
                    (1, "fno_1h", "2026-12-01", "DDD", "reversal", 1, None, 0),          # shadow setup
                    (1, "fno_1h", "2026-12-01", "EEE", "reversal", 0, "long reversal (shadow): extreme 9 bars ago", 0)]
            conn.executemany("INSERT INTO scan_candidates (run_id, segment, signal_date, symbol, setup, valid, "
                             "reject_reason, shortlisted) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        add_records([rec(symbol="AAA"), rec(symbol="BBB"), rec(symbol="CCC"),
                     rec(symbol="ORB1", setup="orb", decision="shortlisted")])
        ids = {r["symbol"]: r["id"] for r in list_records()}
        update_record(ids["AAA"], {"decision": "approved", "panel_decision": "approve", "panel": {"approved": True}})
        update_record(ids["BBB"], {"decision": "rejected_panel", "panel_decision": "reject",
                                   "reject_reason": "AI panel: entry at the high of the move"})
        update_record(ids["CCC"], {"panel_decision": "not_sent",
                                   "panel": {"skipped": "AI review limit reached (3/3 futures)", "alert": "sent"}})
        out = funnel("2026-11-30", "2026-12-06")
        self.assertEqual([s["segment"] for s in out["scans"]], ["fno_1h"])        # mcx run is outside the period
        s = out["scans"][0]
        self.assertEqual((s["runs_ok"], s["runs_other"], s["checked"]), (1, {"blocked": 1}, 5))
        self.assertEqual((s["valid"], s["valid_shadow"], s["shortlisted"]), (1, 1, 1))
        self.assertEqual(s["top_reasons"][0], {"reason": "long pullback: higher-timeframe trend does not agree",
                                               "count": 2})
        self.assertNotIn("shadow", json.dumps(s["top_reasons"]))                   # shadow reasons left out
        self.assertEqual([b["segment"] for b in out["books"]], ["stock_futures"])   # ORB (shadow) left out
        b = out["books"][0]
        self.assertEqual((b["shortlisted"], b["sent_to_ai"], b["approved"], b["ai_rejected"], b["not_sent"],
                          b["alerted"]), (3, 2, 1, 1, 1, 2))
        self.assertEqual(b["not_sent_reasons"], [{"reason": "AI review limit reached (#/# futures)", "count": 1}])
        self.assertEqual(b["ai_rejections"][0]["reason"], "entry at the high of the move")


class RuleBacktestPeriodTests(IsolatedStateTestCase, unittest.TestCase):
    def test_runs_filtered_by_the_day_made(self):
        from backend.backtest import engine
        from backend.db import get_db
        engine.ensure_tables()
        with get_db() as conn:
            for made in ("2026-11-20 10:00:00", "2026-12-01 10:00:00", "2026-12-02 09:00:00"):
                conn.execute("INSERT INTO rule_backtests (created_at, segment, rule_set, start_date, end_date, status) "
                             "VALUES (?, 'cash_swing', 'current', '2026-01-01', '2026-11-30', 'done')", (made,))
        self.assertEqual(len(engine.list_runs(30)), 3)
        self.assertEqual([r["created_at"][:10] for r in engine.list_runs(30, "2026-11-30", "2026-12-06")],
                         ["2026-12-02", "2026-12-01"])


if __name__ == "__main__":
    unittest.main()


class BlockedSetupTests(IsolatedStateTestCase, unittest.TestCase):
    """blocked_setups (2 Dec 2026): breakout longs in a SIDEWAYS NIFTY, as an experiment rule set."""

    BLOCK = [{"setup": "breakout", "directions": ["long"], "regimes": ["SIDEWAYS"]}]

    def test_helper(self):
        from backend.signals.setups import apply_blocked_setups
        cands = [{"setup": "breakout", "direction": "long", "valid": True, "trackable": True},
                 {"setup": "breakout", "direction": "short", "valid": True, "trackable": True},
                 {"setup": "pullback", "direction": "long", "valid": True, "trackable": True}]
        self.assertEqual(apply_blocked_setups(cands, self.BLOCK, "STRONG_UP"), 0)
        self.assertTrue(all(c["valid"] for c in cands))
        self.assertEqual(apply_blocked_setups(cands, self.BLOCK, "SIDEWAYS"), 1)
        self.assertEqual([c["valid"] for c in cands], [False, True, True])
        self.assertTrue(cands[0]["trackable"])                                # still shadow-tracked
        self.assertIn("blocked in SIDEWAYS", cands[0]["reject_reason"])
        self.assertEqual(cands[0]["stages"][-1]["decision"], "fail")
        self.assertEqual(apply_blocked_setups(cands, None, "SIDEWAYS"), 0)    # live: no blocks

    def test_live_and_rule_sets(self):
        """Live since 2 Dec 2026 evening; sideways_breakout_long_allowed is the baseline without it."""
        from backend.decision.config import available_rule_sets, get_config, use_config
        sets = available_rule_sets()
        self.assertNotIn("no_sideways_breakout_long", sets)
        self.assertNotIn("futures_strict_no_sideways_breakout_long", sets)
        def check(cfg, want, label):
            for seg in ("stock_futures", "index_futures"):
                self.assertEqual((cfg.instrument(seg).model_extra or {}).get("blocked_setups"), want, (label, seg))
            for seg in ("mcx", "cash_swing"):
                self.assertIsNone((cfg.instrument(seg).model_extra or {}).get("blocked_setups"), (label, seg))
        check(get_config(), self.BLOCK, "live")
        for name in ("futures_strict", "weekly_trend_penalty", "cash_swing_strict", "trail_1_5_atr",
                     "mcx_daily_3d", "mcx_4h", "mcx_4h_daily"):
            with use_config(sets[name]):
                check(get_config(), self.BLOCK, name)
        with use_config(sets["sideways_breakout_long_allowed"]):
            check(get_config(), None, "baseline")
            self.assertEqual((get_config().instrument("stock_futures").model_extra or {}).get("selection_mode"), "scored")

    def test_backtest_runner_applies_the_book_blocks(self):
        import inspect
        from backend.backtest import engine
        self.assertIn("apply_blocked_setups(cands", inspect.getsource(engine))   # live scan: test_fno_scan
