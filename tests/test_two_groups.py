"""29 Dec 2026: only two groups, live (10 strategies) and research (24); four strategies switched off."""

from __future__ import annotations

import unittest
from datetime import date, timedelta
from unittest import mock

from backend import groups
from tests._support import IsolatedStateTestCase

LIVE = {"trend_ewma", "tsmom_metals", "option_spreads", "panic_quiet", "sweep", "donchian_1h", "iron_butterfly", "breakout",
        "donchian_squeeze", "breakout_tight"}
COPIES = {"ewma_both": "EWMA, buys and sells", "ewma_micro": "EWMA in micro contracts", "ewma_base_metals": "EWMA with zinc and copper"}


def copies_live(case):
    """Switch the EWMA copies and the second butterfly live again: a copy that goes live must never count or alert twice."""
    from backend.books import config as bcfg, live
    from backend.research import config as rcfg
    from backend.research.live_book import LABELS
    data = rcfg.load()
    for key in COPIES:
        data["strategies"][key].update(alerts={"enabled": True, "from": "2026-12-30"}, live={"enabled": True, "from": "2026-12-30"})
    rcfg.set_override(data)
    case.addCleanup(rcfg.set_override, None)
    books = bcfg.load()
    books["strategies"]["iron_butterfly_3_12"]["live"] = {"from": "2026-12-30"}
    for p in (mock.patch.dict(LABELS, COPIES), mock.patch.dict(live.LABELS, {"iron_butterfly_3_12": "Iron butterfly, 3 to 12 days"}),
              mock.patch.object(bcfg, "load", return_value=books)):
        p.start()
        case.addCleanup(p.stop)


def gold(entry="2026-12-30", **kw):
    return {"symbol": "GOLDM", "direction": "long", "entry_date": entry, "entry_price": 100.0, "stop": 95.0, "status": "open",
            "pnl_r": 0.5, "extra": {"last_close": 102.5, "last_date": "2026-12-31"}, **kw}


def book_trade(key, symbol="NIFTY", day="2026-12-30", **out):
    from backend.books import journal
    journal.ensure_tables()
    legs = [{"side": "short", "type": "CE", "strike": 26000, "expiry": "2027-01-05", "price": 150.0}]
    plan = {"legs": legs, "expiry": "2027-01-05", "base": 150.0, "target": 37.5, "stop_at_loss": 37.5, "last_day": "2027-01-04", "credit": True}
    return journal._add(key, symbol, "neutral", day, "SIDEWAYS", plan,
                        {"status": "open", "entry_date": day, "entry_price": 150.0, "qty": 1, "pnl_r": 0.2, "pnl_rupees": 2000,
                         "extra": {"last_day": day, "gross_points": 8.0}, **out})


class GroupTests(IsolatedStateTestCase, unittest.TestCase):
    def test_ten_live_twenty_four_research(self):
        o = groups.overview()
        self.assertEqual({s["key"] for s in o["live"]}, LIVE)
        self.assertEqual((len(o["live"]), len(o["research"])), (10, 24))
        self.assertTrue(all(s["tune"] for s in o["live"]))                  # every live strategy can be tuned
        self.assertEqual({s["key"] for s in o["research"] if s["tune"]}, set(groups.TUNED_WITH))   # copies: as versions of the original
        for s in o["live"] + o["research"]:
            self.assertNotIn("error", s)
            self.assertEqual(groups.trades(s["key"]), [])

    def test_every_running_research_strategy_and_book_is_listed(self):
        from backend.books import config as bcfg
        from backend.research.registry import all_entries
        named = {(s[2], s[3]) for s in groups.STRATEGIES}
        for key, e in all_entries().items():
            if e["enabled"] and e["kind"] == "trades":
                self.assertIn(("research", key), named)
        self.assertEqual({r for s, r in named if s == "books"}, set(bcfg.keys(enabled_only=True)))

    def test_api(self):
        from tests._support import fresh_test_client, login
        with fresh_test_client() as client:
            login(client)
            self.assertEqual(len(client.get("/api/journal/strategies").json()["live"]), 10)
            self.assertEqual(client.get("/api/journal/strategies/sweep").json(), {"key": "sweep", "total": 0, "trades": []})
            self.assertEqual(client.get("/api/journal/strategies/nope").status_code, 404)

    def test_the_four_are_off(self):
        from backend.backtest import engine
        from backend.decision.config import get_config
        from backend.retire import retired_books
        segments, setups = retired_books()
        self.assertIn("sector_leaders", segments)
        for book in ("index_futures", "mcx"):
            self.assertTrue({(book, "range_reversal"), (book, "pullback_wide")} <= setups)
        self.assertTrue({("stock_futures", "trend_pullback"), ("index_futures", "trend_pullback"), ("mcx", "mcx_trend")} <= setups)
        self.assertNotIn("sector_leaders", engine.SEGMENTS)
        for book in ("stock_futures", "index_futures", "mcx"):
            self.assertFalse(get_config().instruments[book].model_extra["trend_pullback"]["enabled"])

    def test_a_sector_leader_you_hold_is_followed_to_its_exit(self):
        from backend.journal.store import add_records, list_records
        from backend.db import get_db
        from backend.retire import close_retired_journal
        from tests.test_retire_dec22 import CloseTests
        add_records([{**CloseTests._rec(self, "sector_leaders", "sector_leaders"), "symbol": s} for s in ("HONASA", "OTHER")])
        with get_db() as conn:
            conn.execute("UPDATE trade_journal SET user_action = 'taken' WHERE symbol = 'HONASA'")
        close_retired_journal()
        self.assertEqual({r["symbol"]: r["track_status"] for r in list_records("1 = 1")}, {"HONASA": "pending", "OTHER": "no_fill"})


class SharedTradeTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        copies_live(self)
        from backend.research.journal import sync
        sync("trend_ewma", [gold()], "2026-11-27")
        sync("ewma_both", [gold(), gold(symbol="NIFTY", direction="short", stop=105.0)], "2026-11-27")
        sync("ewma_micro", [gold(entry="2026-12-31")], "2026-11-27")

    def test_counted_once_in_the_total(self):
        from backend import system_performance
        from backend.pnl_today import today_summary
        from backend.research import exposure
        rows = today_summary(date(2026, 12, 31))["system"]
        self.assertEqual([(r["name"], r["segment"], r["duplicate_of"]) for r in rows["rows"]],
                         [("GOLDM", "EWMA 20/250 trend", None), ("GOLDM", "EWMA in micro contracts", None),
                          ("GOLDM", "EWMA, buys and sells", "EWMA 20/250 trend"), ("NIFTY", "EWMA, buys and sells", None)])
        self.assertEqual((rows["open"], rows["unrealised_r"], rows["unrealised_pnl"]), (3, 1.5, 15000.0))
        books = {b["label"]: b["open"] for b in system_performance.performance()["books"]}
        self.assertEqual((books["All live strategies"], books["EWMA, buys and sells"]), (3, 2))
        gold_row = next(m for m in exposure.current()["markets"] if m["market"] == "GOLDM")
        self.assertEqual(gold_row["books"], 2)

    def test_alerted_once(self):
        from backend.research import alerts, config as rcfg
        sent = []
        for key in ("trend_ewma", "ewma_both"):
            alerts.notify(key, rcfg.strategy(key), bars_for=lambda s: [], ctx_for=lambda s: {"pv": 10, "contract": None},
                          send=lambda t: (sent.append(t), "sent")[1])
        self.assertEqual([t.split("\n")[1] for t in sent], ["GOLDM: 🟢 LONG filled", "NIFTY: 🔴 SHORT filled"])
        self.assertIn("live paper book", sent[1])

    def test_the_same_decision_is_announced_by_the_first_book_only(self):
        from backend.research import alerts, config as rcfg
        d = {"symbol": "SILVERM", "date": "2026-12-31", "want": "long", "have": "flat", "signal": 1.0, "close": 100.0, "atr": 2.0,
             "risk_pts": 10.0, "stop": 90.0, "target": None}
        sent = []
        with mock.patch.object(alerts, "decisions_for", return_value=lambda *a: [dict(d)]):
            for key in ("trend_ewma", "ewma_base_metals"):
                alerts.notify(key, rcfg.strategy(key), trades=[], ctx_for=lambda s: {"pv": 5, "contract": None},
                              send=lambda t: (sent.append(t), "sent")[1])
        self.assertEqual(len(sent), 1)

    def test_micro_lots_show_their_own_risk(self):
        from backend.research.alerts import _risk_line
        self.assertIn("28 micro lot(s) — risk ₹9,900 (1.0%", _risk_line("GOLDM", 3500, 28, 10, 10000, 1_000_000, 9900))


class CopiesAreResearchTests(IsolatedStateTestCase, unittest.TestCase):
    def test_a_copy_is_silent_and_outside_the_live_totals(self):
        from backend import system_performance, trade_history
        from backend.books import live
        from backend.pnl_today import today_summary
        from backend.research import config as rcfg
        from backend.research.journal import sync
        for key in ("ewma_both", "ewma_base_metals", "ewma_micro", "tsmom_metals_stop3"):
            sync(key, [gold(), gold(symbol="SILVERM", status="closed", exit_date="2026-12-31", exit_price=105.0, exit_reason="target")], "2026-11-27")
            self.assertFalse(rcfg.strategy(key)["alerts"]["enabled"])
        book_trade("iron_butterfly_3_12")
        self.assertEqual(live.notify(lambda t: "sent")["sent"], 0)
        self.assertEqual(today_summary(date(2026, 12, 31))["system"]["rows"], [])
        self.assertEqual([b["open"] for b in system_performance.performance()["books"]], [0])
        self.assertEqual(trade_history.history("live")["trades"], [])
        self.assertEqual(len(trade_history.history("shadow")["trades"]), 4)
        self.assertEqual(len(groups.trades("ewma_both")), 2)                # still recorded


class BooksLiveTests(IsolatedStateTestCase, unittest.TestCase):
    def test_alerts_once_and_a_shared_butterfly_counts_once(self):
        from backend.books import journal, live
        from backend.pnl_today import today_summary
        copies_live(self)
        first = book_trade("iron_butterfly")
        book_trade("iron_butterfly_3_12")
        book_trade("calendar_spread")                       # research: silent
        sent = []
        send = lambda t: (sent.append(t), "sent")[1]        # noqa: E731
        self.assertEqual(live.notify(send)["sent"], 1)
        self.assertEqual(live.notify(send)["sent"], 0)
        self.assertIn("Sell 26000 CE 2027-01-05 @ 150.00", sent[0])
        day = today_summary(date(2026, 12, 30))["system"]
        self.assertEqual([(r["segment"], r["duplicate_of"], r["price"]) for r in day["rows"]],
                         [("Iron butterfly", None, 142.0), ("Iron butterfly, 3 to 12 days", "Iron butterfly", 142.0)])
        self.assertEqual((day["open"], day["unrealised_pnl"]), (1, 2000.0))
        journal._save(first, {"status": "closed", "entry_date": "2026-12-30", "entry_price": 150.0, "qty": 1, "exit_date": "2026-12-31",
                              "exit_price": 112.5, "exit_reason": "take_profit", "pnl_r": 0.9, "pnl_rupees": 9000})
        live.notify(send)
        self.assertIn("Result +0.90R after costs · ₹9,000", sent[1])
        from backend.trade_history import history
        self.assertEqual([(t["book"], t["pnl"]) for t in history("live")["trades"]], [("Iron butterfly", 9000)])

    def test_a_share_signal_and_a_failed_send(self):
        from backend.books import journal, live
        plan = {"signal_close": 500.0, "low": 480.0, "atr": 10.0, "stop_buffer_atr": 0.25, "min_stop_atr": 1.0, "one_r": 5000.0,
                "max_value": 100000.0, "max_hold_days": 20, "why": "panic volume 3.1x"}
        journal.ensure_tables()
        journal._add("panic_quiet", "TCS", "long", "2026-12-30", "SIDEWAYS", plan, {"status": "waiting"})
        self.assertEqual(live.notify(lambda t: "not sent: x"), {"sent": 0, "failed": 1})
        sent = []
        live.notify(lambda t: (sent.append(t), "sent")[1])
        self.assertIn("TCS: 🟢 BUY at the next session's open", sent[0])
        self.assertIn("Estimated stop 477.50 · about 200 shares", sent[0])

    def test_a_trade_that_ended_before_you_were_told_stays_silent(self):
        from backend.books import live
        book_trade("iron_butterfly", day="2026-12-28", status="closed", exit_date="2026-12-30", exit_price=140.0, exit_reason="stop")
        self.assertEqual(live.notify(lambda t: "sent")["sent"], 0)


class DonchianAlertTests(unittest.TestCase):
    def test_enter_and_exit_on_the_1h_close(self):
        from backend.research import config as rcfg
        from backend.research.alerts import decision_text, donchian_1h_decisions
        p = {**rcfg.strategy("donchian_1h"), "instruments": ["GOLDM"]}

        def bars(last):
            out, d = [], date(2026, 11, 2)
            while len(out) < 30 * 15:
                if d.weekday() < 5:
                    out += [{"ts": f"{d}T{h:02d}:00:00", "open": 100, "high": 101, "low": 99, "close": 100, "volume": 1} for h in range(9, 24)]
                d += timedelta(days=1)
            out[-1] = {**out[-1], "high": max(last, 101), "low": min(last, 99), "close": last}
            return out
        up = donchian_1h_decisions(p, lambda s: bars(105), {})
        self.assertEqual([(d["want"], d["have"]) for d in up], [("long", "flat")])
        self.assertIn("at the next hour's open", decision_text("x", up[0], 10, None, 10000, 1e6))
        self.assertEqual(donchian_1h_decisions(p, lambda s: bars(105), {"GOLDM": "long"}), [])
        self.assertEqual(donchian_1h_decisions(p, lambda s: bars(95), {}), [])                       # buys only
        self.assertEqual([d["want"] for d in donchian_1h_decisions(p, lambda s: bars(95), {"GOLDM": "long"})], ["flat"])


class AutoTuneSpecTests(unittest.TestCase):
    def test_new_versions_change_a_known_setting(self):
        from backend.autotune import shift, spec as S
        for key in ("sweep_range", "mcx_breakout", "donchian_squeeze", "donchian_1h", "panic_quiet", "breakout_tight"):
            keys = {v["key"] for v in S.STRATEGIES[key]["variants"]}
            for v in S.STRATEGIES[key]["variants"]:
                self.assertTrue(v.get("neighbour") is None or v["neighbour"] in keys, (key, v["key"]))
                for name in v["set"]:
                    if name != "skip":
                        shift.live_value(key, name)

    def test_mcx_breakouts_are_tested_alone(self):
        from backend.autotune import runner
        seen = []

        def replay(start, rule_sets):
            from backend.decision.config import get_config
            seen.append(get_config().instruments["mcx"].model_extra["tracking_off"])
            row = {"symbol": "GOLDM", "direction": "long", "signal_ts": "2026-10-01T10:00", "exit_ts": "2026-10-01T15:00", "taken": True,
                   "pnl_r": 1.0, "entry": 100.0, "stop": 99.0}
            return {"signals": [{**row, "setup": "breakout"}, {**row, "setup": "sweep_range"}]}
        with mock.patch("backend.mcx_replay.replay", side_effect=replay):
            out = runner.run("mcx_breakout", [{}], date(2026, 9, 1), date(2026, 12, 1))[0]
        self.assertEqual([r["setup"] for r in out], ["breakout"])
        self.assertIn("pullback", seen[0])


if __name__ == "__main__":
    unittest.main()
