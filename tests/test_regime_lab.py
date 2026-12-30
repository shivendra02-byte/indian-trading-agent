"""Regime research report (30 Dec 2026): right timestamps, closed bars only, past rules, and no effect on the app."""

import ast
import hashlib
import json
import re
import sqlite3
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from tests._support import IsolatedStateTestCase, LineUpBeforeDec21, OffDec29On
from tests.test_mcx_regime_models import store_rolled_silverm
from tests.test_mcx_trend import DailyModel, falling_legs, hourly
from tests.test_signals import make_bars, uptrend

ROOT = Path(__file__).resolve().parents[1]


def digest(path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def wave(n, start=24000.0):
    import math
    return [start * (1 + 0.0004 * i + 0.03 * math.sin(i / 17) + 0.012 * math.sin(i / 3)) for i in range(n)]


def store_nifty(db, end=date(2026, 12, 18), n=420, closes=None):
    from backend.marketdata import ensure_marketdata_tables
    from backend.marketdata.candles import save_candles
    ensure_marketdata_tables()
    with db.get_db() as conn:
        conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (1, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 1, 0.05, "2026-12-18"))
        conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                     (2, "NSE", "NSE", "RELIANCE", "RELIANCE", "EQ", None, 0, 1, 0.05, "2026-12-18"))
    days = make_bars(closes or wave(n), end=end)
    save_candles(1, "day", [{**b, "date": b["ts"]} for b in days])
    save_candles(2, "day", [{**b, "date": b["ts"]} for b in make_bars(uptrend(n), end=end)])
    hours = []
    for b in days[-90:]:
        for i, hm in enumerate(("09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15")):
            c = b["open"] + (b["close"] - b["open"]) * (i + 1) / 7
            hours.append({"date": f"{b['ts'][:10]}T{hm}:00", "open": c, "high": c * 1.002, "low": c * 0.998, "close": c, "volume": 1})
    save_candles(1, "60minute", hours)
    return days


def journal(**over):
    r = {"segment": "stock_futures", "symbol": "RELIANCE", "instrument_token": 99, "exchange": "NFO", "signal_date": "2026-12-15",
         "signal_ts": "2026-12-15T11:15:00", "setup": "breakout", "direction": "long", "regime": None, "score": 70, "decision": "shortlisted",
         "entry": 100.0, "stop": 98.0, "target": 106.0, "rr": 3.0, "atr": 1.0, "entry_date": "2026-12-15", "fill_until": "2026-12-15T14:15:00",
         "time_stop_date": "2026-12-18", "rule_version": None}
    return {**r, **over}


class TimingTests(unittest.TestCase):
    def test_bar_close(self):
        from backend.regime_lab.labels import bar_close
        self.assertEqual(bar_close("2026-12-15T11:15:00", 60, "NSE"), datetime(2026, 12, 15, 12, 15))
        self.assertEqual(bar_close("2026-12-15T15:15:00", 60, "NSE"), datetime(2026, 12, 15, 15, 30))   # capped at the close
        self.assertEqual(bar_close("2026-12-15T00:00:00", 1440, "NSE"), datetime(2026, 12, 15, 15, 30))

    def test_forming_bars_are_left_out(self):
        from backend.regime_lab.labels import closed, closed_4h
        h = [{"ts": f"2026-12-15T{x:02d}:00:00", "open": 1, "high": 1, "low": 1, "close": x, "volume": 1} for x in range(9, 22)]
        self.assertEqual(closed(h, 60, "MCX", datetime(2026, 12, 15, 14, 0))[-1]["ts"][11:16], "13:00")
        self.assertEqual(closed(h, 60, "MCX", datetime(2026, 12, 15, 13, 59))[-1]["ts"][11:16], "12:00")
        self.assertEqual([b["ts"][11:16] for b in closed_4h(h, datetime(2026, 12, 15, 16, 0))], ["09:00"])
        self.assertEqual([b["ts"][11:16] for b in closed_4h(h, datetime(2026, 12, 15, 17, 0))], ["09:00", "13:00"])

    def test_missing_values(self):
        from backend.regime_lab.labels import legacy, side, snapshot
        self.assertIsNone(snapshot([]))
        short = snapshot(make_bars(uptrend(30)))
        self.assertEqual(short["regime"], "UNSTABLE")
        self.assertIsNone(short["vol_state"])
        self.assertIsNone(short["status"])
        self.assertIsNone(legacy([1.0] * 100))
        self.assertIsNone(side(None))

    def test_snapshot_agrees_with_the_live_classifier(self):
        from backend.regime_lab.labels import snapshot
        from backend.signals.regime import current_regime, explain_current
        bars = make_bars(wave(700))
        seen = set()
        for i in range(300, 700, 9):
            b = bars[:i]
            s, live = snapshot(b), explain_current(b[-300:])
            self.assertEqual(s["regime"], live["regime"])
            self.assertEqual(s["hysteresis"], current_regime(b[-300:], confirm_days=2, adx_trend_exit=22)["regime"])
            self.assertAlmostEqual(s["adx"], live["adx"], places=1)
            self.assertAlmostEqual(s["vol_ratio"], live["vol_ratio"], places=1)
            seen.add(s["regime"])
        self.assertGreater(len(seen), 2)

    def test_trend_survives_high_volatility(self):
        from backend.regime_lab.labels import snapshot
        import math
        closes = uptrend(270, step=0.003)
        for i in range(25):
            closes.append(closes[-1] * (1 + 0.012 + 0.03 * math.sin(i * 1.7)))
        s = snapshot(make_bars(closes))
        self.assertEqual(s["regime"], "HIGH_VOL")
        self.assertNotEqual(s["trend"], "HIGH_VOL")

    def test_legacy_matches_the_dashboard_classifier(self):
        import pandas as pd
        from backend import market_regime
        from backend.regime_lab.labels import legacy
        for closes in (uptrend(230), uptrend(230)[::-1], wave(230)):
            hist = pd.DataFrame({"Close": closes}, index=pd.date_range("2025-01-01", periods=230))
            with mock.patch.object(market_regime.yf, "Ticker") as t:
                t.return_value.history.return_value = hist
                live = market_regime.classify_regime_for_date(date(2025, 12, 1))["regime"]
            self.assertEqual(legacy(closes), live)


class RuleVersionTests(unittest.TestCase):
    def test_past_versions(self):
        from backend.regime_lab.collect import Rules
        r = Rules()
        first = next(v for v, i in r.versions.items() if i == 0)
        last = next(v for v, i in r.versions.items() if i == 3)
        self.assertNotIn("adx_moderate_min", r.find(first, "2026-12-20")[0]["regime"])
        self.assertEqual(r.find(last, "2026-11-22")[0]["mcx_timeframe"], "4h")          # the version wins over the date
        era, exact = r.find("v0-unknown", "2026-11-26")
        self.assertFalse(exact)                                                        # marked approximate
        self.assertEqual((era["from"][:10], era["mcx_timeframe"]), ("2026-11-25", "day"))
        self.assertTrue(r.find(r.live_version, "2026-12-30")[1])

    def test_no_moderate_label_before_it_existed(self):
        from backend.regime_lab.collect import Rules
        from backend.regime_lab.labels import era_regime
        r, bars = Rules(), make_bars(wave(700))
        labels = [{era_regime(bars[i - 300:i], e)["regime"] for i in range(300, 700, 5)} for e in (r.eras[0], r.eras[3])]
        self.assertFalse(any("MODERATE" in x for x in labels[0]))
        self.assertTrue(any("MODERATE" in x for x in labels[1]))


class DatabaseTests(IsolatedStateTestCase, unittest.TestCase):
    def builder(self):
        from backend.regime_lab.collect import Builder
        from backend.regime_lab.reader import Reader
        r = Reader(self.db.get_db_path())
        self.addCleanup(r.close)
        return Builder(r)

    def test_connection_refuses_writes(self):
        store_nifty(self.db)
        r = self.builder().r
        for sql in ("DELETE FROM candles", "CREATE TABLE x (a)", "UPDATE instruments SET name = 'x'"):
            with self.assertRaises(sqlite3.OperationalError):
                r.conn.execute(sql)

    def test_nse_label_equals_the_live_one_and_ignores_later_bars(self):
        from backend.marketdata.candles import save_candles
        from backend.signals.market_context import clear_cache, nifty_regime_on
        store_nifty(self.db)
        days = ["2026-12-01", "2026-12-08", "2026-12-15"]
        clear_cache()
        before = {d: self.builder().futures(journal(signal_ts=f"{d}T11:15:00", rule_version=self.live())) for d in days}
        for d in days:
            self.assertEqual(before[d]["rebuilt"], nifty_regime_on(d))
            self.assertLess(before[d]["gate"]["bar"][:10], d)                          # yesterday's bar at the latest
        clear_cache()
        for tok in (1, 2):        # a crash on the last signal day and after it, stored later
            save_candles(tok, "day", [{"date": f"2026-12-{x}T00:00:00", "open": 9, "high": 9, "low": 1, "close": 1, "volume": 1}
                                      for x in (15, 16, 17, 18)])
        save_candles(1, "60minute", [{"date": f"2026-12-15T{h}:15:00", "open": 9, "high": 9, "low": 1, "close": 1, "volume": 1} for h in (12, 13, 14)])
        for d in days:
            self.assertEqual(self.builder().futures(journal(signal_ts=f"{d}T11:15:00", rule_version=self.live())), before[d])

    def live(self):
        from backend.decision.config import get_config
        return get_config().rule_version

    def test_2h_label_equals_the_shadow_books(self):
        from backend.options import spread_v2
        store_nifty(self.db)
        cfg = spread_v2.settings()
        for at in (datetime(2026, 12, 15, 11, 15), datetime(2026, 12, 15, 12, 30), datetime(2026, 12, 16, 15, 30)):
            h1 = spread_v2.source_bars("NIFTY", at, False)["h1"]
            h1 = [b for b in h1 if b["ts"] < at.isoformat()]
            live = spread_v2.regime_now(spread_v2.completed(spread_v2.resample_2h(spread_v2.completed(h1, "1h", at)), "2h", at), cfg, "2h")
            self.assertEqual(self.builder().index_extra("NIFTY", at)["label_2h"], live)

    def test_trend_pullback_uses_the_stocks_own_regime(self):
        """fno.run_hourly_scan saves the stock's own label on it, not NIFTY's (four false mismatches in the first real report)."""
        from backend.regime_lab.permissions import source
        from backend.signals.regime import current_regime
        store_nifty(self.db, closes=wave(420)[::-1])                  # NIFTY and the stock point different ways
        b, differs = self.builder(), 0
        for d in ("2026-12-01", "2026-12-08", "2026-12-15"):
            rec = journal(setup="trend_pullback", signal_ts=f"{d}T11:15:00", rule_version=self.live())
            lab = b.futures(rec)
            live = current_regime(b.daily(2, d)[-300:], high_vol_trend=True)["regime"]
            self.assertEqual((lab["rebuilt"], lab["own"]["regime"]), (live, live))
            nifty = b.futures({**rec, "setup": "breakout"})["rebuilt"]
            self.assertEqual(lab["gate"]["regime"], nifty)
            differs += live != nifty
        self.assertGreater(differs, 0)
        self.assertEqual(source(rec), "own")

    def test_trend_pullback_without_stock_bars_is_not_guessed(self):
        store_nifty(self.db)
        lab = self.builder().futures(journal(setup="trend_pullback", symbol="NOBARS", rule_version=self.live()))
        self.assertIsNone(lab["rebuilt"])
        self.assertIn("own: no bars", lab["missing"])

    def test_range_tables_leave_out_rejected_trades(self):
        from backend.regime_lab.report import Doc, _performance_section
        snap = {"regime": "SIDEWAYS", "vol_state": "NORMAL", "status": "stable", "trend": "SIDEWAYS", "ema_gap_atr": 1.0, "ema50_slope_atr": 1.0}
        rows = [{"source": "backtest:sweep_proxy", "group": "NSE futures", "segment": "stock_futures", "symbol": "X", "setup": "sweep_range",
                 "direction": "long", "signal_ts": f"2026-{1 + i // 28:02d}-{1 + i % 28:02d}T10:15:00", "duplicate": False, "passed": i < 60,
                 "r_net": 1.0 if i < 60 else -1.0, "gate": snap, "own": {**snap, "range_ratio": 1 + i / 10}} for i in range(120)]
        d = Doc()
        _performance_section(d, rows, {("backtest:sweep_proxy", "NSE futures")})
        tables = {p[1][0]: p[2] for p in d.parts if p[0] == "t"}
        self.assertEqual([r[1] for r in tables["Regime"]], ["120"])
        self.assertEqual([r[:2] for r in tables["Rules"]], [["Passed every rule", "60"], ["Rejected, only followed", "60"]])
        self.assertEqual([(r[1], r[4]) for r in tables["RangeRatio"]], [("20", "+1.00")] * 3)

    def test_stale_bars_are_reported_not_used(self):
        store_nifty(self.db, end=date(2026, 12, 10))
        lab = self.builder().futures(journal())
        self.assertIsNone(lab["gate"])
        self.assertIsNone(lab["rebuilt"])
        self.assertIn("stale bars (last 2026-12-10)", lab["missing"])

    def test_no_bars_at_all(self):
        from backend.marketdata import ensure_marketdata_tables
        ensure_marketdata_tables()
        for rec in (journal(), journal(segment="mcx", symbol="GOLDM", exchange="MCX", signal_ts="2026-12-15T11:00:00")):
            lab = self.builder().futures(rec)
            self.assertIsNone(lab["rebuilt"])
            self.assertIn("no bars", lab["missing"])

    def fill(self):
        """A small app database: journal trades, one live and one shadow spread, two backtest runs."""
        from backend.backtest import engine
        from backend.journal.store import add_records, list_records, update_record
        from backend.options import spread_v2, spreads
        from backend.signals.market_context import clear_cache, nifty_regime_on
        store_nifty(self.db)
        clear_cache()
        from tests.test_signals import trading_days
        rows = []
        for i, d in enumerate(trading_days(date(2026, 12, 17), 18)):
            iso = d.isoformat()
            for j, setup in enumerate(("breakout", "sweep_range")):
                rows.append(journal(signal_date=iso, entry_date=iso, signal_ts=f"{iso}T1{j}:15:00", setup=setup, regime=nifty_regime_on(iso),
                                    rule_version=self.live()))
        rows[0]["regime"] = "HIGH_VOL" if rows[0]["regime"] != "HIGH_VOL" else "SIDEWAYS"        # one wrong record
        rows[2].update(decision="soft_rejected", reject_reason="breakout long not allowed in SIDEWAYS (regime fit 0)")
        rows[4].update(decision="soft_rejected", reject_reason="breakout long not allowed in SIDEWAYS; volume 1.1x < 2.0x")
        add_records(rows)
        for k, r in enumerate(sorted(list_records(), key=lambda x: x["id"])):
            update_record(r["id"], {"track_status": "closed", "exit_reason": "target", "pnl_r": 1.5 if k % 3 else -1.0, "exit_ts": r["signal_ts"]})
        spreads.ensure_table()
        spread_v2.ensure_table()
        legs = [{"side": "short", "type": "PE", "strike": 23000, "price": 60.0}, {"side": "long", "type": "PE", "strike": 22800, "price": 20.0}]
        base = ("NIFTY", "2026-12-15", "2026-12-23", "bull_put", json.dumps(legs), 40.0, 200, 65, 1)
        with self.db.get_db() as conn:
            conn.execute("INSERT INTO option_spreads (symbol, signal_date, expiry, strategy, legs, credit, width, lot_size, lots, regime, signal_ts, "
                         "direction, status, pnl_points, pnl_r) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (*base, nifty_regime_on("2026-12-15"), "2026-12-15T11:15:00", "up", "closed", 20.0, 1.0))
            conn.execute("INSERT INTO option_spreads_shadow (symbol, signal_date, expiry, strategy, legs, credit, width, lot_size, lots, book, variant, "
                         "signal_ts, regime, direction, status) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                         (*base, "v2_2h_daily", "2h_daily", "2026-12-15T11:15:00", "TREND_UP", "up", "open"))
        engine.ensure_tables()
        trades = [{"symbol": "RELIANCE", "signal_ts": r["signal_ts"], "setup": "breakout", "direction": "long", "regime": r["regime"], "status": "closed",
                   "decision": "passed", "entry": 100.0, "stop": 98.0, "pnl_r": 0.5, "shortlisted": True} for r in rows[2:]]
        with self.db.get_db() as conn:
            for rs in ("current", "regime_min_slope"):
                conn.execute("INSERT INTO rule_backtests (segment, rule_set, rule_version, start_date, end_date, status, trades) VALUES (?,?,?,?,?,?,?)",
                             ("stock_futures_proxy", rs, self.live(), "2026-11-01", "2026-12-17", "done", json.dumps(trades)))

    def test_report_leaves_the_app_untouched(self):
        from backend.regime_lab.__main__ import run
        self.fill()
        path = self.db.get_db_path()
        before, files = digest(path), sorted(p.name for p in Path(path).parent.iterdir())
        with tempfile.TemporaryDirectory() as out, mock.patch("backend.db.get_db", side_effect=AssertionError("the report opened the app's database")):
            run(path, out, say=lambda *_: None)
            text = (Path(out) / "regime-report.md").read_text()
            page = (Path(out) / "regime-report.html").read_text()
            wrong = (Path(out) / "mismatches.csv").read_text().splitlines()
            with sqlite3.connect(Path(out) / "regime_research.db") as conn:
                n = conn.execute("SELECT count(*) FROM labels").fetchone()[0]
            conn.close()
        self.assertEqual(digest(path), before)
        self.assertEqual(sorted(p.name for p in Path(path).parent.iterdir()), files)
        self.assertEqual(n, 36 + 2 + 34)
        self.assertEqual(len(wrong) - 1, 1)                           # exactly the record saved wrong on purpose
        for part in ("1. Data quality", "2. Results by regime", "3. When the detectors disagree", "4. Today's rules", "5. MCX by commodity",
                     "regime_min_slope", "Verdict"):
            self.assertIn(part, text)
            self.assertIn(part.replace("'", "&#x27;"), page)
        self.assertNotIn("nan", text.lower().replace("nance", ""))

    def test_low_match_rate_blocks_the_verdict(self):
        from backend.regime_lab.__main__ import run
        self.fill()                                                   # one wrong record in 36 = 97.2%
        with tempfile.TemporaryDirectory() as out:
            run(self.db.get_db_path(), out, backtests=False, say=lambda *_: None)
            text = (Path(out) / "regime-report.md").read_text()
        self.assertIn("97.2%", text)
        self.assertIn("no conclusion, match rate too low", text)
        self.assertNotIn("passes every check", text)

    def test_only_regime_rejections_are_eligible(self):
        from backend.regime_lab.collect import _eligible
        self.assertTrue(_eligible({"decision": "shortlisted"}))
        self.assertTrue(_eligible({"decision": "soft_rejected", "reject_reason": "breakout long not allowed in SIDEWAYS (regime fit 0)"}))
        self.assertTrue(_eligible({"decision": "soft_rejected", "reject_reason": "long breakout blocked in SIDEWAYS (blocked_setups)"}))
        self.assertFalse(_eligible({"decision": "soft_rejected", "reject_reason": "breakout long not allowed in SIDEWAYS; volume 1.1x < 2.0x"}))
        self.assertFalse(_eligible({"decision": "near_miss"}))


class LiveScanTests(OffDec29On, LineUpBeforeDec21, DailyModel, IsolatedStateTestCase, unittest.TestCase):
    def test_rebuilds_what_a_real_mcx_scan_saved_after_a_roll(self):
        """The real scan writes the journal; the report rebuilds the same regime although later bars are stored by then."""
        from backend.journal.store import list_records
        from backend.marketdata.candles import save_candles
        from backend.regime_lab.collect import Builder
        from backend.regime_lab.reader import Reader
        from backend.signals.fno import run_hourly_scan
        from tests.test_fno_scan import FakeQuoteKite
        store_rolled_silverm(self.db, hourly(falling_legs())[:408], "2026-10-26")
        run_hourly_scan("mcx", now=datetime(2026, 10, 27, 16, 5), client=FakeQuoteKite())
        recs = list_records()
        self.assertTrue(recs)
        later = datetime(2026, 10, 27, 16, 0)
        save_candles(701, "60minute", [{"date": (later + timedelta(hours=i)).isoformat(), "open": 9, "high": 9, "low": 1, "close": 1, "volume": 1}
                                       for i in range(6)])
        save_candles(701, "day", [{"date": f"2026-10-{d}T00:00:00", "open": 9, "high": 9, "low": 1, "close": 1, "volume": 1} for d in (27, 28)])
        r = Reader(self.db.get_db_path())
        self.addCleanup(r.close)
        for rec in recs:
            lab = Builder(r).futures(rec)
            self.assertTrue(lab["exact_rules"])
            self.assertEqual(lab["rebuilt"], rec["regime"])


class ScoreTests(unittest.TestCase):
    def rows(self, rs, per_day=1, start=date(2026, 1, 1)):
        return [{"signal_ts": f"{start + timedelta(days=i // per_day)}T10:15:00", "r": r} for i, r in enumerate(rs)]

    def test_numbers(self):
        from backend.regime_lab.stats import drawdown, stats
        self.assertEqual(drawdown([1, -1, -1, 3, -1]), 2)
        self.assertEqual(drawdown([-1, -1]), 2)
        s = stats(self.rows([1, -1, 2, -1]))
        self.assertEqual((s["n"], s["days"], s["win_pct"], s["avg"], s["pf"]), (4, 4, 50, 0.25, 1.5))
        self.assertEqual(s["halves"], (0.0, 0.5))
        self.assertIsNone(s["range"])

    def test_many_trades_on_few_days_are_not_enough(self):
        from backend.regime_lab.stats import stats
        self.assertEqual(stats(self.rows([1] * 29))["status"], "insufficient")
        self.assertEqual(stats(self.rows([1] * 99))["status"], "watch")
        self.assertEqual(stats(self.rows([1] * 200, per_day=20))["status"], "watch")       # 10 days
        self.assertEqual(stats(self.rows([1] * 120, per_day=2))["status"], "evaluate")

    def test_checklist(self):
        from backend.regime_lab.stats import checklist
        cond = lambda r: r["signal_ts"][8:10] < "16"          # noqa: E731
        base = self.rows([1, -1] * 60)
        good = self.rows([1.5, -1] * 60)
        self.assertTrue(all(checklist(good, base, cond).values()))
        lucky = self.rows([-0.1] * 115 + [10] * 5)
        c = checklist(lucky, base, cond)
        self.assertFalse(c["positive without the best five"])
        self.assertFalse(c["positive in both halves"])
        self.assertFalse(checklist([], base, cond)["100+ trades"])


class PermissionTests(unittest.TestCase):
    """The report's copy of the regime gate agrees with the live engine's."""

    def test_same_answers_as_the_live_rules(self):
        from backend.decision.config import get_config
        from backend.regime_lab.permissions import allowed
        from backend.signals.setups import block_matches
        for seg in ("index_futures", "mcx"):
            blocks = (get_config().instrument(seg).model_extra or {}).get("blocked_setups") or []
            for label, perms in get_config().global_.permissions.items():
                for d in ("long", "short"):
                    row = {"group": "MCX" if seg == "mcx" else "NSE futures", "source": "journal", "segment": seg, "symbol": "X", "setup": "breakout",
                           "direction": d, "htf": 1.0 if d == "long" else -1.0, "gate": {"trend": None}}
                    rule = perms.get("breakout")
                    want = bool(rule and d in rule.directions) and not any(block_matches(b, "breakout", "breakout", d, label, "X") for b in blocks)
                    want = want or (seg == "mcx" and d == "short" and label == "HIGH_VOL")
                    self.assertEqual(allowed(row, label), want, (seg, label, d))

    def test_spreads_and_sweeps(self):
        from backend.regime_lab.permissions import allowed
        sp = {"group": "Option spreads", "source": "option_spreads", "setup": "bull_put", "direction": "up"}
        self.assertTrue(allowed(sp, "MODERATE_UP"))
        self.assertFalse(allowed(sp, "HIGH_VOL"))
        self.assertTrue(allowed({**sp, "setup": "iron_condor"}, "SIDEWAYS"))
        self.assertIsNone(allowed({**sp, "source": "option_spreads_shadow"}, "SIDEWAYS"))
        sw = {"group": "MCX", "source": "journal", "segment": "mcx", "symbol": "GOLDM", "setup": "sweep_range", "direction": "long"}
        self.assertTrue(allowed(sw, "SIDEWAYS"))
        self.assertFalse(allowed(sw, "STRONG_UP"))


class IsolationTests(unittest.TestCase):
    def test_nothing_in_the_app_uses_it(self):
        for p in (ROOT / "backend").rglob("*.py"):
            if "regime_lab" not in p.parts:
                self.assertIsNone(re.search(r"\bregime_lab\b", p.read_text(encoding="utf-8")), str(p))

    def test_it_never_imports_a_scan_or_the_ai_panel(self):
        banned = ("fno", "panel", "scheduler", "tracker", "telegram", "notify")
        for p in (ROOT / "backend" / "regime_lab").glob("*.py"):
            for node in ast.walk(ast.parse(p.read_text())):
                names = [node.module or ""] if isinstance(node, ast.ImportFrom) else [a.name for a in node.names] if isinstance(node, ast.Import) else []
                for n in names:
                    self.assertFalse(set(n.split(".")) & set(banned), (p.name, n))


if __name__ == "__main__":
    unittest.main()
