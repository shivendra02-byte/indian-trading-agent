"""28 Dec 2026: contract changes out of trend results, NIFTY named in SENSEX spreads, dip in a winner in Auto-Tune."""

from __future__ import annotations

import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from tests._support import IsolatedStateTestCase


class ContractChangeTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.db import get_db
        from backend.marketdata.store import ensure_marketdata_tables
        ensure_marketdata_tables()
        with get_db() as conn:
            conn.executemany("INSERT INTO mcx_contracts (instrument_token, name, tradingsymbol, expiry, first_seen) VALUES (?,?,?,?,?)",
                             [(1, "GOLDM", "GOLDM26DECFUT", "2026-12-04", "2026-12-02"),
                              (2, "GOLDM", "GOLDM27JANFUT", "2027-01-05", "2026-12-02"),
                              (3, "GOLDM", "GOLDM27FEBFUT", "2027-02-05", "2026-12-02")])
            conn.executemany("INSERT INTO candles (instrument_token, interval, ts, open, high, low, close, volume) "
                             "VALUES (?, '60minute', ?, ?, ?, ?, ?, 1)",
                             [(t, ts, c, c, c, c) for t, ts, c in (
                                 (1, "2026-12-03T10:00:00", 100.0), (2, "2026-12-03T10:00:00", 101.0),
                                 (1, "2026-12-04T10:00:00", 110.0), (2, "2026-12-04T10:00:00", 112.5),
                                 (2, "2026-12-07T10:00:00", 500.0))])

    def rolls(self, symbol="GOLDM"):
        from backend.research.rolls import Rolls
        return Rolls(symbol)

    def test_measured_at_the_last_hour_both_contracts_traded(self):
        r = self.rolls()
        self.assertEqual(r.points(100.0, "2026-12-03", "2026-12-07"), (2.5, "measured"))
        self.assertEqual(r.points(100.0, "2026-12-07", "2026-12-20"), (0.0, None))      # no change in between
        self.assertEqual(r.points(100.0, "2026-12-03", "2026-12-04"), (0.0, None))      # out before the old one ended

    def test_estimated_before_the_contracts_are_known(self):
        pts, how = self.rolls().points(100000.0, "2024-01-01", "2024-12-31")
        self.assertEqual(how, "estimated")
        self.assertAlmostEqual(pts, 100000 * 0.0045 * 365 / 30.44, places=3)
        pts, how = self.rolls("CRUDEOILM").points(6000.0, "2024-01-01", "2024-12-31")
        self.assertEqual((pts, how), (0.0, "not corrected"))
        both = self.rolls().points(100.0, "2026-11-02", "2026-12-07")
        self.assertEqual(both[1], "estimated + measured")
        self.assertAlmostEqual(both[0], 2.5 + 100 * 0.0045 * 30 / 30.44, places=6)

    def test_taken_from_buys_added_to_sells(self):
        from backend.research import trend
        for side, exit_price, gross in (("long", 107.5, 0.5), ("short", 107.5, -0.5)):
            for rolls, want in ((self.rolls(), gross), (None, 0.75 if side == "long" else -0.75)):
                ctx = {"kind": "mcx", "pv": 10.0, "cost_bps": 0, "roll_bps": 0, "one_r": 10000, "rolls": rolls}
                t = trend._open_trade("GOLDM", side, "2026-12-03", 100.0, 10.0, ctx, {})
                done = trend._close_trade(dict(t, extra=dict(t["extra"])), exit_price, "2026-12-07", "x", ctx)
                self.assertAlmostEqual(done["pnl_r"], want, places=3)
                self.assertAlmostEqual(done["pnl_rupees"], want * 100 * done["lots"], places=0)
                now = trend._mark_open(dict(t, extra=dict(t["extra"])), exit_price, "2026-12-07", 90.0, ctx)
                self.assertAlmostEqual(now["pnl_r"], want, places=3)
            self.assertNotIn("contract_change", done["extra"])      # already adjusted series: untouched

    def test_live_trend_runs_use_it(self):
        from backend.research import config as rcfg, trend
        d, c, bars = date(2023, 1, 2), 1000.0, []
        while len(bars) < 420:
            if d.weekday() < 5:
                bars.append({"ts": f"{d}T00:00:00", "open": c, "high": c * 1.004, "low": c * 0.998, "close": c * 1.002, "volume": 1})
                c *= 1.002
            d += timedelta(days=1)
        for key in ("trend_ewma", "tsmom_metals"):
            p = {**rcfg.strategy(key), "instruments": ["GOLDM"]}
            rows, _ = trend.run_trades(key, p, bars_for=lambda s: bars)
            self.assertTrue(rows and all(t["extra"]["contract_change_r"] <= 0 for t in rows), key)


class SensexLevelTests(IsolatedStateTestCase, unittest.TestCase):
    def spread(self, symbol, **kw):
        return {"symbol": symbol, "strategy": "bull_put", "expiry": "2026-12-10", "credit": 69.7, "width": 500.0, "lots": 1,
                "lot_size": 20, "regime": "STRONG_UP", "vix": 15.8, "exit_by": "2026-12-09", "mode": "intraday",
                "signal_ts": "2026-11-30T09:15:00", "signal_date": "2026-11-30", "setup": "pullback", "direction": "up",
                "invalid": 25565.9, "iv_pct": 77.8, "spot": 84150.0,
                "legs": [{"side": "short", "strike": 83000, "type": "PE", "price": 100.0}], **kw}

    def test_alert_and_review_name_the_index(self):
        from backend.options.spreads import build_alert, build_prompt
        alert, prompt = build_alert(self.spread("SENSEX"), None, "x"), build_prompt(self.spread("SENSEX"))
        self.assertIn("NIFTY 1H close below 25566", alert)
        self.assertIn('"invalid_is_level_of": "NIFTY"', prompt)
        self.assertIn("a NIFTY level, not a SENSEX one", prompt)
        own = build_prompt(self.spread("NIFTY"))
        self.assertNotIn("not a NIFTY one", own)
        rng = build_alert(self.spread("SENSEX", invalid={"below": 25000.0, "above": 26000.0}), None, "x")
        self.assertIn("NIFTY 1H close outside 25000–26000", rng)

    def test_shadow_review_too(self):
        from backend.options import spread_v2
        cfg = spread_v2.settings()
        text = spread_v2.build_prompt({**self.spread("SENSEX"), "variant": "2h_daily", "dte": 6}, cfg)
        self.assertIn("a NIFTY level, not a SENSEX one", text)


class DipAutoTuneTests(IsolatedStateTestCase, unittest.TestCase):
    def test_every_version_changes_the_settings_it_names(self):
        from backend.autotune import runner, spec as S
        from backend.signals import winner_dip
        key = "winner_dip"
        with runner.rules({}):
            base = winner_dip.settings()
        for v in S.STRATEGIES[key]["variants"]:
            from backend.decision.config import exit_rule_for
            live = exit_rule_for(key)
            with runner.rules(S.overrides(key, v["set"], live)):
                changed = winner_dip.settings()
                self.assertTrue(changed["inst"].model_dump() != base["inst"].model_dump(), v["key"])
                if v["key"] == "nifty_regime":
                    self.assertEqual(changed["nifty_filter"]["mode"], "regime")
        self.assertIn("tracked only", S.step_is_test_only(key, {}))

    def test_runner_uses_the_older_prices_and_takes_costs_off(self):
        from backend.autotune import runner
        old = [{"ts": "2015-01-01T00:00:00"}]
        stocks = [{"symbol": f"S{i}", "spot_token": i, "fno": True} for i in range(1, 61)]
        stocks.append({"symbol": "OUTSIDE", "spot_token": 70, "fno": False})             # neither F&O nor NIFTY 200: not in this test
        seen = {}

        def fake(start, end, symbols, nifty, progress, daily_only, bars_for):
            seen.update(n=len(symbols), daily=daily_only, bars=bars_for(1))
            return [{"symbol": s, "setup": "winner_dip", "direction": "long", "signal_ts": "2020-01-01", "exit_ts": "2020-01-05T00:00:00",
                     "decision": "passed", "score": sc, "status": "closed", "entry": 100.0, "stop": 95.0, "pnl_r": 1.0,
                     "exit_reason": "target", "regime": "STRONG_UP"} for s, sc in (("A", 90), ("B", 80), ("C", 70))]
        with mock.patch("backend.marketdata.cash_universe.cash_universe", return_value=stocks), \
                mock.patch("backend.marketdata.instruments.spot_instrument", return_value={"instrument_token": 999}), \
                mock.patch("backend.books.universe.members", return_value={"stocks": [{"symbol": f"N{i}", "token": i} for i in (61,)]}), \
                mock.patch("backend.books.universe.long_history", side_effect=lambda t: old if t != 5 else [{"ts": "2024-01-01T00:00:00"}]), \
                mock.patch("backend.backtest.engine.run_winner_dip", side_effect=fake):
            live, one = runner.run("winner_dip", [{}, {"shortlist_per_scan": 1}], date(2016, 1, 1), date(2026, 1, 1))
        self.assertEqual((seen["n"], seen["daily"], seen["bars"]), (59, True, old))      # the stock without old prices is out
        self.assertEqual([r["symbol"] for r in live], ["A", "B"])
        self.assertEqual([r["symbol"] for r in one], ["A"])
        self.assertAlmostEqual(live[0]["pnl_r"], 1 - 2 * 0.0012 * 100 / 5, places=3)

    def test_says_what_to_do_without_the_older_prices(self):
        from backend.autotune import runner
        from backend.marketdata.store import ensure_marketdata_tables
        ensure_marketdata_tables()
        with self.assertRaisesRegex(RuntimeError, "Download older prices"):
            runner.run("winner_dip", [{}], date(2016, 1, 1), date(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
