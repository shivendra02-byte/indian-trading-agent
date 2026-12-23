"""Shadow v2 option spreads (agreed 4 Dec 2026): 2H/1H regime, confirmation, entry, expiry by
trading days, wings, the shadow book (never alerted, own AI budget), the 1H follow, the gap model,
the scheduler job and the journal's shadow view. Synthetic bars, fake Kite client, no network."""

from __future__ import annotations

import json
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.options import spread_v2 as v2
from backend.options import spreads
from tests._support import IsolatedStateTestCase, RetiredDec22On


def bars(closes, start="2026-11-02T09:15:00", minutes=60, wick=5.0):
    t = datetime.fromisoformat(start)
    out, prev = [], closes[0]
    for c in closes:
        o = prev
        out.append({"ts": t.isoformat(timespec="seconds"), "open": o, "high": max(o, c) + wick,
                    "low": min(o, c) - wick, "close": c, "volume": 0})
        prev = c
        t += timedelta(minutes=minutes)
    return out


def session_h1(day: date, closes):
    """Seven Kite-style 1H bars of one session: 09:15 … 15:15 (the last one 15 minutes long)."""
    starts = ["09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15"]
    out, prev = [], closes[0]
    for s, c in zip(starts, closes):
        out.append({"ts": f"{day.isoformat()}T{s}:00", "open": prev, "high": max(prev, c) + 3,
                    "low": min(prev, c) - 3, "close": c, "volume": 0})
        prev = c
    return out


class BarsTests(unittest.TestCase):
    def test_2h_bars_fold_the_last_quarter_hour(self):
        h1 = session_h1(date(2026, 11, 25), [100, 101, 102, 103, 104, 105, 106])
        h2 = v2.resample_2h(h1)
        self.assertEqual([b["ts"][11:16] for b in h2], ["09:15", "11:15", "13:15"])
        self.assertEqual(h2[2]["close"], 106)                       # 15:15 stub joined the 13:15 bar
        self.assertEqual(v2.bar_end(h2[2], "2h"), datetime(2026, 11, 25, 15, 30))
        self.assertEqual(v2.bar_end(h2[0], "2h"), datetime(2026, 11, 25, 11, 15))
        self.assertEqual(len(v2.completed(h2, "2h", datetime(2026, 11, 25, 15, 20))), 2)

    def test_frames_per_variant(self):
        f = v2.frames([], [{"ts": "a"}], [{"ts": "b"}], "1h")
        self.assertEqual((f["confirm"], f["entry"]), ([{"ts": "a"}], [{"ts": "b"}]))


class RegimeTests(unittest.TestCase):
    RC = dict(v2.DEFAULTS["regime"])

    def test_trend_range_and_buffer(self):
        up = bars([20000 + 25 * i + (20 if i % 2 else -20) for i in range(200)])
        labels = v2.regime_labels(up, self.RC)
        self.assertEqual(labels[-1], "TREND_UP")
        down = bars([30000 - 25 * i + (20 if i % 2 else -20) for i in range(200)])
        self.assertEqual(v2.regime_labels(down, self.RC)[-1], "TREND_DOWN")
        flat = bars([20000 + (40 if i % 4 < 2 else -40) for i in range(200)], wick=10)
        self.assertEqual(v2.regime_labels(flat, self.RC)[-1], "RANGE")
        self.assertEqual(v2.confirmed_labels(["RANGE", "TREND_UP", "TREND_UP"], 2), ["TRANSITION", "TRANSITION", "TREND_UP"])
        self.assertEqual(v2.confirmed_labels(["TREND_UP", "RANGE"], 2)[-1], "TRANSITION")
        self.assertEqual(v2.regime_labels(up[:40], self.RC)[-1], None)     # too short

    def test_volatility_spike(self):
        closes = [20000 + 25 * i + (20 if i % 2 else -20) for i in range(200)]
        b = bars(closes)
        b[-1] = {**b[-1], "high": b[-1]["close"] + 900, "low": b[-1]["close"] - 900}
        self.assertEqual(v2.regime_labels(b, self.RC)[-1], "VOLATILE")

    def test_regime_flip_rule(self):
        self.assertTrue(v2.regime_flipped("TREND_DOWN", "up"))
        self.assertTrue(v2.regime_flipped("VOLATILE", "up"))
        self.assertFalse(v2.regime_flipped("TRANSITION", "up"))
        self.assertFalse(v2.regime_flipped("RANGE", "up"))
        self.assertTrue(v2.regime_flipped("TREND_UP", "range"))
        self.assertFalse(v2.regime_flipped("TRANSITION", "range"))


class EntryTests(unittest.TestCase):
    CFG = {**v2.DEFAULTS}

    def entry_bars(self, start="2026-11-25T09:15:00"):
        closes = [20000 + 6 * i for i in range(70)]
        closes += [closes[-1] - d for d in (20, 40, 55, 50, 35)] + [closes[-1] + 30]
        return bars(closes, start=start, minutes=5, wick=2)

    def test_trigger_after_a_pullback(self):
        setup, why = v2.entry_trigger(self.entry_bars(), "up", self.CFG)
        self.assertEqual(setup["kind"], "pullback", why)
        self.assertIsNone(v2.entry_trigger(self.entry_bars(), "down", self.CFG)[0])
        straight = bars([20000 + 6 * i for i in range(80)], minutes=5, wick=2)
        self.assertIsNone(v2.entry_trigger(straight, "up", self.CFG)[0])       # no pullback, no entry

    def test_confirmation(self):
        up = bars([20000 + 10 * i + (25 if i % 6 < 3 else -25) for i in range(120)], minutes=15)
        ok, why = v2.confirm(up, "up", self.CFG)
        self.assertTrue(ok, why)
        self.assertFalse(v2.confirm(up, "down", self.CFG)[0])

    def test_evaluate_and_invalid_level(self):
        reg = bars([20000 + 25 * i + (60 if i % 6 < 3 else -60) for i in range(200)], minutes=60)
        con = bars([20000 + 10 * i + (25 if i % 6 < 3 else -25) for i in range(120)], minutes=15)
        ent = self.entry_bars(start="2026-11-25T03:40:00")                 # last bar 09:55–10:00 today
        end = v2.bar_end(ent[-1], "5m")
        now = end + timedelta(minutes=1)
        ev = v2.evaluate("1h", "TREND_UP", reg, con, ent, now, self.CFG)
        self.assertEqual(ev["signal"]["direction"], "up", ev)
        self.assertLess(ev["signal"]["invalid"], reg[-1]["close"])
        self.assertIsNone(v2.evaluate("1h", "TRANSITION", reg, con, ent, now, self.CFG)["signal"])
        self.assertIsNone(v2.evaluate("1h", "VOLATILE", reg, con, ent, now, self.CFG)["signal"])
        late = v2.evaluate("1h", "TREND_UP", reg, con, ent, now + timedelta(days=1), self.CFG)
        self.assertIsNone(late["signal"])                                    # yesterday's bar never triggers


class ExpiryAndWingTests(unittest.TestCase):
    def test_trading_days_and_pick(self):
        # Fri 4 Dec 2026 → Tue 8 Dec: Mon, Tue = 2 trading days; Tue 15 Dec = 7
        self.assertEqual(v2.trading_days_to(date(2026, 12, 4), "2026-12-08"), 2)
        self.assertEqual(v2.trading_days_to(date(2026, 12, 4), "2026-12-15"), 7)
        cfg = {**v2.DEFAULTS}
        el = v2.eligible_expiries(date(2026, 12, 4), ["2026-12-08", "2026-12-15", "2026-12-22", "2026-12-29"], cfg)
        self.assertEqual(el, ["2026-12-08", "2026-12-15", "2026-12-22"])     # 2, 7, 12 trading days
        self.assertEqual(v2.pick_expiry(el, debit=False), "2026-12-22")      # credit: furthest
        self.assertEqual(v2.pick_expiry(el, debit=True), "2026-12-08")       # debit: nearest
        self.assertIsNone(v2.pick_expiry([], debit=False))
        too_close = v2.eligible_expiries(date(2026, 12, 7), ["2026-12-08"], cfg)
        self.assertEqual(too_close, [])                                      # 1 trading day: no

    def test_wing_is_a_share_of_spot(self):
        nifty = [{"strike": 26000 + 50 * i} for i in range(10)]
        sensex = [{"strike": 85000 + 100 * i} for i in range(10)]
        cfg = {**v2.DEFAULTS}
        self.assertEqual(v2.wing_points(26000, nifty, cfg), 200)
        self.assertEqual(v2.wing_points(85000, sensex, cfg), 600)

    def test_gap_model(self):
        cfg = {**v2.DEFAULTS}
        sp = {"strategy": "bull_put", "credit": 30.0, "width": 200.0,
              "legs": [{"type": "PE", "strike": 25500, "side": "short"}, {"type": "PE", "strike": 25300, "side": "long"}]}
        self.assertIsNone(v2.gap_exit_value(sp, 25600, cfg))                 # above the short strike
        self.assertIsNone(v2.gap_exit_value(sp, 25460, cfg))                 # intrinsic 40 < stop 60
        self.assertEqual(v2.gap_exit_value(sp, 25400, cfg), 100.0)           # gapped through the stop
        self.assertEqual(v2.gap_exit_value(sp, 25000, cfg), 200.0)           # capped at the width
        self.assertIsNone(v2.gap_exit_value({**sp, "strategy": "bull_call"}, 25000, cfg))


def live_rows(expiry="2026-12-15", spot=26000.0):
    def r(strike, t, mid, delta):
        sym = f"NIFTY{expiry}{strike}{t}"
        return {"symbol": "NIFTY", "expiry": expiry, "strike": float(strike), "opt_type": t, "close": mid, "settle": None,
                "bid": mid - 0.5, "ask": mid + 0.5, "oi": 5000, "delta": delta, "iv": 0.12, "forward": spot,
                "tradingsymbol": sym, "exchange": "NFO"}
    return [r(25500, "PE", 45.0, -0.18), r(25300, "PE", 12.0, -0.07), r(25550, "PE", 50.0, -0.21),
            r(26000, "CE", 160.0, 0.5), r(26200, "CE", 80.0, 0.33), r(26000, "PE", 150.0, -0.5)]


class FakeKite:
    def __init__(self, prices):
        self.prices = prices

    def quote(self, keys):
        return {k: {"last_price": self.prices[k], "depth": {"buy": [{"price": self.prices[k] - 0.5}],
                                                          "sell": [{"price": self.prices[k] + 0.5}]}}
                for k in keys if k in self.prices}


class ShadowBookTests(RetiredDec22On, IsolatedStateTestCase, unittest.TestCase):
    NOW = datetime(2026, 12, 4, 11, 1)

    def setUp(self):
        super().setUp()
        self.sig = {"variant": "2h", "regime": "TREND_UP", "signal": {
            "direction": "up", "kind": "pullback", "invalid": 25800.0, "signal_ts": "2026-12-04T10:45:00",
            "trigger_close": 26010.0}}
        self.fire = True
        none = {"regime": "TRANSITION", "signal": None, "reason": "no spread in a TRANSITION regime"}
        self.patches = [
            mock.patch.object(v2, "source_bars", return_value={"h1": [], "m15": [], "m5": []}),
            mock.patch.object(v2, "evaluate_now", side_effect=lambda variant, *a, **k:
                              ({**self.sig, "variant": variant} if self.fire and variant == "2h" else dict(none))),
            mock.patch("backend.marketdata.instruments.option_expiries",
                       return_value=["2026-12-08", "2026-12-15", "2026-12-22"]),
            mock.patch("backend.marketdata.instruments.option_contracts", return_value=[{"lot_size": 65}]),
            mock.patch.object(spreads, "live_chain", side_effect=lambda c, s, e, d, cfg: (live_rows(e), 26000.0, 13.0)),
            mock.patch.object(spreads, "iv_percentile", return_value=45.0),
            mock.patch.object(spreads, "_blocked", return_value=None),
            mock.patch.object(spreads, "_send", side_effect=AssertionError("v2 must never send Telegram")),
        ]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        super().tearDown()

    def llm(self, prompt):
        self.prompts = getattr(self, "prompts", []) + [prompt]
        return json.dumps({"decision": "approve", "confidence": 80, "reasons": ["trend"], "risks": []}), "m"

    def test_config(self):
        cfg = v2.settings()
        self.assertTrue(cfg["enabled"])
        # 4 Dec 2026 trim: the 1h book is off, bull calls fall back to the bull put
        self.assertEqual((cfg["variants"], cfg["symbols"]), (["2h", "2h_daily", "v3"], ["NIFTY", "SENSEX"]))
        self.assertEqual(cfg["no_debit"], ["bull_call"])
        self.assertEqual((cfg["min_dte"], cfg["max_dte"], cfg["ai_reviews_per_day"]), (2, 13, 2))
        self.assertEqual(cfg["confirm_bars"], {"2h": 1, "1h": 2})

    def test_scan_records_in_the_shadow_book_only(self):
        res = v2.scan(self.NOW, client=object(), llm_call=self.llm)
        self.assertEqual(sorted(res["new"]), ["v2_2h NIFTY", "v2_2h SENSEX"], res)
        rows = v2.spreads("open")
        nifty = [r for r in rows if r["symbol"] == "NIFTY"][0]
        self.assertEqual((nifty["strategy"], nifty["expiry"], nifty["dte"], nifty["lot_size"]),
                         ("bull_put", "2026-12-22", 12, 65))                  # credit: furthest eligible weekly
        self.assertEqual(nifty["legs"][0]["strike"], 25500.0)
        self.assertEqual(spreads.spreads("open"), [])                       # nothing in the live book
        self.assertEqual(spreads.evaluations_today(self.NOW.date()), 0)     # nor the live AI budget
        self.assertEqual(v2.evaluations_today(self.NOW.date()), 1)          # best one reviewed, the other not_sent
        decisions = sorted(r["decision"] for r in rows)
        self.assertEqual(decisions, ["approved", "shortlisted"])
        self.assertIn("SHADOW", self.prompts[0])
        again = v2.scan(self.NOW + timedelta(minutes=15), client=object(), llm_call=self.llm)
        self.assertEqual(again["results"]["v2_2h"]["NIFTY"], "spread already open")
        self.assertNotIn("v2_1h", again["results"])                         # 1h book off since 4 Dec 2026

    def test_own_ai_budget_of_two(self):
        v2.scan(self.NOW, client=object(), llm_call=self.llm)
        with v2.get_db() as conn:
            conn.execute("UPDATE option_spreads_shadow SET status='closed'")
        self.sig["signal"]["signal_ts"] = "2026-12-04T11:00:00"
        v2.scan(self.NOW + timedelta(minutes=15), client=object(), llm_call=self.llm)
        with v2.get_db() as conn:
            conn.execute("UPDATE option_spreads_shadow SET status='closed'")
        self.sig["signal"]["signal_ts"] = "2026-12-04T11:15:00"
        res = v2.scan(self.NOW + timedelta(minutes=30), client=object(), llm_call=self.llm)
        self.assertEqual(v2.evaluations_today(self.NOW.date()), 2)
        self.assertTrue(any(r.get("reason", "").startswith("v2 AI budget used") for r in res["reviews"]), res)

    def test_low_iv_buys_the_nearest_debit_spread(self):
        real = v2.settings
        with mock.patch.object(spreads, "iv_percentile", return_value=10.0), \
                mock.patch.object(v2, "settings", lambda: {**real(), "no_debit": []}):
            v2.scan(self.NOW, client=object(), llm_call=self.llm)
        nifty = [r for r in v2.spreads("open") if r["symbol"] == "NIFTY"][0]
        self.assertEqual((nifty["strategy"], nifty["expiry"], nifty["dte"]), ("bull_call", "2026-12-08", 2))

    def test_no_bull_call_keeps_the_bull_put(self):
        """4 Dec 2026 trim: bull calls lost in every v2 book; cheap IV now keeps the credit spread."""
        with mock.patch.object(spreads, "iv_percentile", return_value=10.0):
            v2.scan(self.NOW, client=object(), llm_call=self.llm)
        nifty = [r for r in v2.spreads("open") if r["symbol"] == "NIFTY"][0]
        self.assertEqual((nifty["strategy"], nifty["expiry"]), ("bull_put", "2026-12-22"))
        cfg = {**v2.settings(), "debit_below_iv_pct": 30}
        self.assertEqual(v2.choose_strategy("up", 10.0, None, cfg), "bull_put")
        self.assertEqual(v2.choose_strategy("down", 10.0, None, cfg), "bear_put")

    def follow(self, close, label, at):
        h1 = [{"ts": "2026-12-04T11:15:00", "open": 25990, "high": 26000, "low": 25940, "close": close}]
        legs = [l for r in v2.spreads("open") for l in r["legs"]]
        kite = FakeKite({f"NFO:{l['tradingsymbol']}": (40.0 if l["side"] == "short" else 11.0) for l in legs})
        with mock.patch.object(v2, "source_bars", return_value={"h1": h1, "m15": [], "m5": []}), \
                mock.patch.object(v2, "regime_now", return_value=label):
            return v2.follow(at, client=kite)

    def test_follow_holds_then_closes_on_invalidation(self):
        v2.scan(self.NOW, client=object(), llm_call=self.llm)
        out = self.follow(25950.0, "TRANSITION", datetime(2026, 12, 4, 12, 17))
        self.assertEqual((out["followed"], out["closed"]), (2, []))
        self.assertEqual(v2.spreads("open")[0]["last_value"], 29.0)
        out = self.follow(25790.0, "TRANSITION", datetime(2026, 12, 4, 13, 17))   # 1H close below the 2H swing
        self.assertEqual({c["reason"] for c in out["closed"]}, {"invalidated"})
        done = [r for r in v2.spreads("closed") if r["symbol"] == "NIFTY"][0]
        self.assertAlmostEqual(done["extra"]["gross_points"], 33.0 - 29.0)
        self.assertAlmostEqual(done["pnl_points"], 4.0 - done["extra"]["cost_points"], places=2)   # 23 Dec 2026: after costs

    def test_follow_closes_on_regime_flip(self):
        v2.scan(self.NOW, client=object(), llm_call=self.llm)
        out = self.follow(25950.0, "TREND_DOWN", datetime(2026, 12, 4, 13, 17))
        self.assertEqual({(c["symbol"], c["reason"]) for c in out["closed"]},
                         {("NIFTY", "regime_flip"), ("SENSEX", "regime_flip")})

    def test_journal_shadow_view(self):
        from backend.routers.options import spreads_status
        v2.scan(self.NOW, client=object(), llm_call=self.llm)
        live, shadow, both = spreads_status("live"), spreads_status("shadow"), spreads_status("all")
        self.assertEqual(live["open"], [])
        self.assertEqual({r["book"] for r in shadow["open"]}, {"v2_2h"})
        self.assertEqual(len(both["open"]), 2)
        self.assertIn("all", shadow["shadow_record"])


class SchedulerTests(unittest.TestCase):
    def test_5m_and_15m_sync_then_scan(self):
        from backend import scheduler
        t = datetime.strptime
        state = {"paused": False, "kite_connected": True, "instruments_fresh": True, "scans_done": {},
                 "spreads_v2": {"first": t("09:30", "%H:%M").time(), "last": t("14:45", "%H:%M").time(),
                                "need_5m": True}}
        now = datetime(2026, 12, 4, 10, 52)
        base = {"candles:NSE:10minute": datetime(2026, 12, 4, 10, 45), "candles:NSE:60minute": datetime(2026, 12, 4, 10, 15),
                "candles:NSE:day": datetime(2026, 12, 3, 15, 30), "candles:MCX:60minute": datetime(2026, 12, 4, 10, 0),
                "candles:MCX:day": datetime(2026, 12, 3, 23, 30), "candles:NSE:15minute": datetime(2026, 12, 4, 10, 45)}
        state["done"] = dict(base)
        jobs = scheduler.due_jobs(now, state)
        self.assertIn("candles:NSE:5minute", jobs)
        self.assertNotIn("scan:spreads_v2", jobs)
        state["done"]["candles:NSE:5minute"] = datetime(2026, 12, 4, 10, 50)
        self.assertIn("scan:spreads_v2", scheduler.due_jobs(now, state))
        state["scans_done"] = {"spreads_v2": datetime(2026, 12, 4, 10, 50)}
        self.assertNotIn("scan:spreads_v2", scheduler.due_jobs(now, state))


class BacktestTests(RetiredDec22On, IsolatedStateTestCase, unittest.TestCase):
    def test_runs_on_empty_history(self):
        empty = {"NIFTY": {"h1": [], "m15": [], "m5": [], "daily": []}}
        out = v2.backtest(date(2026, 1, 1), date(2026, 2, 1), data=empty)
        self.assertEqual([r["variant"] for r in out["variants"]], ["2h", "2h_daily", "v3"])
        self.assertEqual(out["variants"][0]["all"], {"trades": 0})
        self.assertIn("NIFTY: no 15m history", out["variants"][0]["skipped"])


def synthetic_history(n_days=60, seed=1):
    """Trending NIFTY 5-minute bars with swings; 15m / 1H / daily built from them."""
    import math
    import random
    from datetime import time as _t
    from tradingagents.utils.market_calendar import is_trading_day
    rnd = random.Random(seed)
    days, d = [], date(2026, 6, 1)
    while len(days) < n_days:
        if is_trading_day(d):
            days.append(d)
        d += timedelta(days=1)
    m5, px, i = [], 24000.0, 0
    for dy in days:
        t = datetime.combine(dy, _t(9, 15))
        while t < datetime.combine(dy, _t(15, 30)):
            i += 1
            o = px
            px += (2.0 + 25 * math.sin(i / 40)) * 0.3 + rnd.gauss(0, 6)
            m5.append({"ts": t.isoformat(timespec="seconds"), "open": o, "high": max(o, px) + 3,
                       "low": min(o, px) - 3, "close": px, "volume": 0})
            t += timedelta(minutes=5)

    def agg(rows, mins):
        out, key = [], None
        for b in rows:
            t = datetime.fromisoformat(b["ts"])
            m = t.hour * 60 + t.minute - 555
            k = (t.date(), m // mins)
            if k != key:
                st = datetime.combine(t.date(), _t(9, 15)) + timedelta(minutes=(m // mins) * mins)
                out.append({**b, "ts": st.isoformat(timespec="seconds")})
                key = k
            else:
                c = out[-1]
                c.update(high=max(c["high"], b["high"]), low=min(c["low"], b["low"]), close=b["close"])
        return out
    daily = []
    for dy in days:
        rows = [b for b in m5 if b["ts"][:10] == dy.isoformat()]
        daily.append({"ts": dy.isoformat() + "T00:00:00", "open": rows[0]["open"], "high": max(b["high"] for b in rows),
                      "low": min(b["low"] for b in rows), "close": rows[-1]["close"], "volume": 0})
    return days, {"h1": agg(m5, 60), "m15": agg(m5, 15), "m5": m5, "daily": daily}


def model_chain(close_by):
    import math

    def chain(sym, day, exp):
        s = close_by.get(day, 24000.0)
        t = max(1, (date.fromisoformat(exp) - date.fromisoformat(day)).days) / 365
        n = lambda x: 0.5 * (1 + math.erf(x / math.sqrt(2)))   # noqa: E731
        rows, base = [], round(s / 50) * 50
        for k in range(-30, 31):
            strike = base + 50 * k
            sig = 0.13 * math.sqrt(t)
            d1 = math.log(s / strike) / sig + sig / 2
            for typ in ("CE", "PE"):
                price = s * n(d1) - strike * n(d1 - sig) if typ == "CE" else strike * n(-d1 + sig) - s * n(-d1)
                delta = n(d1) if typ == "CE" else n(d1) - 1
                rows.append({"strike": float(strike), "opt_type": typ, "close": round(max(price, 0.05), 2), "settle": None,
                             "delta": delta, "oi": 1000, "iv": 0.13, "forward": s, "underlying": s, "lot_size": 65})
        return rows
    return chain


class SyntheticBacktestTests(IsolatedStateTestCase, unittest.TestCase):
    def test_both_variants_trade_on_synthetic_history(self):
        from backend.options import store
        days, hist = synthetic_history()
        close_by = {b["ts"][:10]: b["close"] for b in hist["daily"]}

        def expiries(sym, day):
            d0 = date.fromisoformat(day)
            return [(d0 + timedelta(days=k)).isoformat() for k in range(1, 30) if (d0 + timedelta(days=k)).weekday() == 1]
        with mock.patch.object(store, "expiries", expiries), mock.patch.object(store, "chain", model_chain(close_by)), \
                mock.patch.object(store, "vix_on", lambda d: 14.0), \
                mock.patch.object(spreads, "iv_percentile", lambda *a, **k: 50.0), \
                mock.patch.object(spreads, "_blocked", lambda *a: None):
            out = v2.backtest(days[0], days[-1], data={"NIFTY": hist}, symbols=["NIFTY"], split_date=days[30],
                              variants=["2h", "1h"])      # the 1h book is off live; still backtestable
        by = {r["variant"]: r for r in out["variants"]}
        self.assertGreater(by["2h"]["all"]["trades"], 0, by["2h"])
        self.assertGreater(by["1h"]["all"]["trades"], 0, by["1h"])
        for r in out["variants"]:
            for t in r["trades"]:
                self.assertTrue(2 <= t["dte"] <= 13, t)
                self.assertIn(t["exit_reason"], ("take_profit", "stop", "expiry_exit", "invalidated", "regime_flip", "gap_stop"))
            self.assertIn("train", r["by_period"])


if __name__ == "__main__":
    unittest.main()
