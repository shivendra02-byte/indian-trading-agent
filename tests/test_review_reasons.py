"""Why trades won and lost in the weekly reviews; small weeks are combined (asked 29 Dec 2026)."""

import json
import unittest
from datetime import date, timedelta
from unittest import mock

from tests._support import IsolatedStateTestCase

from backend.journal import reasons as R

END = date(2026, 12, 27)                 # Sunday; the week starts on 21 Dec
START = date(2026, 12, 21)


def trade(r, day, **kw):
    """One closed trade in the common form."""
    base = {"id": None, "group": "mcx · breakout", "segment": "mcx", "setup": "breakout", "symbol": "GOLDM", "side": "long",
            "regime": "SIDEWAYS", "signal": f"{day}T10:15:00", "exit": f"{day}T14:15:00", "entry": 100.0, "stop": 99.0, "stop_pct": 1.0,
            "volume": 2.0, "trend": "with the trade", "score": 70.0, "gross": r, "r": r, "best": max(r, 0.2),
            "exit_reason": "target" if r > 0 else "stop", "refused": False, "told": False, "target_after_stop": False,
            "version": "v1", "daily": False}
    return {**base, **kw}


def days(n, last=END):
    out, d = [], last
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d -= timedelta(days=1)
    return out


class CombineWeeksTests(unittest.TestCase):
    def test_a_small_week_gets_earlier_weeks_until_there_are_30(self):
        rows = [trade(1.0 if i % 3 == 0 else -1.0, d) for i, d in enumerate(sorted(days(25) * 2))]       # 10 a week, 5 weeks
        got, info = R.combine_weeks(rows, END)
        self.assertEqual((len(got), info), (30, {"this_week": 10, "from": "2026-12-07", "weeks": 3}))
        g = R.group(rows, END)
        self.assertTrue(g["enough"])
        self.assertFalse(g["bunched"])
        self.assertTrue(g["won"] and g["lost"])

    def test_a_full_week_is_not_mixed_with_older_ones(self):
        rows = [trade(-1.0, d) for d in days(5) * 7] + [trade(1.0, "2026-12-10")]
        got, info = R.combine_weeks(rows, END)
        self.assertEqual((len(got), info["weeks"]), (35, 1))
        self.assertTrue(R.group(rows, END)["bunched"])                    # 5 days only

    def test_too_few_in_all_weeks_gives_no_comparison(self):
        g = R.group([trade(-1.0, d) for d in days(20)], END)
        self.assertEqual((g["n"], g["enough"]), (20, False))
        self.assertNotIn("findings", g)

    def test_later_trades_are_not_used(self):
        self.assertEqual(R.combine_weeks([trade(1.0, "2026-12-29")], END)[0], [])

    def test_refused_trades_are_one_line(self):
        g = R.group([trade(-1.0, "2026-12-22"), trade(2.0, "2026-12-22", refused=True)], END)
        self.assertEqual((g["n"], g["refused"]), (1, {"n": 1, "avg_r": 2.0}))

    def test_small_setups_are_reviewed_together(self):
        rows = [trade(-1.0, d, group=f"mcx · s{i % 2}") for i, d in enumerate(days(16) * 2)]
        out = R.build(rows, START, END, {"MCX": lambda t: t["segment"] == "mcx"})
        self.assertFalse(any(g["enough"] for g in out["setups"].values()))
        self.assertTrue(out["combined"]["MCX"]["enough"])
        self.assertTrue(R.any_enough(out))


class CauseAndFindingTests(unittest.TestCase):
    def test_one_reason_per_trade(self):
        cases = {"straight": trade(-1.0, "2026-12-22"), "faded": trade(-1.0, "2026-12-22", best=0.7), "gave_back": trade(-1.0, "2026-12-22", best=1.4),
                 "gap": trade(-1.6, "2026-12-22", exit_reason="gap_stop"), "time_loss": trade(-0.4, "2026-12-22", exit_reason="time_stop"),
                 "flat": trade(0.0, "2026-12-22", exit_reason="breakeven_stop"), "loss_unknown": trade(-1.0, "2026-12-22", best=None),
                 "target": trade(2.0, "2026-12-22"), "trail": trade(0.8, "2026-12-22", exit_reason="trailing_stop"),
                 "time_win": trade(0.6, "2026-12-22", exit_reason="time_stop")}
        for want, t in cases.items():
            self.assertEqual(R.cause(t), want)
            self.assertIn(want, R.CAUSES)

    def test_a_real_difference_is_clear_and_noise_is_not(self):
        rows = [trade(1.0 if i % 2 else -1.0, d, volume=6.0 if i % 2 else 2.0, symbol="A" if i % 4 < 2 else "B") for i, d in enumerate(days(40))]
        by = {f["factor"]: f for f in R.findings(rows)}
        self.assertTrue(by["volume"]["clear"] and by["volume"]["same_in_both_halves"])
        self.assertFalse(by["market"]["clear"])

    def test_trades_of_one_day_are_one_bet(self):
        spread = [trade(1.0, d, side="long") for d in days(10)] + [trade(-1.0 if i % 2 else 0.5, d, side="short") for i, d in enumerate(days(10))]
        one_day = [{**t, "signal": "2026-12-22T10:15:00"} if t["side"] == "short" else t for t in spread]
        margin = lambda rows: R.findings(rows)[0]["luck_margin_r"]   # noqa: E731
        self.assertNotEqual(margin(spread), margin(one_day))

    def test_running_list_shows_whether_a_reason_shrinks(self):
        rows = [trade(-1.0, "2026-10-06"), trade(-1.0, "2026-10-07"), trade(-1.0, "2026-12-22", best=1.2), trade(2.0, "2026-12-23")]
        led = R.ledger(rows, END)
        self.assertEqual((led["trades"], led["losses"], led["wins"], led["since"]), (4, 3, 1, "2026-10-05"))
        straight = led["causes"][0]
        self.assertEqual((straight["cause"], straight["share_before_pct"], straight["share_last_4_weeks_pct"], straight["this_week"]), ("straight", 100, 0, 0))

    def test_odd_numbers_are_flagged(self):
        rows = [trade(-1.0, "2026-12-22", volume=52.0), trade(-2.6, "2026-12-22"), trade(1.0, "2026-12-22", stop_pct=0.02),
                trade(2.0, "2026-12-22", best=0.5), trade(-1.0, "2026-11-10", volume=99.0)]
        text = json.dumps(R.odd_data(rows, START, END))
        for want in ("52x", "-2.6R", "0.02%", "best +0.5R"):
            self.assertIn(want, text)
        self.assertNotIn("99x", text)                                    # an older week
        crowd = R.odd_data([trade(-1.0, "2026-12-22", symbol=str(i)) for i in range(12)], START, END)
        self.assertIn("12 long on 2026-12-22", crowd[0]["examples"][0])


class PromptTests(unittest.TestCase):
    def block(self, n=30):
        return R.build([trade(-1.0 if i % 3 else 2.0, d) for i, d in enumerate((days(15) * 5)[:n])], START, END)

    def test_live_prompt(self):
        from backend.journal.postmortem import _prompt
        text = _prompt({"week_start": "2026-12-21", "reasons": self.block()}, [])
        for want in ("## Why trades won", "## Why trades lost", "## Possible bugs", "Fix to test:", "TRADES CLOSED THIS WEEK", "mcx · breakout | GOLDM"):
            self.assertIn(want, text)
        self.assertEqual(text.count('"ledger"'), 1)                      # its own block, not again in the summary

    def test_research_prompt(self):
        from backend.research.postmortem import _prompt
        text = _prompt({"week": ["2026-12-21", "2026-12-27"], "strategies": {}, "reasons": self.block()})
        for want in ("## Why trades won", "## Why trades lost", "Fix to test:", "REASONS (JSON)"):
            self.assertIn(want, text)

    def test_reviews_stored_before_this_change_still_work(self):
        self.assertIn("none", R.prompt_block(None))
        self.assertFalse(R.any_enough(None))

    def test_a_long_week_lists_the_worst_and_the_best(self):
        text = R.prompt_block(R.build([trade(-1.0, d) for d in days(5) * 20], START, END))
        self.assertIn("40 more", text)

    def test_a_quiet_week_is_reviewed_once_there_are_30_trades(self):
        from backend.journal.postmortem import ai_review
        call = mock.Mock(return_value=("text", "model"))
        with mock.patch("backend.system_state.is_paused", return_value=False), mock.patch("backend.journal.postmortem._prompt", return_value="p"):
            self.assertIn("skipped", ai_review({"reasons": {"setups": {"a": {"enough": False}}}}, [], call)["status"])
            self.assertEqual(ai_review({"reasons": {"setups": {"a": {"enough": True}}}}, [], call)["status"], "ok")


class StoredReviewTests(IsolatedStateTestCase, unittest.TestCase):
    def test_summary_excel_and_failure(self):
        from backend.db import get_db
        from backend.journal.postmortem import get_postmortem, run_weekly_postmortem
        from backend.journal.postmortem_file import postmortem_sheets
        from backend.options import spreads
        spreads.ensure_table()
        with get_db() as conn:
            for i, d in enumerate(days(31)):
                conn.execute("INSERT INTO option_spreads (symbol, signal_date, expiry, strategy, legs, credit, width, lot_size, lots, decision, status, "
                             "exit_date, exit_reason, pnl_r, pnl_inr) VALUES (?, ?, '2026-12-29', ?, '[]', 30, 200, 75, 1, 'approved', 'closed', ?, ?, ?, 0)",
                             (f"N{i}", d, "bull_put" if i % 2 else "iron_condor", d, "take_profit" if i % 2 else "stop", 1.0 if i % 2 else -1.0))
        run_weekly_postmortem(START, with_ai=False)
        item = get_postmortem(START.isoformat())
        g = item["summary"]["reasons"]["setups"]["option_spreads"]
        self.assertTrue(g["enough"])
        self.assertGreater(g["weeks"], 1)
        self.assertEqual(g["findings"][0]["label"], "Type")
        sheets = dict(postmortem_sheets(item))
        for name in ("Why won and lost", "Loss reasons", "Possible bugs"):
            self.assertIn(name, sheets)
        with mock.patch("backend.journal.reasons.live", side_effect=RuntimeError("boom")):
            run_weekly_postmortem(START, with_ai=False)
        broken = get_postmortem(START.isoformat())
        self.assertIn("boom", broken["summary"]["reasons"]["error"])
        self.assertNotIn("Loss reasons", dict(postmortem_sheets(broken)))

    def test_retired_setups_and_costs(self):
        rec = {"segment": "stock_futures", "setup": "sweep_range", "symbol": "TCS", "direction": "long", "fill_price": 100.0, "stop": 99.5,
               "pnl_r": 2.0, "exit_reason": "target", "decision": "shortlisted", "signal_ts": "2026-12-22T10:15:00", "exit_ts": "2026-12-22T14:15:00",
               "signal_date": "2026-12-22", "track_status": "closed", "extra": {"vol_ratio": 2.0, "context": {"day": -1}}, "panel": None}
        old = {**rec, "setup": "nr7", "symbol": "INFY"}
        with mock.patch("backend.journal.store.list_records", return_value=[rec, old]):
            out = R.live(START, END)
        self.assertEqual(list(out["setups"]), ["stock_futures · sweep_range"])
        self.assertLess(out["setups"]["stock_futures · sweep_range"]["avg_r"], 2.0)      # after costs
        self.assertIn("trend against the trade", out["week_trades"][0])
        self.assertIsNone(R.from_journal(rec)["volume"])                 # wrong before the 28 Dec fix
        self.assertEqual(R.from_journal({**rec, "signal_ts": "2026-12-29T10:15:00"})["volume"], 2.0)

    def test_research_trades_keep_their_best_move(self):
        from backend.research.journal import _with_best_move
        t = {"strategy": "s", "symbol": "GOLDM", "direction": "long", "entry_date": "2026-12-22", "entry_price": 100, "stop": 98, "pnl_r": -1.0,
             "exit_date": "2026-12-23", "exit_reason": "trailing_stop", "mfe_r": 0.8, "extra": {"a": 1}}
        stored = {**{k: v for k, v in t.items() if k != "mfe_r"}, "extra": _with_best_move(t)}
        self.assertEqual(R.cause(R.from_research(stored)), "faded")


if __name__ == "__main__":
    unittest.main()
