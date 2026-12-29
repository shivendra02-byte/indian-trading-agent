"""Sector leaders (9 Dec 2026): sector / size-gate indices, the in-sector strength rank, the
pullback signal, the live context, the backtest runner and the shadow wiring. No network."""

from __future__ import annotations

import unittest
from datetime import date
from unittest import mock

from tests._support import OffDec29On, IsolatedStateTestCase
from tests.test_cash_lowvol_and_dip import dip_bars
from tests.test_signals import make_bars, uptrend


def index_bars(step=0.0015, end=date(2026, 11, 20), n=320):
    return make_bars(uptrend(n, step=step), end=end, wiggle=0.004)


def ctx(**kw):
    base = {"industry": "Information Technology", "sector_index": "NIFTY IT", "sector_regime": "STRONG_UP",
            "size_gates": [], "rs_sector": 6.0, "rs_nifty": 5.0, "rank": (1, 4)}
    return {**base, **kw}


class SignalTests(unittest.TestCase):
    def test_leader_in_a_trending_sector_signals(self):
        from backend.signals import sector_leaders as sl
        c = sl.candidate(dip_bars(), sl.settings(), context=ctx())
        self.assertTrue(c["valid"], c.get("reject_reason"))
        self.assertLess(c["stop"], c["pattern"]["dip_low"])
        self.assertAlmostEqual((c["target"] - c["entry"]) / (c["entry"] - c["stop"]), 2.5, places=1)
        self.assertEqual(c["pattern"]["sector_index"], "NIFTY IT")
        self.assertEqual(sum(c["factors"].values()), c["score"])

    def test_stop_goes_under_a_lower_low_on_the_signal_day(self):
        from backend.signals import sector_leaders as sl
        cfg, bars = sl.settings(), dip_bars()
        low = sl.candidate(bars, cfg, context=ctx())["pattern"]["dip_low"] * 0.995
        bars[-1] = {**bars[-1], "low": low}
        c = sl.candidate(bars, cfg, context=ctx())
        self.assertTrue(c["valid"], c.get("reject_reason"))
        self.assertLess(c["stop"], low)

    def test_sector_rules(self):
        from backend.signals import sector_leaders as sl
        cfg, bars = sl.settings(), dip_bars()
        why = lambda **kw: sl.candidate(bars, cfg, context=ctx(**kw))["reject_reason"]  # noqa: E731
        self.assertIn("not trending up (SIDEWAYS)", why(sector_regime="SIDEWAYS"))
        self.assertIn("not trending up", why(sector_regime="STRONG_DOWN"))
        self.assertTrue(sl.candidate(bars, cfg, context=ctx(sector_regime="MODERATE_UP"))["valid"])
        self.assertIn("NIFTY MIDCAP 100 not trending",
                      why(size_gates=[{"index": "NIFTY MIDCAP 100", "regime": "SIDEWAYS"}]))
        self.assertTrue(sl.candidate(bars, cfg, context=ctx(
            size_gates=[{"index": "NIFTY MIDCAP 100", "regime": "STRONG_UP"}]))["valid"])
        self.assertIn("weaker than NIFTY IT", why(rs_sector=-2.0))
        self.assertIn("rank 4 of 9", why(rank=(4, 9)))
        self.assertIn("no sector index", why(sector_index=None))
        self.assertIn("industry not known", sl.candidate(bars, cfg, context=None)["reject_reason"])

    def test_no_trigger_and_second_turn(self):
        from backend.signals import sector_leaders as sl
        cfg = sl.settings()
        self.assertIn("previous bar's high", sl.candidate(dip_bars(trigger=False), cfg, context=ctx())["reject_reason"])
        bars = dip_bars()
        prev = bars[-1]
        bars.append({"ts": "2026-11-23T00:00:00", "open": prev["close"], "high": prev["high"] * 1.01,
                     "low": prev["close"] * 0.999, "close": prev["high"] * 1.008, "volume": 1_000_000})
        self.assertFalse(sl.candidate(bars, cfg, context=ctx())["valid"])

    def test_relative_strength_and_rank(self):
        from backend.signals import sector_leaders as sl
        stock, idx = dip_bars(), index_bars()
        rs = sl.rs_at(stock, len(stock) - 1, 63, sl.closes_by_date(idx))
        self.assertGreater(rs, 0)                                            # stock rose faster than its index
        self.assertIsNone(sl.rs_at(stock, len(stock) - 1, 63, {}))           # no index data → no ranking
        self.assertEqual(sl.rank({"A": 1.0, "B": 5.0, "C": -2.0}), {"B": (1, 3), "A": (2, 3), "C": (3, 3)})

    def test_find_all_uses_the_context_of_each_day(self):
        from backend.signals import sector_leaders as sl
        bars = dip_bars()
        last = bars[-1]["ts"][:10]
        found = sl.find_all(bars, sl.settings(), lambda d: ctx() if d == last else ctx(sector_regime="SIDEWAYS"))
        self.assertEqual([f["s"] for f in found], [len(bars) - 1])


class SectorDataTests(IsolatedStateTestCase, unittest.TestCase):
    def _instruments(self, names):
        from backend.db import get_db
        from backend.marketdata.store import ensure_marketdata_tables
        ensure_marketdata_tables()
        with get_db() as conn:
            for i, n in enumerate(names, 1):
                conn.execute("INSERT INTO instruments (instrument_token, exchange, segment, tradingsymbol, name, "
                             "instrument_type, expiry, strike, lot_size, tick_size, refreshed_on) "
                             "VALUES (?,?,?,?,?,?,?,?,?,?,?)", (900 + i, "NSE", "INDICES", n, n, "EQ", None, 0, 0, 0,
                                                              "2026-12-09"))

    def test_resolve_takes_the_first_name_found_and_lists_the_missing(self):
        from backend.marketdata import sectors
        self._instruments(["NIFTY IT", "NIFTY BANK", "NIFTY MIDCAP 100"])
        r = sectors.resolve()
        self.assertEqual(r["industries"]["Information Technology"]["index"], "NIFTY IT")
        self.assertEqual(r["industries"]["Financial Services"]["index"], "NIFTY BANK")   # FIN SERVICE not listed
        self.assertIsNone(r["industries"]["Realty"])
        self.assertIn("NIFTY REALTY", r["missing"])
        self.assertIn("NIFTY SMLCAP 100", r["missing"])
        self.assertIsNotNone(r["size"]["NIFTY MIDCAP 100"])
        self.assertIn(("NIFTY IT", 901), sectors.index_tokens())

    def test_instrument_master_keeps_every_nse_index(self):
        from backend.marketdata.instruments import select_rows
        from tests.test_marketdata import MCX_DUMP, NSE_DUMP, nfo_dump
        extra = {"instrument_token": 999, "exchange": "NSE", "segment": "INDICES", "tradingsymbol": "NIFTY IT",
                 "name": "NIFTY IT", "instrument_type": "EQ", "expiry": "", "strike": 0, "lot_size": 0, "tick_size": 0}
        rows = select_rows(nfo_dump(), NSE_DUMP + [extra], MCX_DUMP)
        self.assertIn("NIFTY IT", {r["tradingsymbol"] for r in rows if r["segment"] == "INDICES"})

    def test_size_lists_download_upload_and_stock_map(self):
        from backend.marketdata import cash_universe, sectors
        self._instruments(["NIFTY IT", "NIFTY MIDCAP 100", "NIFTY SMLCAP 100"])
        head = "Company Name,Industry,Symbol,Series,ISIN Code\n"
        n500 = head + "".join(f"Co {i},Information Technology,IT{i},EQ,X{i}\n" for i in range(450))
        cash_universe.import_nifty500(n500)
        mid = head + "".join(f"Co {i},Information Technology,IT{i},EQ,X{i}\n" for i in range(100))
        small = head + "".join(f"Co {i},Information Technology,IT{i},EQ,X{i}\n" for i in range(200, 300))
        res = sectors.refresh_size_lists(fetch=lambda url: mid if "midcap" in url else small)
        self.assertEqual({v["status"] for v in res.values()}, {"ok"})
        self.assertEqual(sectors.refresh_size_lists(fetch=lambda url: "")["NIFTY MIDCAP 100"]["status"], "fresh")
        with self.assertRaises(ValueError):
            sectors.import_size_list("NIFTY MIDCAP 100", head + "A,B,C,EQ,D\n")
        m = sectors.stock_map()
        self.assertEqual(m["IT5"], {"industry": "Information Technology", "sector_index": "NIFTY IT",
                                    "sector_token": 901, "size_indices": ["NIFTY MIDCAP 100"]})
        self.assertEqual(m["IT250"]["size_indices"], ["NIFTY SMLCAP 100"])
        self.assertEqual(m["IT150"]["size_indices"], [])


class LiveContextTests(IsolatedStateTestCase, unittest.TestCase):
    def test_ranks_within_the_sector_and_summarises_each_index(self):
        from backend.marketdata import sectors
        from backend.signals import sector_leaders as sl
        idx = index_bars()
        strong, weak = dip_bars(), make_bars(uptrend(305, step=0.001), end=date(2026, 11, 20))
        candles = {9: idx, 1: strong, 2: weak}
        smap = {s: {"industry": "Information Technology", "sector_index": "NIFTY IT", "sector_token": 9,
                    "size_indices": []} for s in ("A", "B")}
        with mock.patch.object(sectors, "stock_map", return_value=smap), \
                mock.patch.object(sectors, "index_tokens", return_value=[("NIFTY IT", 9)]), \
                mock.patch("backend.marketdata.candles.get_candles",
                           side_effect=lambda token, interval, limit=None, since=None: candles.get(token, [])[-(limit or 9999):]), \
                mock.patch("backend.marketdata.instruments.spot_instrument", return_value=None), \
                mock.patch("backend.marketdata.cash_universe.min_turnover_for", return_value=0):
            raw, summary = sl.live_context([{"symbol": "A", "spot_token": 1, "fno": True},
                                            {"symbol": "B", "spot_token": 2, "fno": True},
                                            {"symbol": "Z", "spot_token": 3, "fno": True}])
        self.assertEqual(raw["A"]["rank"], (1, 2))
        self.assertEqual(raw["B"]["rank"], (2, 2))
        self.assertEqual(raw["A"]["sector_regime"], "STRONG_UP")
        self.assertIsNone(raw["Z"]["sector_index"])
        it = next(s for s in summary if s["index"] == "NIFTY IT")
        self.assertTrue(it["trending"])
        self.assertEqual([l["symbol"] for l in it["leaders"]], ["A", "B"])


class BacktestTests(IsolatedStateTestCase, unittest.TestCase):
    def test_runner_rebuilds_regime_and_rank_per_day(self):
        from backend.backtest import engine
        from backend.marketdata import sectors
        bars = dip_bars()
        c = bars[-1]["close"]
        for d in ("2026-11-23", "2026-11-24", "2026-11-25"):
            bars.append({"ts": f"{d}T00:00:00", "open": c, "high": c * 1.03, "low": c * 0.995, "close": c * 1.025,
                         "volume": 1_000_000})
            c *= 1.025
        idx = index_bars(end=date(2026, 11, 25), n=323)
        nifty = make_bars(uptrend(308, step=0.001), end=date(2026, 11, 25), wiggle=0.004)
        smap = {"X": {"industry": "Information Technology", "sector_index": "NIFTY IT", "sector_token": 9,
                      "size_indices": []}}
        with mock.patch.object(engine, "get_candles", side_effect=lambda token, interval, limit=None, since=None:
                               (idx if token == 9 else bars) if interval == "day" else []), \
                mock.patch.object(engine, "_market_blocked", return_value=False), \
                mock.patch.object(engine, "_floor", return_value=0), \
                mock.patch("backend.marketdata.cash_universe.min_turnover_for", return_value=0), \
                mock.patch.object(sectors, "stock_map", return_value=smap), \
                mock.patch.object(sectors, "index_tokens", return_value=[("NIFTY IT", 9)]):
            trades = engine.run_sector_leaders(date(2026, 11, 1), date(2026, 11, 25),
                                               [{"symbol": "X", "spot_token": 1, "fno": True}], nifty)
        self.assertEqual(len(trades), 1)
        t = trades[0]
        self.assertEqual((t["signal_ts"], t["exit_reason"]), ("2026-11-20", "target"))
        self.assertEqual(t["pattern"]["sector_index"], "NIFTY IT")
        self.assertEqual(t["pattern"]["sector_rank"], 1)

    def test_sideways_sector_gives_no_trade(self):
        from backend.backtest import engine
        from backend.marketdata import sectors
        flat = make_bars([100 + (i % 7) * 0.3 for i in range(323)], end=date(2026, 11, 25), wiggle=0.002)
        smap = {"X": {"industry": "Information Technology", "sector_index": "NIFTY IT", "sector_token": 9,
                      "size_indices": []}}
        with mock.patch.object(engine, "get_candles", side_effect=lambda token, interval, limit=None, since=None:
                               (flat if token == 9 else dip_bars()) if interval == "day" else []), \
                mock.patch.object(engine, "_market_blocked", return_value=False), \
                mock.patch.object(engine, "_floor", return_value=0), \
                mock.patch("backend.marketdata.cash_universe.min_turnover_for", return_value=0), \
                mock.patch.object(sectors, "stock_map", return_value=smap), \
                mock.patch.object(sectors, "index_tokens", return_value=[("NIFTY IT", 9)]):
            trades = engine.run_sector_leaders(date(2026, 11, 1), date(2026, 11, 25),
                                               [{"symbol": "X", "spot_token": 1, "fno": True}], [])
        self.assertEqual(trades, [])


class WiringTests(OffDec29On, IsolatedStateTestCase, unittest.TestCase):
    def test_shadow_cash_book_everywhere(self):
        from backend.backtest import batch, engine
        from backend.decision.config import get_config
        from backend.journal import panel, postmortem, tracker
        from backend.signals.daily_cash_scan import CASH_BOOKS
        self.assertTrue(get_config().global_.is_shadow("sector_leaders", "sector_leaders"))
        for group in (CASH_BOOKS, panel.CASH_SEGMENTS, postmortem.CASH_SEGMENTS, tracker.CASH_SEGMENTS,
                      engine.CASH_BACKTESTS, engine.SEGMENTS):
            self.assertIn("sector_leaders", group)
        self.assertIn("sector_leaders", batch.RETIRED)             # switched off 29 Dec 2026
        inst = get_config().instruments["sector_leaders"]
        self.assertEqual(inst.max_hold_trading_days, 30)
        self.assertFalse(inst.time_stop)


if __name__ == "__main__":
    unittest.main()


class IndexDataTests(IsolatedStateTestCase, unittest.TestCase):
    """9 Dec 2026: after the first deploy every index but NIFTY BANK was "not in the Kite instrument
    list" (master downloaded before the change) and had no daily bars. sector_index_data() fixes both."""

    def setUp(self):
        super().setUp()
        from backend.marketdata import ensure_marketdata_tables
        ensure_marketdata_tables()

    def test_missing_index_refreshes_master_then_downloads_history(self):
        from datetime import datetime, timedelta
        from backend.marketdata import jobs, sectors
        from backend.marketdata.candles import count_stored
        from tests.test_marketdata import FakeKite, NSE_DUMP

        it = {"instrument_token": 9901, "exchange": "NSE", "segment": "INDICES", "tradingsymbol": "NIFTY IT",
              "name": "NIFTY IT", "instrument_type": "EQ", "expiry": "", "strike": 0, "lot_size": 0, "tick_size": 0}

        class Kite(FakeKite):
            def instruments(self, exchange=None):
                return NSE_DUMP + [it] if exchange == "NSE" else super().instruments(exchange)

            def historical_data(self, token, start, stop, interval, continuous=False, oi=False):
                self.calls.append((token, interval))
                d, out = start.date(), []
                while d <= stop.date():
                    if d.weekday() < 5:
                        out.append({"date": datetime(d.year, d.month, d.day), "open": 1, "high": 2, "low": 1,
                                    "close": 1.5, "volume": 0})
                    d += timedelta(days=1)
                return out

        jobs._SECTOR_TRIED.clear()
        self.assertIn("NIFTY IT", sectors.resolve()["missing"])
        kite = Kite()
        now = datetime(2026, 12, 9, 10, 30)
        out = jobs.sector_index_data(kite, now=now)
        self.assertIsNotNone(out["instruments"])          # master downloaded again
        self.assertNotIn("NIFTY IT", out["missing"])
        self.assertGreaterEqual(count_stored(9901, "day"), jobs._min_daily_bars())
        self.assertNotIn("NIFTY IT", out["short"])
        calls = len(kite.calls)
        again = jobs.sector_index_data(kite, now=now)      # nothing left to do, nothing tried again
        self.assertIsNone(again["instruments"])
        self.assertEqual(len(kite.calls), calls)


class FunnelTests(unittest.TestCase):
    """10 Dec 2026: stocks left after each check, in the order the checks run."""

    def test_ordered_funnel(self):
        from backend.signals.daily_cash_scan import ordered_funnel
        from backend.signals.sector_leaders import FUNNEL_STEPS

        def rej(why, eligibility=False):
            st = [{"stage": "eligibility", "decision": "fail" if eligibility else "pass"}]
            return {"valid": False, "reject_reason": why, "stages": st}
        rows = [
            rej("on NSE surveillance (ASM/GSM): stage 1", True),
            rej("stale daily bars (last 2026-12-01)", True),
            rej("turnover ₹4 cr < ₹20 cr", True),
            *[rej("no close above the previous bar's high") for _ in range(3)],
            rej("sector NIFTY ENERGY not trending up (SIDEWAYS)"),
            rej("NIFTY SMLCAP 100 not trending up (SIDEWAYS)"),
            rej("weaker than NIFTY IT (-7.0% over 63 days)"),
            rej("rank 9 of 36 in NIFTY AUTO (top 3)"),
            rej("stock not in an uptrend (close > EMA50, EMA20 > EMA50)"),
            rej("no pullback to the 20-day average in the last 5 bars"),
            rej("stop 3.4 ATR away (max 3)"),
            rej("something new"),
            {"valid": True, "reject_reason": None, "stages": []},
        ]
        f = {x["step"]: (x["dropped"], x["left"]) for x in ordered_funnel(rows, FUNNEL_STEPS)}
        self.assertEqual(f["checked"], (0, 15))
        self.assertEqual(f["not on NSE surveillance"], (1, 14))
        self.assertEqual(f["enough clean daily data"], (1, 13))
        self.assertEqual(f["turnover above the floor"], (1, 12))
        self.assertEqual(f["closed above the previous day's high"], (3, 9))
        self.assertEqual(f["sector index trending up"], (1, 8))
        self.assertEqual(f["Midcap / Smallcap index up (members)"], (1, 7))
        self.assertEqual(f["leader in its sector (stronger, top 3)"], (2, 5))
        self.assertEqual(f["stock in an uptrend"], (1, 4))
        self.assertEqual(f["pullback to the 20-day average"], (1, 3))
        self.assertEqual(f["stop within limits"], (1, 2))
        self.assertEqual(f["other checks"], (1, 1))           # one valid setup left
