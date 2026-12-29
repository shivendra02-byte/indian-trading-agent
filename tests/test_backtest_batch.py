"""All-setups backtest (4 Dec 2026): the batch runner, the one-file Excel report, the NR7
backtest segment, NR7 as shadow and the read-only scan report. Synthetic data, no network."""

import unittest
import zipfile
from datetime import date, datetime
from unittest import mock
from xml.etree import ElementTree as ET

from tests._support import IsolatedStateTestCase, RetiredDec22On
from tests.test_nr7 import h, nr7_daily
from tests.test_signals import make_bars


def _trade(key, r, day, shortlisted=True, setup="pullback"):
    from backend.backtest.batch import _trade as make
    return make(key, symbol="AAA", setup=setup, direction="long", signal_ts=f"{day}T10:15:00",
                exit_ts=f"{day}T14:15:00", exit_reason="target" if r > 0 else "stop", regime="STRONG_UP",
                pnl_r=r, shortlisted=shortlisted)


class WorkbookTests(IsolatedStateTestCase, unittest.TestCase):
    def test_workbook_is_a_valid_xlsx_with_every_sheet(self):
        from backend.backtest import batch
        jobs = [{"key": "cash_swing", "label": "Cash swing", "status": "done",
                 "headline": batch.stats([_trade("cash_swing", 2.0, "2026-01-05"), _trade("cash_swing", -1, "2026-03-05")]),
                 "period": None, "all_signals": {"trades": 3}},
                {"key": "mcx", "label": "MCX & <gold>", "status": "error", "error": "no data"}]
        rows = [_trade("cash_swing", 2.0, "2026-01-05"), _trade("cash_swing", -1, "2026-03-05"),
                _trade("cash_swing", 0.5, "2026-03-06", shortlisted=False)]
        sheets = batch.build_sheets(jobs, rows, {"cash_swing": {"limitations": ["spot proxy"], "run_id": 7},
                                                 "mcx": {"error": "no data"}},
                                    date(2026, 1, 1), date(2026, 6, 30), date(2026, 3, 1))
        path = f"{self.home.name}/out.xlsx"
        batch.write_workbook(path, sheets)
        with zipfile.ZipFile(path) as z:
            names = z.namelist()
            wb = ET.fromstring(z.read("xl/workbook.xml"))
            for n in names:
                if n.endswith(".xml") or n.endswith(".rels"):
                    ET.fromstring(z.read(n))            # every part is well-formed XML
            summary = z.read("xl/worksheets/sheet1.xml").decode()
            trades = z.read("xl/worksheets/sheet8.xml").decode()
        sheet_names = [s.get("name") for s in wb.iter("{http://schemas.openxmlformats.org/spreadsheetml/2006/main}sheet")]
        self.assertEqual(sheet_names, ["Summary", "Train vs test", "By year", "By regime", "By setup", "By exit",
                                       "How far trades got", "Trades", "Notes"])
        self.assertIn("Cash swing", summary)
        self.assertIn("MCX &amp; &lt;gold&gt;", summary)       # escaped
        self.assertIn("error: no data", summary)
        self.assertEqual(trades.count("<row "), 4)            # header + 3 trades
        period = dict((r[1], r[2]) for r in sheets[1][1][1:] if r[0] == "Cash swing")
        self.assertEqual(period, {"train (before 2026-03-01)": 1, "test (from 2026-03-01)": 1})

    def test_stats(self):
        from backend.backtest.batch import stats
        s = stats([_trade("x", 2.0, "2026-01-05"), _trade("x", -1.0, "2026-01-06"), _trade("x", -1.0, "2026-01-07")])
        self.assertEqual((s["trades"], s["total_r"], s["profit_factor"], s["max_drawdown_r"]), (3, 0.0, 1.0, 2.0))
        self.assertEqual(stats([]), {"trades": 0})


class BatchRunTests(RetiredDec22On, IsolatedStateTestCase, unittest.TestCase):
    def test_every_job_runs_one_failure_does_not_stop_the_rest_and_one_file_is_made(self):
        from backend.backtest import batch
        calls = []

        def rule(key, start, end, split, progress):
            calls.append(key)
            if key == "sector_leaders":
                raise RuntimeError("not enough history")
            return [_trade(key, 1.0, "2026-02-02"), _trade(key, -1.0, "2026-04-02", shortlisted=False)], {"run_id": 3}

        def other(start, end, split, progress):
            calls.append("other")
            return [_trade("mcx", 0.5, "2026-02-03")], {"limitations": ["short history"]}

        with mock.patch.object(batch, "_run_rule", rule), mock.patch.object(batch, "_run_mcx", other), \
                mock.patch.object(batch, "_run_spreads", other), mock.patch.object(batch, "_run_spreads_v2", other), \
                mock.patch.object(batch, "_run_momentum", other), mock.patch.object(batch, "_run_rsi_fade_mcx", other), \
                mock.patch.dict("os.environ", {"TRADINGAGENTS_EXPORT_DIR": self.home.name}):
            batch.ensure_table()
            with self.db.get_db() as conn:
                bid = conn.execute("INSERT INTO backtest_batches (status) VALUES ('running')").lastrowid
            keys = [k for k, _ in batch.JOBS]
            out = batch.run_batch(bid, date(2026, 1, 1), date(2026, 6, 30), date(2026, 3, 1), keys)
            got = batch.get_batch(bid)
            path = batch.file_path(bid)
        self.assertEqual(len(calls), len(keys))
        self.assertEqual((out["jobs_done"], out["jobs_failed"]), (len(keys) - 1, 1))
        self.assertEqual(got["status"], "done")
        self.assertTrue(got["file_ready"])
        self.assertTrue(path.endswith("-20260101-20260630.xlsx"))
        cash = next(j for j in got["jobs"] if j["key"] == "cash_swing")
        self.assertEqual(cash["headline"]["trades"], 1)            # shortlisted only
        self.assertEqual(cash["all_signals"]["trades"], 2)
        self.assertEqual(cash["period"]["train"]["trades"], 1)
        self.assertEqual(next(j for j in got["jobs"] if j["key"] == "sector_leaders")["status"], "error")

    def test_validation_and_restart_recovery(self):
        from backend.backtest import batch
        with self.assertRaises(ValueError):
            batch.start_batch(date(2026, 6, 1), date(2026, 1, 1))
        with self.assertRaises(ValueError):
            batch.start_batch(date(2026, 1, 1), date(2026, 6, 1), split=date(2026, 7, 1))
        with self.assertRaises(ValueError):
            batch.start_batch(date(2026, 1, 1), date(2026, 6, 1), only=["nope"])
        batch.ensure_table()
        with self.db.get_db() as conn:
            bid = conn.execute("INSERT INTO backtest_batches (status) VALUES ('running')").lastrowid
        batch.recover_interrupted()
        self.assertEqual(batch.get_batch(bid)["status"], "interrupted")

    def test_covers_every_trading_setup(self):
        from backend.backtest import batch
        keys = {k for k, _ in batch.JOBS}
        self.assertTrue({"sector_leaders", "stock_futures_proxy", "index_futures_proxy", "mcx",
                         "option_spreads", "spreads_v2", "momentum"} <= keys)
        # 14 Dec 2026: retired books are no longer in the batch
        self.assertFalse(keys & batch.RETIRED)

    def test_stock_futures_setups_are_left_out_unless_asked_for(self):
        """16 Dec 2026: the setups on every F&O stock's 1H bars take too long for the every-setup run."""
        slow = {"stock_futures_proxy"}   # the RSI fade (22 Dec) and the sweep (23 Dec 2026) are retired
        from backend.backtest import batch, engine
        started = []
        with mock.patch.object(batch, "threading") as th:
            for only in (None, ["stock_futures_proxy"]):
                bid = batch.start_batch(date(2026, 1, 1), date(2026, 6, 1), only=only)
                started.append({j["key"] for j in batch.get_batch(bid)["jobs"]})
                with batch.get_db() as conn:
                    conn.execute("UPDATE backtest_batches SET status = 'done'")
            self.assertTrue(th.Thread.called)
        self.assertEqual(started[0], {k for k, _ in batch.JOBS} - slow)
        self.assertTrue({"mcx", "rsi_fade_mcx", "option_spreads", "momentum"} <= started[0])
        self.assertEqual(started[1], {"stock_futures_proxy"})
        self.assertTrue(slow <= set(engine.SEGMENTS))                  # still offered on their own
        notes = dict(batch.build_sheets([], [], {}, date(2026, 1, 1), date(2026, 6, 1), None))["Notes"]
        self.assertTrue(any("take too long: Stock futures 1H" in str(r[1]) for r in notes))


class Nr7BacktestTests(IsolatedStateTestCase, unittest.TestCase):
    def test_nr7_day_triggers_on_the_next_session_and_is_followed(self):
        from backend.backtest.engine import Funnel, run_nr7
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        daily = nr7_daily(n=120, last_volume=20_000_000)
        save_candles(501, "day", [{**b, "date": b["ts"]} for b in daily])
        hi = daily[-1]["high"]
        before = [{**h(f"2026-11-{d}T{t}:00", 100), "volume": 1000} for d in ("18", "19", "20")
                  for t in ("09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15")]
        after = [h("2026-11-23T09:15:00", hi + 0.3), h("2026-11-23T10:15:00", hi + 0.4)] + \
                [h(f"2026-11-23T{t}:00", hi + 6) for t in ("11:15", "12:15", "13:15", "14:15", "15:15")]
        save_candles(501, "60minute", [{**b, "volume": 1000, "date": b["ts"]} for b in before + after])
        nifty = make_bars([20000.0] * 300)
        funnel = Funnel()
        trades = run_nr7(date(2026, 11, 20), date(2026, 11, 20), [{"symbol": "LIQ", "spot_token": 501}], nifty,
                         funnel=funnel)
        self.assertEqual(len(trades), 1, funnel.as_dict())
        t = trades[0]
        self.assertEqual((t["setup"], t["direction"], t["nr7_day"], t["shortlisted"]), ("nr7", "long", "2026-11-20", True))
        self.assertEqual(t["signal_ts"], "2026-11-23T09:15:00")
        self.assertEqual((t["status"], t["exit_reason"]), ("closed", "target"))
        self.assertGreater(t["pnl_r"], 1.5)
        self.assertIn("nr7_proxy", __import__("backend.backtest.engine", fromlist=["SEGMENTS"]).RETIRED_SEGMENTS)


class Nr7ShadowTests(IsolatedStateTestCase, unittest.TestCase):
    def test_nr7_is_shadow_and_its_watchlist_is_not_sent(self):
        from backend.decision.config import get_config
        from backend.signals import nr7
        from unittest import mock as _mock
        _real = nr7.settings
        _p = _mock.patch.object(nr7, "settings", lambda: {**_real(), "enabled": True})   # retired live 4 Dec 2026
        _p.start()
        self.addCleanup(_p.stop)
        self.assertTrue(get_config().global_.is_shadow("stock_futures", "nr7"))
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        ensure_marketdata_tables()
        with self.db.get_db() as conn:
            conn.executemany("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", [
                (256265, "NSE", "INDICES", "NIFTY 50", "NIFTY 50", "EQ", None, 0, 0, 0, "2026-11-20"),
                (501, "NSE", "NSE", "LIQ", "LIQ", "EQ", None, 0, 1, 0.05, "2026-11-20"),
                (601, "NFO", "NFO-FUT", "LIQ26DECFUT", "LIQ", "FUT", "2026-12-29", 0, 500, 0.05, "2026-11-20")])
        save_candles(501, "day", [{**b, "date": b["ts"]} for b in nr7_daily(last_volume=20_000_000)])
        with mock.patch.object(nr7, "send_watchlist") as send:
            out = nr7.run_shortlist(now=datetime(2026, 11, 20, 15, 50), notify=True)
        self.assertEqual(out["status"], "ok", out)
        send.assert_not_called()


class DiagReportTests(IsolatedStateTestCase, unittest.TestCase):
    def test_report_groups_rejections_and_reads_only(self):
        from backend.diag_scans import report
        from backend.signals.cash_swing import ensure_scan_tables
        ensure_scan_tables()
        with self.db.get_db() as conn:
            rid = conn.execute("INSERT INTO scan_runs (segment, signal_date, started_at, status, detail) "
                               "VALUES ('vcp', '2026-12-03', '2026-12-03T15:50', 'ok', '{}')").lastrowid
            conn.executemany("INSERT INTO scan_candidates (run_id, segment, signal_date, symbol, setup, direction, valid, "
                             "reject_reason) VALUES (?, 'vcp', '2026-12-03', ?, 'vcp', 'long', 0, ?)",
                             [(rid, "AAA", "trend template: close 12.5% below the 52-week high"),
                              (rid, "BBB", "trend template: close 30.1% below the 52-week high"),
                              (rid, "CCC", "no breakout")])
        text = report(days=7, books=["vcp", "cash_reversal"], today=date(2026, 12, 4))
        self.assertIn("== vcp ==", text)
        self.assertIn("runs: 1 on 1 day(s) (2026-12-03)", text)
        self.assertIn("rejected x2: trend template: close N% below the N-week high", text)
        self.assertIn("== cash_reversal ==\n  no runs in the period", text)


class SweepCountTests(unittest.TestCase):
    def test_mcx_and_the_sweep_are_counted_apart(self):
        """29 Dec 2026: both jobs stored "mcx", so the per-setup sheets showed 86 MCX trades instead of 69."""
        from datetime import date
        from unittest import mock
        from backend.backtest import batch
        sig = lambda shadow, setup: {"rule_set": "new", "taken": True, "pnl_r": 1.0, "shadow": shadow, "symbol": "GOLDM",   # noqa: E731
                                     "setup": setup, "direction": "long", "signal_ts": "2026-10-01T10:00", "exit_ts": "2026-10-02T10:00"}
        rows = [sig(False, "breakout"), sig(False, "breakout"), sig(True, "sweep_range")]
        with mock.patch("backend.mcx_replay.replay", lambda *a, **k: {"signals": rows}):
            taken = [*batch._run_mcx(date(2026, 1, 1), date(2026, 12, 1), None, None)[0],
                     *batch._run_rsi_fade_mcx(date(2026, 1, 1), date(2026, 12, 1), None, None)[0]]
        jobs = [{"key": k, "label": k, "status": "done"} for k in ("mcx", "rsi_fade_mcx")]
        sheet = dict(batch.build_sheets(jobs, taken, {}, date(2026, 1, 1), date(2026, 12, 1), date(2026, 6, 1)))["Train vs test"]
        self.assertEqual({r[0]: r[2] for r in sheet[1:] if r[1].startswith("test")}, {"mcx": 2, "rsi_fade_mcx": 1})

if __name__ == "__main__":
    unittest.main()
