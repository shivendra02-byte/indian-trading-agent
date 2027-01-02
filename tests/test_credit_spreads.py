"""Bull put and bear call spreads on stock and index options, Jun 2024 - Dec 2026 (3 Jan 2027, backtest only)."""

import io
import unittest
import zipfile
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

from backend.backtest import credit_spreads as cs
from backend.options import black76, spread_files
from tests._support import IsolatedStateTestCase
from tests.test_daily_sweep import series

X = cs.settings()
MODEL = {"slippage_points_per_leg": {"NIFTY": .5, "BANKNIFTY": 1.0}, "brokerage_per_order": 20.0, "stt_sell_pct": [], "stt_sell_pct_before": .1,
         "exchange_pct": {"NSE": .035}, "gst_pct": 18.0, "stamp_buy_pct": .003, "sebi_per_crore": 10.0}
HEAD = "TradDt,BizDt,Sgmt,Src,FinInstrmTp,TckrSymb,XpryDt,FininstrmActlXpryDt,StrkPric,OptnTp,ClsPric,SttlmPric,UndrlygPric,TtlTradgVol,TtlTrfVal,NewBrdLotQty"


def rows_at(price, day, expiry, step=1.0, iv=.3, volume=10):
    T = (date.fromisoformat(expiry) - date.fromisoformat(day)).days / 365
    out = []
    for i in range(-30, 31):
        k = round(price / step + i) * step
        for kind in ("CE", "PE"):
            p = max(.05, round(black76.price(price, k, T, .065, iv, kind), 2))
            out.append([expiry, k, kind, p, p, volume, 500])
    return out


def chain(price, day, expiry="2024-07-25", **kw):
    return {"price": price, "lot": 500, "rows": rows_at(price, day, expiry, **kw)}


def book(prices, first=date(2024, 6, 24), **kw):
    """{day: chain} on weekdays from ``first``, and the share closes."""
    d, got = first, {}
    for p in prices:
        while d.weekday() > 4:
            d += timedelta(days=1)
        got[d.isoformat()] = p
        d += timedelta(days=1)
    chains = {k: chain(p, k, **kw) for k, p in got.items()}
    return sorted(got), lambda day, symbol: chains.get(day), dict(got), chains


class SpreadTests(unittest.TestCase):
    def go(self, prices, side="long", closes=None, change=None, signal="2024-06-23"):
        days, get, share, chains = book(prices)
        if change:
            change(chains, days)
        return cs.trade_of("ABC", "every", side, signal, days, get, closes or share, X, MODEL, 5.0)

    def test_strikes_and_credit(self):
        sp, _ = cs.build(chain(100.0, "2024-06-24"), "2024-06-24", "ABC", "long", X)
        short, long = sp["legs"]
        self.assertLess(long["strike"], short["strike"])
        self.assertLess(short["strike"], 100)
        self.assertAlmostEqual(abs(short["delta"]), .25, delta=.06)
        self.assertAlmostEqual(abs(long["delta"]), .08, delta=.04)
        self.assertAlmostEqual(sp["credit"], short["price"] - long["price"])
        sp, _ = cs.build(chain(100.0, "2024-06-24"), "2024-06-24", "ABC", "short", X)
        self.assertTrue(100 < sp["legs"][0]["strike"] < sp["legs"][1]["strike"])
        self.assertEqual(sp["type"], "CE")

    def test_both_legs_must_have_traded(self):
        self.assertEqual(cs.build(chain(100.0, "2024-06-24", volume=0), "2024-06-24", "ABC", "long", X)[1], "no traded strike to sell")
        self.assertEqual(cs.build(chain(100.0, "2024-07-15"), "2024-07-15", "ABC", "long", X)[1], "no monthly expiry far enough away")

    def test_a_rise_pays_the_bull_put_and_hurts_the_bear_call(self):
        up = [100 + i for i in range(25)]
        t, _ = self.go(up)
        self.assertEqual((t["status"], t["exit_reason"]), ("closed", "take_profit"))
        self.assertGreater(t["pnl_r"], 0)
        self.assertAlmostEqual(t["pnl_r"], t["pnl_r_gross"] - t["cost_r"], places=3)
        self.assertGreater(t["cost_r"], 0)
        t, _ = self.go(up, "short")
        self.assertLess(t["pnl_r_gross"], -.7)
        self.assertGreaterEqual(t["pnl_r_gross"], -1.0)
        down, _ = self.go([100 - i for i in range(25)], "short")
        self.assertEqual(down["exit_reason"], "take_profit")

    def test_entry_is_the_day_after_the_signal(self):
        t, _ = self.go([100.0] * 25, signal="2024-06-24")
        self.assertEqual((t["signal_ts"][:10], t["entry_ts"][:10]), ("2024-06-24", "2024-06-25"))

    def test_time_and_expiry_exits(self):
        flat = [100.0, *[93.4] * 24]          # stays near the sold strike: neither half the credit nor the full loss
        t, _ = self.go(flat)
        self.assertIn(t["exit_reason"], ("time_stop", "before_expiry"))
        self.assertLessEqual(cs.days_left(t["entry_ts"][:10], t["exit_ts"][:10]), X["hold_days"])
        self.assertGreaterEqual(cs.days_left(t["exit_ts"][:10], t["expiry"]), X["exit_days_left"])
        t, _ = self.go(flat[:6])
        self.assertEqual((t["status"], t["pnl_r"]), ("open", None))

    def test_a_crash_beyond_the_stored_strikes_is_a_full_loss(self):
        t, _ = self.go([100.0, *[60.0] * 24])
        self.assertEqual(t["pnl_r_gross"], -1.0)
        ch = chain(50.0, "2024-07-01")
        ch["rows"] = [r for r in ch["rows"] if abs(r[1] / 50 - 1) <= spread_files.BAND]
        sp = {"expiry": "2024-07-25", "type": "PE", "width": 5.0, "legs": [{"strike": 95.0}, {"strike": 90.0}]}
        self.assertEqual(cs.value(ch, sp), (5.0, (45.0, 40.0), "intrinsic"))

    def test_split_drops_the_trade(self):
        _, _, share, _ = book([100.0] * 25)
        adjusted = {d: p / (2 if i < 5 else 1) for i, (d, p) in enumerate(share.items())}
        self.assertEqual(self.go([100.0] * 25, closes=adjusted)[1], "split, bonus or demerger")

    def test_an_untraded_leg_uses_the_settlement_price(self):
        self.assertEqual(cs.mark(["e", 100, "PE", 9.0, 4.0, 0]), 4.0)
        self.assertEqual(cs.mark(["e", 100, "PE", 9.0, 4.0, 3]), 9.0)
        self.assertIsNone(cs.mark(["e", 100, "PE", 9.0, None, 0]))

    def test_later_prices_never_change_an_entry(self):
        a, b = self.go([100.0] * 25)[0], self.go([100.0, *[80.0] * 24])[0]
        for k in ("entry_ts", "strikes", "credit", "width", "expiry"):
            self.assertEqual(a[k], b[k])


class RankTests(unittest.TestCase):
    def test_most_traded_uses_that_day_and_earlier_ones(self):
        x = {**X, "turnover_days": 2, "top_stocks": 1}
        rows = [("d1", "A", 5), ("d1", "B", 1), ("d2", "A", 1), ("d2", "B", 4), ("d3", "A", 1), ("d3", "B", 2), ("d3", "NIFTY", 99)]
        self.assertEqual(cs.most_traded(rows, x, {"NIFTY"}), {"d1": {"A"}, "d2": {"A"}, "d3": {"B"}})

    def test_ten_open_at_most(self):
        def t(sym, day, out, extreme):
            return {"symbol": sym, "direction": "long", "entry_ts": day, "exit_ts": out, "extreme": extreme}
        got = cs.account([t("A", "1", "5", 9), t("B", "1", "6", 1), t("C", "1", "4", 5), t("D", "4", None, 7), t("E", "5", "7", 1)], 2)
        self.assertEqual([r["symbol"] for r in got], ["B", "C", "D"])
        self.assertEqual(got[0]["setup"], "cs_account_bull_put")


class SummaryTests(unittest.TestCase):
    def rows(self, kind, side, results, fits=True):
        return [{"setup": cs.setup_of(kind, side), "status": "closed", "pnl_r": r, "cost_r": .02, "lot_fits": fits, "lot_loss": 20000,
                 "priced_by": "market", "signal_ts": f"{date(2024, 6, 4) + timedelta(days=3 * i)}", "exit_ts": f"{date(2024, 6, 9) + timedelta(days=3 * i)}"}
                for i, r in enumerate(results)]

    def verdict(self, mine, other=(-.1,) * 300, fits=True):
        got = cs.summary(self.rows("account", "long", mine, fits) + self.rows("ordinary", "long", other))
        return got["verdicts"]["Stocks, bull put"], [c["ok"] for c in got["checks"] if c["check"].startswith("Stocks, bull put")]

    def test_the_pass_mark(self):
        good = [.1, .1, .12, .1, -.2] * 60
        self.assertEqual(self.verdict(good), (True, [True] * 7))
        self.assertEqual(self.verdict([.1] * 4 * 60 + [-.6] * 60)[1][1:3], [True, False])      # 80% winners that lose
        self.assertEqual(self.verdict([.1, .1, .1, .1, -.6] * 60)[0], False)
        self.assertEqual(self.verdict(good, other=(.5,) * 300)[1][4], False)
        self.assertEqual(self.verdict(good, fits=False)[1][6], False)
        empty = cs.summary([])
        self.assertEqual((len(empty["verdicts"]), any(empty["verdicts"].values())), (4, False))


def line(day, sym, expiry, strike, kind, close, price, volume=10, actual=""):
    return f"{day},{day},FO,NSE,STO,{sym},{expiry},{actual},{strike},{kind},{close},{close},{price},{volume},1000,500"


class FileTests(IsolatedStateTestCase, unittest.TestCase):
    def test_parse_keeps_monthly_expiries_near_the_price(self):
        d = "2024-06-24"
        text = "\n".join([HEAD, line(d, "NIFTY", "2024-06-27", 100, "CE", 5, 100), line(d, "NIFTY", "2024-06-20", 100, "CE", 5, 100),
                          line(d, "NIFTY", "2024-07-04", 100, "PE", 5, 100), line(d, "NIFTY", "2024-07-25", 100, "PE", 5, 100),
                          line(d, "NIFTY", "2024-07-25", 200, "PE", 99, 100), line(d, "NIFTY", "2024-09-26", 100, "PE", 9, 100),
                          line(d, "NIFTY", "2024-07-25", 0, "", 100, 100)])
        day, got = spread_files.parse(text)
        self.assertEqual(day, date(2024, 6, 24))
        self.assertEqual([r[:3] for r in got["NIFTY"]["rows"]], [["2024-06-27", 100.0, "CE"], ["2024-07-25", 100.0, "PE"]])
        self.assertEqual((got["NIFTY"]["lot"], got["NIFTY"]["turnover"]), (500.0, 6000.0))
        with self.assertRaises(Exception):
            spread_files.parse("A,B\n1,2")

    def test_download_resumes_and_survives_a_bad_day(self):
        from backend.backtest import data
        before = dict(data.PROGRESS)
        self.addCleanup(lambda: (data.PROGRESS.clear(), data.PROGRESS.update(before)))
        asked = []

        def fetch(url):
            day = url.split("0_0_0_")[1][:8]
            asked.append(day)
            if day == "20240503":
                return None
            if day == "20240506":
                raise OSError("down")
            iso = f"{day[:4]}-{day[4:6]}-{day[6:]}"
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as z:
                z.writestr("a.csv", HEAD + "\n" + line(iso, "ABC", "2024-05-30", 100, "PE", 2, 100))
            return buf.getvalue()
        with mock.patch("backend.backtest.credit_spreads.settings", return_value={**X, "end": "2024-05-10"}):
            first = spread_files.download(fetch, 0)
            self.assertEqual((first["status"], first["failed"]), ("ok", 2))
            n = len(asked)
            spread_files.download(fetch, 0)
        self.assertEqual(asked[n:], ["20240503", "20240506"])
        self.assertEqual(spread_files.chain("2024-05-07", "ABC")["rows"][0][:4], ["2024-05-30", 100.0, "PE", 2.0])
        self.assertIsNone(spread_files.chain("2024-05-07", "XYZ"))
        self.assertEqual(spread_files.path().parent, Path(self.db.get_db_path()).parent)


class RunTests(IsolatedStateTestCase, unittest.TestCase):
    def test_a_full_run(self):
        from backend.backtest import engine
        from backend.marketdata import ensure_marketdata_tables
        from backend.marketdata.candles import save_candles
        from backend.options.jobs import trading_days
        ensure_marketdata_tables()
        first, last = date(2023, 1, 2), date(2027, 1, 1)
        stocks = [{"symbol": f"S{i}", "spot_token": i} for i in range(1, 5)]
        tokens = {"NIFTY": (256265, "NIFTY 50"), "BANKNIFTY": (260105, "NIFTY BANK")}
        with self.db.get_db() as conn:
            for t, name in tokens.values():
                conn.execute("INSERT INTO instruments VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", (t, "NSE", "INDICES", name, name, "EQ", None, 0, 0, 0, "2026-12-22"))
        bars = {"NIFTY": series(first, last, 99), "BANKNIFTY": series(first, last, 98), **{s["symbol"]: series(first, last, s["spot_token"]) for s in stocks}}
        save_candles(256265, "day", bars["NIFTY"][-400:])
        start, end, rules = date.fromisoformat(X["start"]), date.fromisoformat(X["end"]), engine.available_rule_sets()["current"]

        def go():
            rid = engine.create_run("credit_spreads", "current", start, end)
            with mock.patch("backend.backtest.engine.fno_universe", return_value=stocks):
                return engine.run_backtest(rid, "credit_spreads", rules, start, end, split_date=date.fromisoformat(X["split"])), rid
        with self.assertRaisesRegex(RuntimeError, "Download option prices"):
            go()
        days = [d.isoformat() for d in trading_days(date.fromisoformat(X["files_from"]), end)]
        closes = {s: {b["ts"][:10]: b["close"] for b in rows} for s, rows in bars.items()}
        steps = {s: max(.5, round(c[days[0]] * .01, 1)) for s, c in closes.items()}
        month_ends = {}
        for d in [*days, "2027-01-28", "2027-02-25"]:
            if date.fromisoformat(d).weekday() == 3:
                month_ends[d[:7]] = d

        def fake(day, symbol):
            p = closes[symbol].get(day)
            near = [e for e in month_ends.values() if 0 <= (date.fromisoformat(e) - date.fromisoformat(day)).days <= 50]
            return p and {"price": p, "lot": 500, "rows": [r for e in near for r in rows_at(p, day, e, step=steps[symbol])]}
        with mock.patch.object(spread_files, "stored_days", return_value=days), mock.patch.object(spread_files, "chain", side_effect=fake), \
                mock.patch.object(spread_files, "turnover", return_value=[(d, s["symbol"], 1.0) for d in days for s in stocks]):
            with self.assertRaisesRegex(RuntimeError, "Download older daily prices"):
                go()
            for s, rows in bars.items():
                save_candles(tokens[s][0] if s in tokens else int(s[1:]), "day_long", rows)
            got, rid = go()
        r = got["credit_spreads"]
        self.assertEqual((len(r["verdicts"]), len(r["groups"]), len(r["checks"])), (4, 36, 26))
        trades = engine.get_run(rid, with_trades=True)["trades"]
        self.assertGreater(len([t for t in trades if t["setup"].startswith("cs_index")]), 10)
        self.assertGreater(len([t for t in trades if t["setup"].startswith("cs_account")]), 5)
        for t in trades:
            self.assertGreater(t["entry_ts"], t["signal_ts"])
            if t["status"] == "closed":
                self.assertTrue(-1.0001 <= t["pnl_r_gross"] <= 1)
        self.assertEqual(got["groups"]["shortlisted"]["n"], sum(1 for t in trades if t["shortlisted"] and t["status"] == "closed"))


class WiringTests(unittest.TestCase):
    def test_offered_with_fixed_dates(self):
        from backend.backtest import batch, engine
        self.assertIn("credit_spreads", engine.SEGMENTS)
        self.assertNotIn("credit_spreads", dict(batch.JOBS))
        page = (Path(__file__).parents[1] / "frontend/src/app/rule-backtests/page.tsx").read_text()
        self.assertIn(f'segment: "credit_spreads", start: "{X["start"]}", end: "{X["end"]}", split: "{X["split"]}"', page)
        with self.assertRaisesRegex(ValueError, "fixed dates"):
            engine.start_backtest("credit_spreads", "current", date(2024, 7, 1), date(2026, 12, 31))


if __name__ == "__main__":
    unittest.main()
