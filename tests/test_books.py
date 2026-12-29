"""Strategy from Books (28 Dec 2026): the rules of the six strategies, the paper journal, backtests, Auto-Tune, review."""

from __future__ import annotations

import json
import random
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.books import backtest as bb, config as bcfg, journal, options as opt, stocks as stk, universe
from tests._support import IsolatedStateTestCase, fresh_test_client


def days(n, start="2025-01-01"):
    d, out = date.fromisoformat(start), []
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def bars_from(rows, start="2025-01-01"):
    """rows: (open, high, low, close, volume)."""
    return [{"ts": f"{d}T00:00:00", "open": o, "high": h, "low": l, "close": c, "volume": v}
            for d, (o, h, l, c, v) in zip(days(len(rows), start), rows)]


def rising(n, start=100.0, step=0.5):
    return [(start + i * step, start + i * step + 1, start + i * step - 0.2, start + i * step + 0.6, 1000) for i in range(n)]


def signals(key, bars, **change):
    cfg = bcfg.with_change(bcfg.strategy(key), change)
    return stk.find(key, bars, stk.indicators(bars), cfg)


class PatternTests(unittest.TestCase):
    def test_first_touch_waits_for_the_turn_and_needs_twenty_days_above(self):
        rows = rising(90)
        top = rows[-1][3]
        rows += [(top, top, top - 6.5, top - 6, 1000),                  # falls to the average
                 (top - 6, top - 5, top - 6.2, top - 5.5, 1000),        # no close above the previous high yet
                 (top - 5.4, top - 2, top - 5.6, top - 2.5, 1000)]      # turns up
        got = signals("first_touch", bars_from(rows))
        self.assertEqual([s["t"] for s in got], [92])
        self.assertAlmostEqual(got[0]["low"], top - 6.5)
        self.assertEqual(signals("first_touch", bars_from(rows[:92])), [])
        self.assertEqual(signals("first_touch", bars_from(rows), gap_bars=100), [])
        self.assertEqual(signals("first_touch", bars_from(rows), max_climax_atr=0.5), [])     # too steep a rise

    def pullback(self):
        rows = rising(80)
        t = rows[-1][3]
        return rows + [(t, t + 3, t, t + 2.5, 1000),                          # 80: the new high
                       (t + 2, t + 2.2, t - 1, t - .5, 1000), (t - .5, t, t - 2, t - 1.5, 1000),      # leg down
                       (t - 1.5, t + .5, t - 1.8, t + .2, 1000),               # 83: first bar above the previous high
                       (t, t + .3, t - 3, t - 2.5, 1000), (t - 2.5, t - 2, t - 4.5, t - 4, 1000),     # second leg down
                       (t - 4, t - 1, t - 4.2, t - 1.2, 1000)]                 # 86: the second one

    def test_second_entry_skips_the_first_bounce(self):
        bars = bars_from(self.pullback())
        self.assertEqual([s["t"] for s in signals("second_entry", bars)], [86])
        self.assertEqual([s["t"] for s in signals("second_entry", bars, entry_number=1, touch_atr=3)], [83])

    def panic(self, retest_volume=700):
        rows = [(100, 101, 99, 100, 1000)] * 60
        rows += [(100 - 2 * i, 100.5 - 2 * i, 97.5 - 2 * i, 98 - 2 * i, 1200) for i in range(5)]
        rows += [(89, 90, 80, 89.5, 4000)]                                    # 65: the panic candle
        rows += [(89.5, 92, 89, 91.5, 1500), (91.5, 92, 87, 87.5, 1000), (87, 87.2, 82, 82.5, 900), (82, 85, 81, 84.5, retest_volume)]
        return bars_from(rows)

    def test_panic_low_then_a_quiet_retest(self):
        got = signals("panic_retest", self.panic())
        self.assertEqual([s["t"] for s in got], [69])
        self.assertEqual(got[0]["low"], 80)
        self.assertEqual(signals("panic_retest", self.panic(retest_volume=5000)), [])
        self.assertEqual(signals("panic_retest", self.panic(), panic_volume=4.0), [])

    def breakout(self, dip_low=101.2):
        rows = [(100, 101, 99, 100, 1000)] * 60
        rows += [(100.5, 104, 100.4, 103.8, 2500), (103.8, 104, 102.5, 102.8, 900), (102.6, 103, dip_low, 102.4, 800), (102.4, 104.5, 102.2, 104.2, 1100)]
        return bars_from(rows)

    def test_breakout_then_a_dip_that_holds(self):
        self.assertEqual([s["t"] for s in signals("breakout_dip", self.breakout())], [63])
        self.assertEqual(signals("breakout_dip", self.breakout(dip_low=99.5)), [])          # fell back into the range
        self.assertEqual(signals("breakout_dip", self.breakout(), breakout_volume=3.0), [])

    def test_details_read_off_the_charts(self):
        """Optional settings, off in config/books.yaml; each only removes or adds what its chart shows."""
        for key in stk.KEYS:
            self.assertFalse({"buy_stop", "target_top_min_r", "min_close_pos", "max_red_run", "climax_days", "test_candle", "clear_atr",
                              "max_dip_volume"} & set(bcfg.strategy(key)), key)
        dip = bars_from(self.pullback())
        self.assertEqual(signals("second_entry", dip)[0]["top"], dip[80]["high"])
        self.assertEqual(len(signals("second_entry", dip, min_close_pos=0.75)), 1)
        self.assertEqual(signals("second_entry", dip, min_close_pos=0.99), [])
        self.assertEqual(len(signals("second_entry", dip, max_red_run=2)), 1)
        self.assertEqual(signals("second_entry", dip, max_red_run=1), [])
        quiet = self.breakout()
        self.assertEqual(len(signals("breakout_dip", quiet, max_dip_volume=1.0)), 1)
        self.assertEqual(signals("breakout_dip", quiet, max_dip_volume=0.5), [])
        self.assertEqual(len(signals("breakout_dip", quiet, clear_atr=0.5)), 1)
        self.assertEqual(signals("breakout_dip", quiet, clear_atr=3.0), [])
        # The test candle: red, small body, deep wick, some way above the panic low.
        rows = [(b["open"], b["high"], b["low"], b["close"], b["volume"]) for b in self.panic()[:67]]
        test = bars_from(rows + [(88.5, 88.6, 84, 88, 700)])
        self.assertEqual(signals("panic_retest", test), [])
        self.assertEqual([s["t"] for s in signals("panic_retest", test, test_candle=True, retest_atr=2.0)], [67])
        # Heavy volume the day before the wick candle.
        late = self.panic()
        late[64]["volume"], late[65]["volume"] = 4000, 1200
        self.assertEqual(signals("panic_retest", late), [])
        self.assertEqual(len(signals("panic_retest", late, climax_days=3)), 1)

    def test_signals_never_change_when_later_bars_arrive(self):
        rnd = random.Random(4)
        price, rows = 100.0, []
        for _ in range(700):
            o = price
            price = max(5, price * (1 + rnd.gauss(0.0012, 0.017)))
            rows.append((o, max(o, price) * (1 + abs(rnd.gauss(0, .006))), min(o, price) * (1 - abs(rnd.gauss(0, .006))), price,
                         1000 * rnd.lognormvariate(0, .6)))
        bars, total = bars_from(rows, "2023-01-02"), 0
        for key in stk.KEYS:
            loose = {"first_touch": {"gap_bars": 8}, "panic_retest": {"panic_volume": 1.5, "fall_atr": 2, "min_wick": .3}}.get(key, {})
            full = [(s["t"], s["low"]) for s in signals(key, bars, **loose)]
            total += len(full)
            for cut in (300, 451, 600):
                self.assertEqual([(s["t"], s["low"]) for s in signals(key, bars[:cut], **loose)], [f for f in full if f[0] < cut], key)
        self.assertGreater(total, 10)
        for key, chart in {"first_touch": {"gap_bars": 8, "min_close_pos": .75}, "second_entry": {"max_red_run": 2, "min_close_pos": .75},
                           "panic_retest": {"panic_volume": 1.5, "fall_atr": 2, "min_wick": .3, "climax_days": 3, "test_candle": True, "retest_atr": 2},
                           "breakout_dip": {"clear_atr": .2, "max_dip_volume": 1.2, "breakout_volume": 1.2}}.items():
            full = [(s["t"], s.get("top")) for s in signals(key, bars, **chart)]
            for cut in (300, 451, 600):
                self.assertEqual([(s["t"], s.get("top")) for s in signals(key, bars[:cut], **chart)], [f for f in full if f[0] < cut], key)


class FollowTests(unittest.TestCase):
    def plan(self, bars, t, **kw):
        cfg = bcfg.strategy("first_touch")
        return {**stk.plan({"t": t, "low": 98.0, "first": t, "rank": 1, "why": "x"}, bars, 2.0, cfg), **kw}

    def test_entry_next_open_stop_target_size_and_costs(self):
        rows = [(100, 101, 99, 100, 1)] * 5
        bars = bars_from(rows + [(100, 101, 99.5, 100.5, 1), (100.5, 106, 100, 105.5, 1)])
        p = self.plan(bars, 4)
        self.assertEqual(stk.follow(p, bars[:5], [])["status"], "waiting")
        one = stk.follow(p, bars[:6], [])
        self.assertEqual((one["status"], one["entry_price"], one["stop"], one["target"]), ("open", 100, 97.5, 105))
        done = stk.follow(p, bars, [])
        self.assertEqual((done["status"], done["exit_reason"], done["qty"]), ("closed", "target", 1000))     # Rs 1 lakh at most in one stock
        self.assertAlmostEqual(done["pnl_r"], 2 - 2 * 12 / 1e4 * 100 / 2.5, places=3)
        self.assertAlmostEqual(done["pnl_rupees"], done["pnl_r"] * 2.5 * 1000, delta=1)

    def test_buy_stop_and_old_high_target(self):
        bars = bars_from([(100, 101, 99, 100.5, 1000)] * 60 + [(100.5, 101.5, 100, 101, 1000), (101.2, 104.5, 101, 104, 1000), (104, 104.2, 103, 103.5, 1000)])
        base = bcfg.strategy("second_entry")
        sig = {"t": 59, "low": 98, "first": 57, "rank": 0, "why": "", "top": 106}
        p = stk.plan(sig, bars, 1.0, bcfg.with_change(base, {"buy_stop": True}))
        got = stk.follow(p, bars, [])
        self.assertEqual((got["entry_price"], got["entry_date"]), (101, bars[60]["ts"][:10]))        # the signal day's high
        self.assertEqual(got["status"], "open")
        self.assertEqual(stk.follow(p, bars[:60], [])["status"], "waiting")
        flat = bars[:60] + [{**bars[60], "high": 100.9}]
        self.assertEqual(stk.follow(p, flat, [])["status"], "not_entered")
        gap = bars[:60] + [{**bars[60], "open": 102, "high": 102.5, "low": 101.8}]
        self.assertEqual(stk.follow(p, gap, [])["entry_price"], 102)                                # a gap fills at the open
        cfg = bcfg.with_change(base, {"target_top_min_r": 1.0})
        self.assertEqual(stk.follow(stk.plan(sig, bars, 1.0, cfg), bars, [])["target"], 106)
        near = stk.follow(stk.plan({**sig, "top": 101.5}, bars, 1.0, cfg), bars, [])
        self.assertEqual((near["status"], near["exit_reason"]), ("not_entered", "the old high is too close"))

    def test_not_entered_and_void(self):
        rows = [(100, 101, 99, 100, 1)] * 5
        self.assertEqual(stk.follow(self.plan(bars_from(rows), 4), bars_from(rows + [(97, 98, 96, 97, 1)]), [])["exit_reason"], "opened below the stop")
        wide = stk.follow(self.plan(bars_from(rows), 4, low=80.0), bars_from(rows + [(100, 101, 99, 100, 1)]), [])
        self.assertEqual(wide["exit_reason"], "stop too far away")
        split = bars_from(rows + [(100, 101, 99, 100, 1), (50, 51, 49, 50, 1)])
        self.assertEqual(stk.follow(self.plan(split, 4), split, [6])["status"], "void")

    def test_account_limits(self):
        acc = {"max_new_per_day": 2, "max_open": 3}
        c = [{"symbol": s, "rank": r} for s, r in (("A", 1), ("B", 3), ("C", 2), ("D", 4))]
        held = [{"symbol": "D", "until": None}, {"symbol": "X", "until": "2026-01-05"}]
        self.assertEqual([x["symbol"] for x in stk.pick(c, held, "2026-01-05", acc)], ["B", "C"])      # X left that day
        self.assertEqual([x["symbol"] for x in stk.pick(c, held, "2026-01-04", acc)], ["B"])


def save_chain(day, symbol, spot, expiries, iv=0.13, lot=65, step=50, wide=20, skip=()):
    from backend.options import black76, store
    rows = []
    for e in expiries:
        T = max(1, (date.fromisoformat(e) - date.fromisoformat(day)).days)
        for n in range(-wide, wide + 1):
            k = round(spot / step) * step + n * step
            for kind in ("CE", "PE"):
                if (e, k, kind) in skip:
                    continue
                g = black76.greeks(spot, k, T / 365, .065, iv, kind)
                rows.append({"trade_date": day, "exchange": "x", "symbol": symbol, "expiry": e, "strike": float(k), "opt_type": kind,
                             "close": round(black76.price(spot, k, T / 365, .065, iv, kind), 2), "settle": 1.0, "underlying": spot, "oi": 1e5,
                             "volume": 500, "lot_size": lot, "days_to_expiry": T, "forward": spot, "iv": iv, "delta": g["delta"]})
    store.save_day(date.fromisoformat(day), "BSE" if symbol == "SENSEX" else "NSE", rows, "test")
    store.save_vix([{"trade_date": day, "close": 13.0}])


class OptionTests(IsolatedStateTestCase, unittest.TestCase):
    NEAR, FAR = "2026-12-08", "2026-12-29"

    def setUp(self):
        super().setUp()
        from backend.options.store import ensure_option_tables
        ensure_option_tables()
        p = mock.patch.object(opt.Data, "regime", lambda self, s, d: "SIDEWAYS")
        p.start()
        self.addCleanup(p.stop)
        e = mock.patch.object(opt.Data, "event", lambda self, a, b: None)
        e.start()
        self.addCleanup(e.stop)

    def open(self, key, **change):
        return opt.entry(key, "NIFTY", "2026-12-01", bcfg.with_change(bcfg.strategy(key), change), opt.Data())

    def test_iron_butterfly_legs_limits_and_exit(self):
        save_chain("2026-12-01", "NIFTY", 26010, [self.NEAR, self.FAR])
        pos, why = self.open("iron_butterfly")
        self.assertEqual(why, "")
        self.assertEqual([(g["side"], g["type"], g["strike"]) for g in pos["legs"]],
                         [("short", "CE", 26000), ("short", "PE", 26000), ("long", "CE", 26500), ("long", "PE", 25500)])
        self.assertAlmostEqual(pos["base"] + pos["worst"], 500, places=1)
        self.assertLessEqual(pos["risk"] * pos["lots"] * 65, 15000)
        save_chain("2026-12-02", "NIFTY", 26000, [self.NEAR, self.FAR], iv=.13)
        save_chain("2026-12-03", "NIFTY", 26000, [self.NEAR, self.FAR], iv=.08)         # volatility collapses: profit
        out = opt.follow(pos, opt.Data().days("NIFTY", "2026-12-01", "2026-12-31"), opt.Data())
        self.assertEqual((out["status"], out["exit_reason"], out["exit_date"]), ("closed", "take_profit", "2026-12-03"))
        self.assertGreater(out["extra"]["cost_r"], 0)
        gross = pos["base"] - (out["exit_price"])
        self.assertAlmostEqual(out["pnl_r"], gross / pos["risk"] - out["extra"]["cost_r"], places=2)
        self.assertAlmostEqual(out["pnl_rupees"], out["pnl_r"] * pos["risk"] * pos["lots"] * 65, delta=5)

    def test_a_big_move_stops_the_butterfly(self):
        save_chain("2026-12-01", "NIFTY", 26000, [self.NEAR, self.FAR])
        pos, _ = self.open("iron_butterfly")
        save_chain("2026-12-02", "NIFTY", 27000, [self.NEAR, self.FAR], wide=60)
        out = opt.follow(pos, ["2026-12-01", "2026-12-02"], opt.Data())
        self.assertEqual(out["exit_reason"], "stop")
        self.assertLess(out["pnl_r"], -1)
        self.assertGreaterEqual(out["extra"]["gross_points"], -pos["worst"] - 1)          # the bought legs cap the loss

    def test_calendar_buys_the_monthly_and_gains_from_time(self):
        save_chain("2026-12-01", "NIFTY", 26000, [self.NEAR, "2026-12-15", self.FAR])
        self.assertEqual(self.open("calendar_spread")[1], "not enough volatility history")
        pos, why = self.open("calendar_spread", max_iv_pct=None)
        self.assertEqual(why, "")
        self.assertEqual([(g["side"], g["strike"], g["expiry"]) for g in pos["legs"]], [("short", 26000, self.NEAR), ("long", 26000, self.FAR)])
        self.assertEqual(pos["last_day"], "2026-12-07")
        for d in ("2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"):
            save_chain(d, "NIFTY", 26000, [self.NEAR, "2026-12-15", self.FAR])
        out = opt.follow(pos, ["2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"], opt.Data())
        self.assertEqual(out["status"], "closed")
        self.assertGreater(out["extra"]["gross_points"], 0)

    def test_reasons_for_no_entry(self):
        save_chain("2026-12-01", "NIFTY", 26000, [self.NEAR, self.FAR], skip={(self.NEAR, 26000, "PE")})
        pos, _ = self.open("iron_butterfly")
        self.assertNotEqual(pos["legs"][0]["strike"], 26000)                               # nearest strike with both options traded
        self.assertEqual(self.open("iron_butterfly", max_vix=12)[1], "India VIX too high")
        self.assertEqual(self.open("iron_butterfly", min_days=1, max_days=3)[1], "no weekly expiry in the entry window")
        self.assertEqual(self.open("iron_butterfly", skip=[{"symbol": "NIFTY"}])[1], "left out by a rule")
        with mock.patch.object(opt.Data, "regime", lambda self, s, d: "STRONG_UP"):
            self.assertEqual(self.open("iron_butterfly")[1], "regime STRONG_UP")

    def test_missing_prices_on_the_exit_day(self):
        save_chain("2026-12-01", "NIFTY", 26000, [self.NEAR, self.FAR])
        pos, _ = self.open("iron_butterfly")
        save_chain("2026-12-08", "NIFTY", 26000, ["2026-12-15", self.FAR])
        self.assertEqual(opt.follow(pos, ["2026-12-08"], opt.Data())["status"], "void")

    def test_evening_run_opens_follows_and_never_rewrites(self):
        for s, spot, lot, step in (("NIFTY", 26000, 65, 50), ("SENSEX", 85000, 20, 100)):
            save_chain("2026-12-29", s, spot, ["2027-01-05", "2027-01-26"], lot=lot, step=step, wide=30)
        with mock.patch.object(journal, "date", mock.Mock(today=lambda: date(2026, 12, 29), fromisoformat=date.fromisoformat)):
            res = journal.run("options")["strategies"]["iron_butterfly"]
        self.assertEqual((res["new"], res["days"]), (2, ["2026-12-29"]))
        for s, spot, lot, step in (("NIFTY", 26000, 65, 50), ("SENSEX", 85000, 20, 100)):
            save_chain("2026-12-30", s, spot, ["2027-01-05", "2027-01-26"], iv=.06, lot=lot, step=step, wide=30)
        with mock.patch.object(journal, "date", mock.Mock(today=lambda: date(2026, 12, 30), fromisoformat=date.fromisoformat)):
            res = journal.run("options")["strategies"]["iron_butterfly"]
            rows = journal.trades("iron_butterfly")
            self.assertEqual({t["exit_reason"] for t in rows}, {"take_profit"})
            self.assertEqual(res["why"], {"NIFTY": "a trade is already open", "SENSEX": "a trade is already open"})     # closed that same day
            journal.run("options")
        self.assertEqual([t["updated_at"] for t in journal.trades("iron_butterfly")], [t["updated_at"] for t in rows])

    def _hours(self, moves):
        """1H NIFTY bars: flat at 26000 on 1 Dec, then ``moves`` (closes) on 2 Dec."""
        bars = lambda day, closes: [{"ts": f"{day}T{h:02d}:15:00", "open": c, "high": c, "low": c, "close": c} for h, c in enumerate(closes, 9)]   # noqa: E731
        by = {"2026-12-01": bars("2026-12-01", [26000] * 7), "2026-12-02": bars("2026-12-02", moves)}
        data = opt.Data()
        data.hourly = mock.Mock(bars=lambda s, d: (by.get(d, []), None))
        return data

    def test_backtest_sees_a_stop_inside_the_day(self):
        for d in ("2026-12-01", "2026-12-02"):
            save_chain(d, "NIFTY", 26000, [self.NEAR, "2026-12-15", self.FAR])
        for key, change in (("iron_butterfly", {}), ("calendar_spread", {"max_iv_pct": None})):
            pos, _ = self.open(key, **change)
            data = self._hours([26010, 26050, 26900, 26800, 26000, 26000, 26000])     # a spike that is gone by the close
            self.assertEqual(opt.follow(pos, ["2026-12-02"], data)["status"], "open", key)
            out = opt.follow(pos, ["2026-12-02"], data, hourly=True)
            self.assertEqual((out["exit_reason"], out["exit_date"], out["extra"]["at"]), ("stop", "2026-12-02", "12:15"), key)
            self.assertEqual(opt.follow(pos, ["2026-12-02"], self._hours([26000] * 6 + [26900]), hourly=True)["status"], "open")   # 15:15 bar: the close
            quiet = opt.follow(pos, ["2026-12-02"], opt.Data(), hourly=True)
            self.assertEqual((quiet["status"], quiet["extra"]["days_seen"], quiet["extra"]["days_hourly"]), ("open", 1, 0))

    def test_hourly_check_on_live_quotes(self):
        save_chain("2026-12-01", "NIFTY", 26000, [self.NEAR, "2026-12-15", self.FAR])
        contracts = lambda name, e: [{"strike": k, "instrument_type": t, "exchange": "NFO", "tradingsymbol": f"{e}-{k}-{t}"}   # noqa: E731
                                     for k in range(25000, 27001, 50) for t in ("CE", "PE")]
        ids = {}
        for key, change in (("iron_butterfly", {}), ("calendar_spread", {"max_iv_pct": None})):
            pos, _ = self.open(key, **change)
            journal.ensure_tables()
            ids[key] = (pos, journal._add(key, "NIFTY", "neutral", "2026-12-01", "SIDEWAYS", pos, opt.follow(pos, [], opt.Data())))
        fly, cal = ids["iron_butterfly"][0], ids["calendar_spread"][0]

        def check(at, move, drop=None):
            q = {f"NFO:{g['expiry']}-{g['strike']:g}-{g['type']}": {"last_price": g["price"]} for p in (fly, cal) for g in p["legs"]}
            q[f"NFO:{self.NEAR}-26500-CE"] = {"last_price": fly["legs"][2]["price"] + move}
            q.pop(drop, None)
            client = mock.Mock(quote=lambda ks: {k: q[k] for k in ks if k in q})
            with mock.patch("backend.marketdata.instruments.option_contracts", contracts):
                return journal.check_options(datetime.fromisoformat(at), client)

        first = lambda: next(t for t in journal.trades("iron_butterfly"))   # noqa: E731
        self.assertEqual(check("2026-12-01T12:17", 0)["checked"], 0)                      # not on the entry day
        self.assertEqual(check("2026-12-02T15:32", 0)["status"], "skipped")
        self.assertEqual(check("2026-12-02T10:17", 0)["checked"], 2)                      # the calendar's two expiries priced apart
        self.assertEqual((first()["status"], first()["extra"]["at"]), ("open", "10:17"))
        self.assertAlmostEqual(first()["extra"]["gross_points"], 0)
        self.assertEqual(check("2026-12-02T11:17", 999, drop=f"NFO:{self.NEAR}-26500-CE")["no_quotes"], ["NIFTY"])
        res = check("2026-12-02T12:17", fly["target"] + 1)
        self.assertEqual(res["closed"], [{"strategy": "iron_butterfly", "symbol": "NIFTY", "reason": "take_profit"}])
        self.assertEqual((first()["status"], first()["exit_date"], first()["extra"]["at"]), ("closed", "2026-12-02", "12:17"))
        self.assertEqual(check("2026-12-07T14:17", 0)["closed"], [])
        self.assertEqual(check("2026-12-07T15:17", 0)["closed"][0]["reason"], "day_before_expiry")
        with mock.patch("backend.system_state.is_paused", return_value=True):
            self.assertEqual(check("2026-12-07T15:17", 0)["reason"], "paused")

    def test_backtest_and_auto_tune_versions(self):
        from backend.autotune import runner
        d = days(24, "2026-12-01")
        for n, day in enumerate(d):
            exp = [e for e in ("2026-12-08", "2026-12-15", "2026-12-22", "2026-12-29", "2027-01-05", "2027-01-26") if e >= day]
            save_chain(day, "NIFTY", 26000 + 40 * (n % 3), exp)
        cfg = {**bcfg.strategy("iron_butterfly"), "symbols": ["NIFTY"]}
        s, trades = bb.run("iron_butterfly", d[0], d[-1], d[10], cfg=cfg)
        self.assertGreater(len(trades), 1)
        self.assertFalse(s["passed"])                                                     # far too few trades
        self.assertTrue(all(a["exit_date"] < b["entry_date"] for a, b in zip(trades, trades[1:]) if a["exit_date"]))
        live, tight = runner.run("iron_butterfly", [{}, {"wing_pct": 1.5}], date(2026, 12, 1), date(2027, 1, 1))
        self.assertEqual(len(live), sum(t["status"] == "closed" for t in trades))
        self.assertTrue(tight)


class StockJournalTests(IsolatedStateTestCase, unittest.TestCase):
    N = 12

    def setUp(self):
        super().setUp()
        rnd = random.Random(11)
        self.day = days(260, "2026-01-01")
        self.series = {}
        for s in range(self.N):
            price, rows = 100.0 + s, []
            for _ in self.day:
                o = price * (1 + rnd.gauss(0, .002))
                price = max(5, price * (1 + rnd.gauss(.0015, .014)))
                rows.append((o, max(o, price) * (1 + abs(rnd.gauss(0, .005))), min(o, price) * (1 - abs(rnd.gauss(0, .005))), price, 1000 * rnd.lognormvariate(0, .5)))
            self.series[s + 1] = bars_from(rows, "2026-01-01")
        self.last = len(self.day)
        for name, value in (("members", lambda kind=None: {"source": "list", "refreshed_on": "x", "stocks": [{"symbol": f"S{t}", "token": t} for t in self.series]}),
                            ("recent", lambda t: self.series[t][:self.last]), ("long_history", lambda t: self.series[t][:self.last]), ("nifty_token", lambda: 1)):
            p = mock.patch.object(universe, name, value)
            p.start()
            self.addCleanup(p.stop)
        cfg = bcfg.load()
        cfg["journal_start"] = self.day[150]
        cfg["strategies"]["first_touch"].update(gap_bars=5, enabled=True)
        for key in ("second_entry", "breakout_dip"):          # switched off since
            cfg["strategies"][key]["enabled"] = True
        cfg["stocks"].update(max_open=4, max_new_per_day=1)
        bcfg.set_override(cfg)
        self.addCleanup(bcfg.set_override, None)

    def test_day_by_day_journal_equals_the_backtest(self):
        first = 200
        for n in range(first, len(self.day)):
            self.last = n + 1
            self.assertEqual({r.get("reason") or r["status"] for r in journal.run("stocks")["strategies"].values()}, {"ok"})
        total = 0
        for key in bcfg.keys("stocks"):
            s, picked = bb.run(key, self.day[first], self.day[-1], None)
            mine = {(t["symbol"], t["signal_date"]): t for t in journal.trades(key) if t["status"] in ("open", "closed")}
            self.assertEqual(sorted(mine), sorted((t["symbol"], t["signal_date"]) for t in picked), key)
            for t in picked:
                m = mine[(t["symbol"], t["signal_date"])]
                self.assertEqual((m["status"], m["exit_date"], m["pnl_r"], m["regime"]), (t["status"], t["exit_date"], t["pnl_r"], t["regime"]))
            total += len(picked)
        self.assertGreater(total, 5)
        view = journal.today_view(self.day[-1])
        copies = {k for k in bcfg.keys() if bcfg.strategy(k).get("copy_of")}
        self.assertEqual({t["strategy"] for t in view["open"] if t["copy"]}, {t["strategy"] for t in view["open"]} & copies)
        self.assertEqual(view["open_n"], sum(t["status"] == "open" and t["strategy"] not in copies for t in journal.trades()))
        self.assertEqual(len(view["open"]), sum(t["status"] == "open" for t in journal.trades()))
        self.assertEqual(view["record"]["n"], sum(t["status"] == "closed" and t["strategy"] not in copies for t in journal.trades()))

    def test_journal_equals_the_backtest_with_the_chart_settings_on(self):
        data = bcfg.load()
        for key, ch in {"first_touch": {"buy_stop": True}, "second_entry": {"buy_stop": True, "target_top_min_r": .5},
                        "breakout_dip": {"buy_stop": True}}.items():
            data["strategies"][key].update(ch)
        bcfg.set_override(data)
        self.addCleanup(bcfg.set_override, None)
        self.test_day_by_day_journal_equals_the_backtest()
        self.assertTrue(any(t["exit_reason"] == "never traded above the signal day's high" for t in journal.trades(status="not_entered")))

    def test_ordinary_days_get_the_patterns_stop_distances(self):
        data = bb.StockData()
        cfg = bcfg.strategy("second_entry")
        with mock.patch.object(bb.StockData, "regime", lambda self, d: "STRONG_UP" if d > "2026-08" else "SIDEWAYS"):
            res = bb.run_stocks("second_entry", cfg, self.day[60], self.day[-1], data)
            strong = bb.run_stocks("second_entry", bcfg.with_change(cfg, next(
                v["set"] for v in __import__("backend.autotune.spec", fromlist=["x"]).STRATEGIES["second_entry"]["variants"] if v["key"] == "strong_up")),
                self.day[60], self.day[-1], data)
        atr = {(s["symbol"], d): a for s in data.stocks for d, a in zip(s["days"], s["x"]["atr"])}
        far = lambda rows: {round((t["entry_price"] - t["stop"]) / atr[(t["symbol"], t["signal_date"])], 1) for t in rows}   # noqa: E731
        self.assertGreater(len(res["control"]), 5)
        self.assertGreater(len(far(res["control"])), 1)
        self.assertLessEqual(max(far(res["control"])), max(far(res["all"] + res["picked"])) + .1)
        self.assertEqual({t["regime"] for t in strong["picked"] + strong["control"]}, {"STRONG_UP"})
        s = bb.summarize("second_entry", cfg, res, self.day[150])
        self.assertEqual(s["strong_up"]["ordinary"]["all"]["n"], sum(t["regime"] == "STRONG_UP" and t["status"] == "closed" for t in res["control"]))

    def test_a_rule_change_touches_neither_open_nor_closed_trades(self):
        for n in range(200, 240):
            self.last = n + 1
            journal.run("stocks")
        before = {t["id"]: t for t in journal.trades()}
        self.assertTrue(before)
        cfg = bcfg.load()
        for key in stk.KEYS:
            cfg["strategies"][key].update(target_r=9.0, enabled=False)
        bcfg.set_override(cfg)
        self.last = len(self.day)
        journal.run("stocks")
        after = {t["id"]: t for t in journal.trades()}
        self.assertEqual(set(after), set(before))                                         # switched off: nothing new
        for i, t in before.items():
            self.assertEqual(after[i]["plan"], t["plan"])
            if t["status"] == "closed":
                self.assertEqual(after[i], t)

    def test_wide_list_and_turnover_floor_work_the_same_in_journal_and_backtest(self):
        """29 Dec 2026: ``universe: wide`` looks at more stocks; a stock that trades too little is left out."""
        stocks = [{"symbol": f"S{t}", "token": t} for t in self.series]
        turnover = {t: stk.indicators(b)["turnover_cr"][-1] for t, b in self.series.items()}
        floor = sorted(turnover.values())[2]
        cfg = bcfg.load()
        for key in stk.KEYS:
            cfg["strategies"][key].update(universe="wide" if key != "first_touch" else None, min_turnover_cr=floor)
        bcfg.set_override(cfg)
        with mock.patch.object(universe, "members", lambda kind=None: {"source": kind or "list", "refreshed_on": "x", "stocks": stocks if kind == "wide" else stocks[:6]}):
            self.test_day_by_day_journal_equals_the_backtest()
            data = bb.StockData(kind="wide")
            self.assertEqual(([s["symbol"] for s in data.stocks], len(data.stocks)), ([s["symbol"] for s in stocks], self.N))
            self.assertEqual(data.covered_from(self.day[100]), self.N)                      # read twice: a list, not a one-off
        seen = {k: {t["symbol"] for t in journal.trades(k)} for k in ("first_touch", "second_entry")}
        self.assertLessEqual(seen["first_touch"], {f"S{t}" for t in range(1, 7)})
        self.assertTrue(seen["second_entry"] - {f"S{t}" for t in range(1, 7)})

    def test_a_wide_version_without_prices_fails_alone(self):
        from backend.autotune import runner
        with mock.patch.object(runner, "_book_split", lambda key: self.day[150]), mock.patch.object(bb.StockData, "covered_from", lambda self, d: 60):
            base, wide = runner.run("breakout_dip", [{}, {"universe": "wide"}], date.fromisoformat(self.day[60]), date.fromisoformat(self.day[-1]))
        self.assertIsInstance(base, list)
        self.assertIn("NIFTY 500", str(wide))

    def test_waits_until_most_stocks_have_the_day(self):
        self.last = 210
        with mock.patch.object(universe, "recent", lambda t: self.series[t][:210 if t < 4 else 209]):
            res = journal.run("stocks")["strategies"]["second_entry"]
        self.assertEqual(res["days"], [self.day[208]])

    def test_auto_tune_needs_the_older_prices(self):
        from backend.autotune import runner
        with self.assertRaisesRegex(RuntimeError, "Download older prices"):
            runner.run("panic_retest", [{}], date(2016, 1, 1), date(2026, 12, 1))


class SensexRegimeTests(IsolatedStateTestCase, unittest.TestCase):
    def test_days_before_the_sensex_history_use_nifty(self):
        """SENSEX has about 400 days of prices: older backtest days read UNSTABLE and were skipped."""
        from backend.options import spreads
        n = 700
        d = days(n, "2024-01-01")
        up = [{"ts": f"{x}T00:00:00", "open": c, "high": c + 1.5, "low": c - 1, "close": c + .8, "volume": 0} for x, c in zip(d, (100 + .5 * i for i in range(n)))]
        down = [{**b, "open": 900 - b["open"], "high": 901 - b["open"], "low": 898.5 - b["open"], "close": 899.2 - b["open"]} for b in up]
        store = {1: up, 2: down[-280:]}
        with mock.patch("backend.marketdata.candles.get_candles", lambda t, i, **k: store[t]), \
                mock.patch("backend.marketdata.instruments.spot_instrument", lambda s: {"instrument_token": {"NIFTY": 1, "SENSEX": 2}[s]}):
            data, cfg, cache = opt.Data(), spreads.settings(), {}
            for i, want in ((300, "STRONG_UP"), (500, "STRONG_UP"), (690, "STRONG_DOWN")):
                self.assertEqual(data.regime("SENSEX", d[i]), want, i)
                self.assertEqual(spreads._regime_on("SENSEX", d[i], cfg, cache), want, i)
                self.assertEqual(data.regime("NIFTY", d[i]), "STRONG_UP")


class UniverseTests(IsolatedStateTestCase, unittest.TestCase):
    def test_list_download_and_history_join(self):
        from backend.marketdata.store import ensure_marketdata_tables
        ensure_marketdata_tables()
        text = "Company Name,Industry,Symbol,Series,ISIN Code\n" + "\n".join(f"C{i},IT,S{i},EQ,I{i}" for i in range(200))
        self.assertEqual(universe.refresh(lambda u: text)["symbols"], 200)
        self.assertEqual(universe.refresh(lambda u: 1 / 0)["status"], "fresh")
        self.assertEqual(universe.members()["source"], "most_traded")                      # no prices for them yet
        import backend.marketdata.candles as c
        rows = {"day": [("2026-01-05", 50), ("2026-01-06", 51)], "day_long": [("2020-01-01", 20), ("2026-01-05", 50)]}
        fake = lambda tok, interval, **k: [{"ts": d, "open": x, "high": x, "low": x, "close": x, "volume": 1} for d, x in rows[interval]]   # noqa: E731
        with mock.patch.object(c, "get_candles", fake):
            self.assertEqual([b["ts"] for b in universe.long_history(1)], ["2020-01-01", "2026-01-05", "2026-01-06"])
            rows["day"][0] = ("2026-01-05", 100)                                           # split since: the two don't fit
            self.assertEqual([b["ts"] for b in universe.long_history(1)], ["2020-01-01", "2026-01-05"])


class ReviewChangesTests(unittest.TestCase):
    def test_changes_after_the_backtest_review(self):
        """28 Dec 2026: second entry off, butterfly stop 25%, two test copies next to their originals."""
        self.assertFalse(bcfg.strategy("second_entry")["enabled"])
        self.assertEqual(bcfg.strategy("iron_butterfly")["stop_pct"], 25)
        for key, base, change in (("panic_quiet", "panic_retest", {"max_retest_volume": 0.7}),
                                  ("breakout_tight", "breakout_dip", {"max_range_atr": 6, "min_body": 0.7}),
                                  ("iron_butterfly_3_12", "iron_butterfly", {"min_days": 3, "max_days": 12})):
            a, b = bcfg.strategy(key), bcfg.strategy(base)
            own = ("key", "label", "note", "copy_of", "enabled", "off_since")       # the original breakout is off since 29 Dec 2026
            self.assertEqual({k: v for k, v in a.items() if k not in own}, {**{k: v for k, v in b.items() if k not in own}, **change})
            self.assertEqual(bcfg.rule_of(key, a), base)
            self.assertTrue(a["enabled"])


class SectionTests(IsolatedStateTestCase, unittest.TestCase):
    def test_review_prompt_and_schedule(self):
        from backend.books import review
        self.assertIsNone(review.due(datetime(2027, 1, 2, 8, 0)))
        self.assertEqual(review.due(datetime(2027, 1, 2, 9, 0)), date(2026, 12, 28))
        self.assertIn("no trades or backtests", review.run(date(2026, 12, 28))["ai_status"])
        journal.ensure_tables()
        journal._add("first_touch", "TCS", "long", "2026-12-28", "SIDEWAYS", {"why": "x"},
                     {"status": "closed", "entry_date": "2026-12-29", "exit_date": "2026-12-31", "exit_reason": "stop", "pnl_r": -1.05, "pnl_rupees": -5250})
        seen = []
        res = review.run(date(2026, 12, 28), llm_call=lambda p: (seen.append(p), ("## What to watch\nx", "m"))[1])
        self.assertEqual((res["ai_status"], res["closed"]), ("ok", 1))
        self.assertIn("ordinary days", seen[0])
        self.assertEqual(review.reviews()[0]["ai_review"], "## What to watch\nx")

    def test_auto_tune_groups_stay_apart(self):
        from backend.autotune import engine, promote, spec as S
        from backend.db import get_db
        engine.ensure_tables()
        with get_db() as conn:
            for k in ("trend_ewma", "first_touch"):
                conn.execute("INSERT INTO autotune_runs (status, params, results) VALUES ('done', ?, '{}')", (json.dumps({"strategies": [k]}),))
        self.assertEqual([r["id"] for r in engine.list_runs()], [1])
        self.assertEqual([r["id"] for r in engine.list_runs(group="books")], [2])
        self.assertEqual(engine.active_strategies("books"), [k for k in bcfg.keys(enabled_only=True) if not bcfg.strategy(k).get("copy_of")])
        self.assertNotIn("first_touch", engine.active_strategies("books"))
        section, e = promote.entry({"id": 4, "strategy": "first_touch", "label": "x", "change": {"exit.trail_atr": 2.0, "gap_bars": 30}})
        self.assertEqual(section, "books")
        s = bcfg.with_change(bcfg.strategy("first_touch"), e["set"])
        self.assertEqual((s["gap_bars"], s["exit"]["mode"], s["exit"]["trail_atr"]), (30, "breakeven_trail", 2.0))
        from backend import tuned
        self.assertEqual(tuned.parse(promote.new_file("", {"id": 4, "strategy": "first_touch", "label": "x", "change": {"gap_bars": 30}}))["books"][0]["set"],
                         {"gap_bars": 30})
        for key in S.STRATEGIES:
            if S.STRATEGIES[key]["kind"] != "books":
                continue
            cfg, keys = bcfg.strategy(key), [v["key"] for v in S.STRATEGIES[key]["variants"]]
            self.assertEqual(set(S.STRATEGIES[key]["knobs"]) - set(cfg) - {k for k in S.STRATEGIES[key]["knobs"] if k.startswith("exit.")}, set())
            for v in S.STRATEGIES[key]["variants"]:
                self.assertNotEqual(bcfg.with_change(cfg, v["set"]), cfg, (key, v["key"]))
                self.assertTrue(v.get("neighbour") is None or v["neighbour"] in keys)

    def test_api(self):
        with fresh_test_client() as client:
            from tests._support import csrf_headers, login
            login(client)
            got = client.get("/api/books").json()
            self.assertEqual([s["key"] for s in got["strategies"]], bcfg.keys())
            for s in got["strategies"]:
                self.assertNotIn("_", s["rules"])                 # settings are shown as numbers
            self.assertEqual(client.get("/api/books/journal").json(), {"trades": []})
            self.assertEqual(client.get("/api/books/today").json()["open"], [])
            self.assertEqual(client.get("/api/autotune?group=books").json()["strategies"][0]["key"], "iron_butterfly")
            self.assertEqual([s["key"] for s in got["strategies"] if s["off_since"]], ["first_touch", "second_entry", "breakout_dip"])
            self.assertEqual({s["key"]: s["copy_of"] for s in got["strategies"] if s["copy_of"]},
                             {"panic_quiet": "panic_retest", "breakout_tight": "breakout_dip", "iron_butterfly_3_12": "iron_butterfly"})
            for key in ("nope", "first_touch"):                       # unknown, switched off
                bad = client.post("/api/books/backtests", json={"strategies": [key]}, headers=csrf_headers(client))
                self.assertEqual(bad.status_code, 400)

    def test_scheduler_runs_them_and_the_review(self):
        from backend.scheduler import MarketDataScheduler
        s = MarketDataScheduler()
        with mock.patch.dict("os.environ", {"TRADINGAGENTS_RESEARCH": "on"}), mock.patch.object(journal, "run", return_value={"status": "ok"}) as run:
            s._books("options", datetime(2026, 12, 28, 19, 5))
            run.assert_called_once_with("options")
            self.assertEqual(s._books_review(datetime(2026, 12, 28, 9, 0)), [])
            with mock.patch("backend.books.review.run", return_value={"status": "ok"}) as rev:
                self.assertEqual(s._books_review(datetime(2027, 1, 2, 9, 0)), ["books:review"])
                self.assertEqual(s._books_review(datetime(2027, 1, 2, 9, 1)), [])
                rev.assert_called_once()


if __name__ == "__main__":
    unittest.main()
