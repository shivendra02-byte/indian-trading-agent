"""The 4H crossover's journal: recorded once, on time, then only followed; every F&O stock (31 Dec 2026)."""

import unittest
from unittest import mock

from backend.research import config as rcfg, intraday, journal
from tests._support import IsolatedStateTestCase

HOURS = ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]
DAYS = ["2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"]


def series(path, days=DAYS):
    """1H bars whose closes follow ``path``; the last price stays."""
    out, px = [], path[0]
    for n, ts in enumerate(f"{d}T{h}:00" for d in days for h in HOURS):
        o, px = px, path[min(n, len(path) - 1)]
        out.append({"ts": ts, "open": o, "high": max(o, px), "low": min(o, px), "close": px, "volume": 1})
    return out


def sim(symbol, day, hour="10:15", status="open", **kw):
    ts = f"{day}T{hour}:00"
    return {"symbol": symbol, "direction": "long", "entry_date": day, "entry_ts": ts, "key": f"{symbol}|long|{ts}", "entry_price": 100.0,
            "stop": 90.0, "target": 130.0, "status": status, "pnl_r": 0.0, "timeframe": "4h", "extra": {"atr": 4.0}, **kw}


class Base(IsolatedStateTestCase, unittest.TestCase):
    def run_live(self, sims, bars=None, group="nse", symbols=None):
        flat = series([100.0])
        ctx = {"pv": None, "cost_bps": 0, "roll_bps": 0, "one_r": 10000, "kind": "cash", "contract": None}
        with mock.patch.object(intraday, "record_mcx_hourly"), \
                mock.patch.object(intraday, "universe", return_value=symbols or list(sims)), \
                mock.patch.object(intraday, "hourly_bars", side_effect=lambda s, limit=0: (bars or {}).get(s, flat)), \
                mock.patch.object(intraday, "_ctx", return_value=ctx), \
                mock.patch.object(intraday, "run_symbol", side_effect=lambda k, s, p, start=None: (sims.get(s, []), {})):
            return intraday.live("trend_4h", group=group)

    def rows(self):
        return {t["trade_key"]: t for t in journal.list_trades("trend_4h")}


class RecordTests(Base):
    def test_only_a_trade_that_could_be_taken_is_recorded(self):
        out = self.run_live({"NEW": [sim("NEW", "2026-12-18")], "YDAY": [sim("YDAY", "2026-12-17")],
                             "OLD": [sim("OLD", "2026-12-16")]})
        self.assertEqual({t["symbol"] for t in self.rows().values()}, {"NEW", "YDAY"})
        self.assertEqual((out["new"], out["too_late"]), (2, 1))

    def test_a_recorded_trade_stays_when_the_rules_no_longer_show_it(self):
        self.run_live({"AAA": [sim("AAA", "2026-12-18")]})
        self.run_live({"AAA": [], "BBB": []})                       # e.g. an old price was corrected
        self.run_live({"BBB": []})                                  # the stock left the list
        self.assertEqual([t["symbol"] for t in self.rows().values()], ["AAA"])

    def test_it_is_followed_from_its_own_entry_and_stop_then_final(self):
        self.run_live({"AAA": [sim("AAA", "2026-12-14")]}, {"AAA": series([100.0], DAYS[:1])})
        down = {"AAA": series([100.0] * 10 + [89.0])}
        self.run_live({"AAA": []}, down)
        t = next(iter(self.rows().values()))
        self.assertEqual((t["status"], t["exit_price"], t["exit_reason"], t["exit_ts"]), ("closed", 90.0, "stop", "2026-12-15T12:15:00"))
        self.run_live({"AAA": [sim("AAA", "2026-12-14", pnl_r=9.0)]}, {"AAA": series([100.0, 200.0])})
        self.assertEqual(next(iter(self.rows().values())), t)       # closed is closed

    def test_a_split_moves_the_levels_with_the_price(self):
        self.run_live({"AAA": [sim("AAA", "2026-12-14")]}, {"AAA": series([100.0], DAYS[:1])})
        self.run_live({"AAA": []}, {"AAA": series([50.0])})         # stored prices adjusted 1:1
        t = next(iter(self.rows().values()))
        self.assertEqual((t["status"], t["entry_price"], t["stop"], t["pnl_r"]), ("open", 50.0, 45.0, 0.0))

    def test_without_prices_the_row_is_kept(self):
        self.run_live({"AAA": [sim("AAA", "2026-12-18")]})
        self.run_live({"AAA": []}, {"AAA": []})
        self.assertEqual(next(iter(self.rows().values()))["status"], "open")

    def test_the_other_exchange_is_left_alone(self):
        journal.add("trend_4h", [sim("GOLDM", "2026-12-14")])
        self.run_live({"AAA": []}, {"GOLDM": series([100.0] * 10 + [80.0])})
        self.assertEqual(next(iter(self.rows().values()))["status"], "open")

    def test_the_limit_counts_recorded_trades_but_not_late_ones(self):
        cap = rcfg.strategy("trend_4h")["max_open_positions"]
        journal.add("trend_4h", [sim(f"S{n}", "2026-12-14") for n in range(cap)])
        with self.db.get_db() as conn:
            conn.execute("UPDATE research_trades SET first_seen = '2026-12-14 11:20:00'")
        out = self.run_live({"NEW": [sim("NEW", "2026-12-18")]})
        self.assertEqual((out["new"], out["capped"]), (0, 1))
        with self.db.get_db() as conn:
            conn.execute("UPDATE research_trades SET first_seen = '2026-12-28 11:20:00' WHERE symbol = 'S0'")
        self.assertEqual(self.run_live({"NEW": [sim("NEW", "2026-12-18")]})["new"], 1)

    def test_same_result_as_the_strategy_itself(self):
        """Following a recorded trade gives what the strategy's own run gives for it, bar by bar."""
        import random
        from tests.test_sweep_older import prices
        from datetime import date
        p, checked = rcfg.strategy("trend_4h"), 0
        ctx = {"pv": None, "cost_bps": 4, "roll_bps": 0, "one_r": 10000, "kind": "cash", "contract": None}
        for seed in range(6):
            _, bars = prices(date(2026, 1, 5), date(2026, 12, 18), seed)
            drift, rnd = 0.0, random.Random(seed)
            for n, b in enumerate(bars):                            # trends, so the averages cross
                drift += (0.06 if n // 150 % 2 else -0.05) * rnd.random()
                for k in ("open", "high", "low", "close"):
                    b[k] = round(b[k] + drift + 40, 2)
            with mock.patch.object(intraday, "hourly_bars", return_value=bars), mock.patch.object(intraday, "_ctx", return_value=ctx):
                own, _ = intraday.run_symbol("trend_4h", "AAA", p)
                for t in own:
                    got = intraday.follow_recorded(p, [{**t, "trade_key": t["key"]}])[0]
                    keys = ("entry_ts", "status", "exit_ts", "exit_reason")
                    self.assertEqual([got.get(k) for k in keys], [t.get(k) for k in keys])
                    self.assertAlmostEqual(got["pnl_r"], t["pnl_r"], places=1)
                    checked += 1
        self.assertGreater(checked, 5)


class StatusTests(Base):
    def test_the_page_shows_recorded_positions(self):
        journal.add("trend_4h", [sim("AAA", "2026-12-18", extra={"atr": 4.0, "stop_now": 92.0})])
        with mock.patch.object(intraday, "hourly_bars", return_value=series([100.0])):
            got = intraday.status("trend_4h")["states"]
        p = rcfg.strategy("trend_4h")
        self.assertEqual(list(got), [*p["mcx"], *p["indices"], "AAA"])
        self.assertEqual((got["AAA"]["position"], got["AAA"]["stop_now"], got["NIFTY"]["position"]), ("long", 92.0, "flat"))


class UniverseTests(Base):
    def test_every_fno_stock(self):
        from backend.marketdata.candles import save_candles
        p = rcfg.strategy("trend_4h")
        self.assertEqual(p["stocks_top_n"], "all")
        stocks = [{"symbol": f"S{n}", "spot_token": n} for n in range(1, 61)]
        from backend.marketdata import ensure_marketdata_tables
        ensure_marketdata_tables()
        for s in stocks:
            save_candles(s["spot_token"], "day", [{"date": f"2026-12-{d:02d}T00:00:00", "open": 1, "high": 1, "low": 1, "close": 1,
                                                   "volume": s["spot_token"]} for d in range(1, 19)])
        with mock.patch("backend.marketdata.instruments.fno_universe", return_value=stocks):
            got = intraday.universe(p, "nse")
        self.assertEqual((got[:3], len(got)), (["NIFTY", "BANKNIFTY", "S60"], 62))      # the most traded first


if __name__ == "__main__":
    unittest.main()
