"""MCX roll stitching (live fix) and the regime-model experiments (asked 1 Dec 2026):
4H regime from completed 4H bars, the daily chart as background, a 3-day time stop, and the
replay comparing rule sets."""

import unittest
from datetime import date, datetime
from unittest import mock

from tests._support import OffDec29On, LineUpBeforeDec21, IsolatedStateTestCase
from tests.test_mcx_trend import falling_legs, hourly
from tests.test_signals import make_bars


def bar(ts, c, v=1000):
    return {"ts": ts, "open": c, "high": c + 1, "low": c - 1, "close": c, "volume": v, "oi": 5}


from tests.test_mcx_trend import DailyModel


class JoinTests(unittest.TestCase):
    def test_older_bars_shifted_to_the_newer_contract(self):
        from backend.marketdata.stitch import join
        older = [bar(f"2026-11-2{d}T10:00:00", 100 + d) for d in range(0, 6)]      # 20..25 Nov
        newer = [bar(f"2026-11-2{d}T10:00:00", 150 + d) for d in range(4, 9)]      # 24..28 Nov, +50
        out, shift = join(newer, older, "OLDFUT")
        self.assertEqual(shift, 50)                                                # at the last common hour (25 Nov)
        self.assertEqual([b["ts"][:10] for b in out],
                         [f"2026-11-2{d}" for d in range(0, 9)])
        self.assertEqual([b["close"] for b in out[:5]], [150, 151, 152, 153, 154])  # shifted older bars
        self.assertEqual(out[0]["contract"], "OLDFUT")
        self.assertEqual(out[5:], newer[1:])                                        # newer bars untouched

    def test_no_overlap_no_join(self):
        from backend.marketdata.stitch import join
        newer = [bar("2026-11-28T10:00:00", 1)]
        out, shift = join(newer, [bar("2026-11-20T10:00:00", 2)])
        self.assertIsNone(shift)
        self.assertEqual(out, newer)


def store_rolled_silverm(db, h, daily_end, keep_new=80, keep_old=None, premium=500.0):
    """Old contract (expires 29 Oct) holds the liquid history; the new one only its last ``keep_new`` bars."""
    from backend.marketdata import ensure_marketdata_tables
    from backend.marketdata.candles import save_candles
    ensure_marketdata_tables()
    with db.get_db() as conn:
        for tok, sym, exp in ((700, "SILVERM26OCTFUT", "2026-10-29"), (701, "SILVERM27FEBFUT", "2027-02-26")):
            conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         (tok, "MCX", "MCX-FUT", sym, "SILVERM", "FUT", exp, 0, 5, 1.0, "2026-10-27"))
    keep_old = keep_old or len(h) - 18
    save_candles(700, "60minute", [{**b, "date": b["ts"]} for b in h[:keep_old]])
    save_candles(701, "60minute", [{**b, "date": b["ts"], **{f: b[f] + premium for f in ("open", "high", "low", "close")}}
                                   for b in h[-keep_new:]])
    daily = make_bars([150000 * 0.998 ** i for i in range(300)], end=date(2026, 10, 1))
    daily += make_bars([daily[-1]["close"] * 0.997 ** i for i in range(1, 45)], end=date(2026, 11, 24))
    save_candles(701, "day", [{**b, "date": b["ts"]} for b in daily if b["ts"][:10] <= daily_end])


class RollStitchLiveTests(OffDec29On, LineUpBeforeDec21, DailyModel, IsolatedStateTestCase, unittest.TestCase):
    def test_trend_short_found_right_after_a_roll(self):
        """1 Dec 2026: GOLDM was rejected with "only 45 4H bars" after its roll. With the previous
        contract stitched in front, the freshly rolled contract signals like a long-listed one."""
        from backend.journal.store import ensure_journal_table
        from backend.signals.fno import run_hourly_scan
        from tests.test_fno_scan import FakeQuoteKite
        h = hourly(falling_legs())[:408]                       # last bar = the 27 Oct 15:00 trigger
        store_rolled_silverm(self.db, h, "2026-10-26")
        from backend.signals import fno
        with mock.patch.object(fno, "evaluate", wraps=fno.evaluate) as ev:
            res = run_hourly_scan("mcx", now=datetime(2026, 10, 27, 16, 5), client=FakeQuoteKite())
        self.assertEqual(res["status"], "ok", res)
        live_calls = [c for c in ev.call_args_list if c.kwargs.get("htf_mode") is None]   # not the near-miss pass
        self.assertEqual({c.kwargs.get("selection_mode") for c in live_calls}, {None})   # MCX stays strict
        self.assertEqual(res["shortlisted"], ["SILVERM"])
        ensure_journal_table()
        with self.db.get_db() as conn:
            row = dict(conn.execute("SELECT * FROM trade_journal WHERE setup = 'mcx_trend'").fetchone())
        self.assertEqual(row["instrument_token"], 701)                       # traded on the new contract...
        self.assertAlmostEqual(row["entry"], h[-1]["close"] + 500, places=2)  # ...at its own price

    def test_contracts_history_survives_the_master_refresh(self):
        from backend.marketdata.instruments import refresh_instruments
        from backend.marketdata.stitch import contracts_before

        class Kite:
            def instruments(self, ex):
                if ex == "NFO":
                    return [{"segment": "NFO-FUT", "name": f"S{i}", "instrument_token": i, "tradingsymbol": f"S{i}FUT",
                             "expiry": date(2026, 12, 29)} for i in range(120)]
                if ex == "MCX":
                    return [{"segment": "MCX-FUT", "name": "GOLDM", "instrument_token": 900 + m, "exchange": "MCX",
                             "tradingsymbol": f"GOLDM{m}FUT", "expiry": date(2026, m, 5)} for m in self.months]
                return []
        k = Kite()
        k.months = (12,)
        refresh_instruments(k)
        k.months = ()                                            # December contract gone from the dump
        refresh_instruments(k)
        self.assertEqual([c["tradingsymbol"] for c in contracts_before("GOLDM", "2027-01-05")], ["GOLDM12FUT"])


class CompletedBarsTests(unittest.TestCase):
    def test_forming_4h_bar_is_left_out(self):
        from backend.signals.mcx_engine import completed
        day = "2026-11-24"                                      # winter session 09:00–23:55
        h = [bar(f"{day}T{hh:02d}:00:00", 100 + hh) for hh in (9, 10, 11, 12, 13, 14)]
        self.assertEqual([b["ts"][11:16] for b in completed(h, 4)], ["09:00"])            # 13:00 bar still forming
        h += [bar(f"{day}T{hh:02d}:00:00", 100 + hh) for hh in range(15, 24)]
        self.assertEqual([b["ts"][11:16] for b in completed(h, 4)], ["09:00", "13:00", "17:00", "21:00"])   # 21:00–23:55 done


class RegimeAndDailyContextTests(unittest.TestCase):
    def test_regime_timeframe(self):
        from backend.signals.mcx_engine import regime_for, settings
        h = hourly(falling_legs(n=700))
        daily = make_bars([150000 * 0.998 ** i for i in range(260)], end=date(2026, 11, 23))
        self.assertEqual(regime_for(settings({}), daily, h)["timeframe"], "day")
        r = regime_for(settings({"regime_timeframe": "4h"}), daily, h)
        self.assertEqual(r["timeframe"], "4h")
        self.assertNotIn("daily bars", r.get("reason", ""))
        self.assertEqual(r["daily"]["regime"], regime_for(settings({}), daily, h)["regime"])
        short = regime_for(settings({"regime_timeframe": "4h"}), daily, h[:120])
        self.assertEqual(short["regime"], "UNSTABLE")
        self.assertIn("4H bars", short["reason"])

    def run_ctx(self, daily_regime, adx_value, direction="long"):
        from backend.signals import mcx_engine
        st = mcx_engine.settings({"regime_timeframe": "4h", "daily_context": {"enabled": True}})
        c = {"direction": direction, "valid": True, "trackable": True, "stages": []}
        with mock.patch.object(mcx_engine, "adx", return_value=[adx_value]):
            mcx_engine.apply_daily_context([c], st, {"timeframe": "4h", "daily": daily_regime}, [{}])
        return c

    def test_strong_daily_trend_against_blocks(self):
        c = self.run_ctx({"regime": "STRONG_DOWN"}, 34)
        self.assertFalse(c["valid"])
        self.assertTrue(c["trackable"])                          # still journaled / shadow-tracked
        self.assertIn("strongly against", c["reject_reason"])

    def test_other_daily_trend_against_is_half_risk(self):
        for reg, a in (({"regime": "STRONG_DOWN"}, 26), ({"regime": "MODERATE_DOWN"}, 22),
                       ({"regime": "HIGH_VOL", "trend": "down"}, 40)):
            c = self.run_ctx(reg, a)
            self.assertTrue(c["valid"], reg)
            self.assertEqual(c["context_risk_mult"], 0.5, reg)

    def test_with_or_no_daily_trend_full_risk(self):
        for reg in ({"regime": "STRONG_UP"}, {"regime": "SIDEWAYS"}):
            c = self.run_ctx(reg, 40)
            self.assertTrue(c["valid"])
            self.assertNotIn("context_risk_mult", c)
        self.assertNotIn("context_risk_mult", self.run_ctx({"regime": "STRONG_UP"}, 40, direction="short") | {})

    def test_off_for_the_daily_regime_and_when_disabled(self):
        from backend.signals import mcx_engine
        c = {"direction": "long", "valid": True}
        mcx_engine.apply_daily_context([c], mcx_engine.settings({"daily_context": {"enabled": True}}),
                                       {"timeframe": "day", "daily": {"regime": "STRONG_DOWN"}}, [{}])
        self.assertEqual(c, {"direction": "long", "valid": True})


class RuleSetTests(IsolatedStateTestCase, unittest.TestCase):
    def test_experiments_change_only_mcx(self):
        from backend.decision.config import available_rule_sets, get_config, use_config
        live = get_config()
        self.assertTrue(live.instrument("mcx").time_stop)                     # live since 2 Dec 2026
        m = live.instrument("mcx")                                            # 4H regime live since 7 Dec 2026
        self.assertEqual((m.model_extra or {}).get("regime_timeframe"), "4h")
        self.assertTrue((m.model_extra or {})["daily_context"]["enabled"])
        self.assertEqual(m.context_must_not_oppose, [])
        sets = available_rule_sets()
        for name, tf, daily_ctx in (("mcx_daily_3d", None, None), ("mcx_daily_regime", None, None),
                                    ("mcx_4h", "4h", None), ("mcx_4h_daily", "4h", True)):
            with use_config(sets[name]):
                cfg = get_config()
                m = cfg.instrument("mcx")
                self.assertTrue(m.time_stop, name)
                self.assertEqual(m.hold_trading_days, 3, name)
                self.assertEqual((m.model_extra or {}).get("regime_timeframe"), tf, name)
                self.assertEqual(((m.model_extra or {}).get("daily_context") or {}).get("enabled"), daily_ctx, name)
                self.assertEqual(m.context_must_not_oppose, ["day"] if tf is None else [], name)
                self.assertEqual(m.exit_management, live.instrument("mcx").exit_management, name)   # 1.5 ATR trail kept
                for seg in ("stock_futures", "index_futures", "cash_swing"):
                    self.assertEqual(cfg.instrument(seg), live.instrument(seg), (name, seg))

    def test_replay_compares_rule_sets_with_a_three_day_time_stop(self):
        from backend.mcx_replay import replay, summary
        from backend.signals.fno import exchange_days_after
        from tests.test_mcx_trend import store_silverm
        from tradingagents.utils.market_calendar import MCX
        store_silverm(self.db, hourly(falling_legs()), "2026-11-24")
        sets = ("new", "mcx_daily_3d", "mcx_4h", "mcx_4h_daily")
        from backend.decision.config import available_rule_sets, use_config
        import tempfile
        import yaml
        from backend.tuned import apply
        raw = apply(yaml.safe_load(available_rule_sets()["mcx_daily_regime"].read_text()),
                    {"instruments.mcx.trend_pullback.enabled": True})            # off live since 29 Dec 2026
        temp = tempfile.NamedTemporaryFile("w", suffix=".yaml")
        self.addCleanup(temp.close)
        yaml.safe_dump(raw, temp)
        temp.flush()
        with use_config(temp.name):   # "new" = the daily model this test was built on
            res = replay(date(2026, 10, 20), ["SILVERM"], today=date(2026, 11, 24), rule_sets=sets)
            summ = summary(res)
        self.assertEqual(set(summ), set(sets))
        self.assertTrue([r for r in res["signals"] if r["rule_set"] == "new"])
        for r in res["signals"]:
            self.assertIn(r["session"], ("day", "US evening"))
        for r in (r for r in res["signals"] if r["rule_set"] == "mcx_daily_3d" and r.get("exit_ts")):
            last = exchange_days_after(MCX, date.fromisoformat(r["signal_ts"][:10]).fromordinal(
                date.fromisoformat(r["signal_ts"][:10]).toordinal() - 1), 3)[-1]
            self.assertLessEqual(str(r["exit_ts"])[:10], last.isoformat(), r)
        four_h = [r for r in res["signals"] if r["rule_set"] == "mcx_4h"]
        self.assertTrue(all(r["regime_timeframe"] == "4h" for r in four_h))


if __name__ == "__main__":
    unittest.main()
