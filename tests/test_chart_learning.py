"""Chart learning: screenshot reads, snapping, features, the rule and the lookalike study (21 Dec 2026)."""
import json
import random
import unittest
from datetime import date, datetime, timedelta
from unittest import mock

from backend.chart_learning import bars as B, features as F, learn as L, marks as M, reader, store
from tests._support import IsolatedStateTestCase

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 64


def daily(n=400, seed=1, start=date(2024, 1, 1), price=100.0):
    rnd = random.Random(seed)
    out, d = [], start
    for _ in range(n):
        while d.weekday() >= 5:
            d += timedelta(days=1)
        o = price
        c = max(1.0, o * (1 + rnd.gauss(0.0005, 0.015)))
        out.append({"ts": d.isoformat() + "T00:00:00", "open": o, "high": max(o, c) * (1 + abs(rnd.gauss(0, 0.004))),
                    "low": min(o, c) * (1 - abs(rnd.gauss(0, 0.004))), "close": c, "volume": rnd.randint(1000, 3000)})
        price, d = c, d + timedelta(days=1)
    return out


def hourly(days=10, start=datetime(2026, 12, 1, 9, 15)):
    out, price = [], 100.0
    for k in range(days):
        day = start + timedelta(days=k)
        for h in range(6):
            ts = day + timedelta(hours=h)
            out.append({"ts": ts.isoformat(timespec="seconds"), "open": price, "high": price + 1, "low": price - 1,
                        "close": price + 0.5, "volume": 100})
            price += 0.5
    return out


class NormalizeTests(unittest.TestCase):
    def test_chart_names(self):
        self.assertEqual(B.normalize("GOLDM1!"), ("GOLDM", "mcx"))
        self.assertEqual(B.normalize("MCX:SILVERM26FEBFUT"), ("SILVERM", "mcx"))
        self.assertEqual(B.normalize("Natural Gas"), ("NATGASMINI", "mcx"))
        self.assertEqual(B.normalize("NSE:TITAN"), ("TITAN", "nse"))
        self.assertEqual(B.normalize("TITAN26DECFUT"), ("TITAN", "nse"))
        self.assertEqual(B.normalize("NIFTY 50"), ("NIFTY", "nse"))
        self.assertEqual(B.normalize("RELIANCE.NS"), ("RELIANCE", "nse"))
        self.assertEqual(B.normalize(""), (None, None))

    def test_study_market(self):
        self.assertEqual(B.study_market("mcx", "day"), "mcx")
        self.assertEqual(B.study_market("nse", "1h"), "nse_futures")
        self.assertEqual(B.study_market("nse", "day"), "cash")


class ReaderTests(unittest.TestCase):
    def test_parse_cleans_the_reply(self):
        text = 'Sure. {"symbol": "GOLDM1!", "timeframe": "60", "direction": "LONG", "entry_date": "2026-11-20",' \
               ' "entry_time": "9:15", "entry_price": "1,32,450", "stop_price": null, "confidence": 80, "notes": "arrow"}'
        out = reader.parse(text)
        self.assertEqual(out["timeframe"], "1h")
        self.assertEqual(out["direction"], "long")
        self.assertEqual(out["entry_time"], "09:15")
        self.assertEqual(out["entry_price"], 132450.0)
        self.assertIsNone(out["stop_price"])

    def test_no_json_is_an_error(self):
        with self.assertRaises(ValueError):
            reader.parse("I can't see a trade")


class SnapTests(unittest.TestCase):
    def test_time_and_price_pick_the_bar(self):
        bars = hourly()
        hit = B.snap(bars, "1h", "2026-12-02", "11:15", 104.6)
        self.assertTrue(hit["ok"])
        self.assertEqual(hit["bar_ts"], "2026-12-02T11:15:00")
        self.assertFalse(hit["flag"])

    def test_far_price_is_flagged_and_missing_day_fails(self):
        bars = hourly()
        self.assertTrue(B.snap(bars, "1h", "2026-12-02", "11:15", 200.0)["flag"])
        self.assertFalse(B.snap(bars, "1h", "2026-11-01", None, None)["ok"])

    def test_daily_bar_by_date(self):
        bars = daily(30)
        hit = B.snap(bars, "day", bars[10]["ts"][:10], None, None)
        self.assertEqual(hit["index"], 10)


class FeatureTests(unittest.TestCase):
    def test_no_look_ahead(self):
        bars = daily(200)
        full = F.at(F.compute(bars, None, None), 150, "long")
        cut = F.at(F.compute(bars[:151], None, None), 150, "long")
        self.assertEqual(full, cut)

    def test_short_mirrors_long(self):
        raw = F.compute(daily(200), None, None)
        lo, sh = F.at(raw, 150, "long"), F.at(raw, 150, "short")
        self.assertAlmostEqual(lo["ema20_dist"], -sh["ema20_dist"], places=3)
        self.assertAlmostEqual(lo["rsi"] + sh["rsi"], 100, places=3)
        self.assertIsNone(F.at(raw, 10, "long"))      # warm-up


class RuleTests(unittest.TestCase):
    def test_rule_narrows_to_the_marks(self):
        rnd = random.Random(3)
        base = [{k: rnd.uniform(-3, 3) for k in F.KEYS} for _ in range(20000)]
        marks = [{**{k: rnd.uniform(-3, 3) for k in F.KEYS}, "ema20_dist": rnd.uniform(0.1, 0.4),
                  "rsi": rnd.uniform(1.0, 1.5)} for _ in range(40)]
        out = L.learn_rule(marks, base, {"band_low": 0.05, "band_high": 0.95, "max_rules": 5,
                                         "min_mark_coverage": 0.6, "min_gain": 0.05, "max_keep_ratio": 0.5})
        keys = [r["key"] for r in out["rules"]]
        self.assertIn("ema20_dist", keys)
        self.assertIn("rsi", keys)
        self.assertEqual(len(keys), 2)                 # the random features are noise and stay out
        self.assertGreaterEqual(out["marks_covered_pct"], 75)
        self.assertLess(out["bars_passing_pct"], 5)


class SimulateTests(unittest.TestCase):
    def bars(self, path):
        return [{"ts": f"2026-01-{i + 1:02d}T00:00:00", "open": o, "high": h, "low": l, "close": c}
                for i, (o, h, l, c) in enumerate(path)]

    def test_stop_first_when_both_touch(self):
        b = self.bars([(100, 100, 100, 100), (100, 103, 98, 100)])
        out = L.simulate(b, 0, "long", 1.0, 2.0, 5)
        self.assertEqual((out["exit_reason"], out["r_gross"]), ("stop", -1.0))

    def test_outcomes(self):
        quiet = self.bars([(100, 100, 100, 100), (100, 100.5, 99.5, 100)])
        self.assertIsNone(L.simulate(quiet, 0, "long", 1.0, 2.0, 5))     # no hit and not enough bars yet
        b2 = self.bars([(100, 100, 100, 100), (100, 102.5, 99.5, 102)] + [(102, 102, 102, 102)] * 5)
        self.assertEqual(L.simulate(b2, 0, "long", 1.0, 2.0, 5)["exit_reason"], "target")
        b3 = self.bars([(100, 100, 100, 100), (98, 99, 97, 98)] + [(98, 98, 98, 98)] * 5)
        out = L.simulate(b3, 0, "long", 1.0, 2.0, 5)
        self.assertEqual((out["exit_reason"], out["r_gross"]), ("stop (gap)", -2.0))
        b4 = self.bars([(100, 100, 100, 100)] + [(100, 100.5, 99.5, 100.2)] * 6)
        self.assertEqual(L.simulate(b4, 0, "short", 1.0, 2.0, 5)["exit_reason"], "time")


class Base(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        store.ensure_tables()
        self.series = {"AAA": daily(500, 1), "BBB": daily(500, 2), "CCC": daily(500, 3)}
        p = mock.patch.object(B, "raw_series", side_effect=lambda s: ([], self.series.get(s, [])))
        p.start()
        self.addCleanup(p.stop)
        p2 = mock.patch("backend.system_state.is_paused", return_value=False)
        p2.start()
        self.addCleanup(p2.stop)


class MarkFlowTests(Base):
    def reply(self, data, mime):
        bar = self.series["AAA"][300]
        return json.dumps({"symbol": "NSE:AAA", "timeframe": "1D", "direction": "long", "entry_date": bar["ts"][:10],
                           "entry_price": round(bar["close"], 2), "stop_price": round(bar["close"] * 0.97, 2),
                           "confidence": 90}), "model-x"

    def test_upload_reads_snaps_and_needs_confirming(self):
        m = M.upload(PNG, "pullback", call=self.reply)
        self.assertEqual((m["symbol"], m["market"], m["timeframe"], m["status"]), ("AAA", "nse", "day", "needs_check"))
        self.assertEqual(m["bar_ts"], self.series["AAA"][300]["ts"])
        self.assertEqual(m["ai_read"]["confidence"], 90)
        m2 = M.edit(m["id"], {}, confirm=True)
        self.assertEqual(m2["status"], "confirmed")
        m3 = M.edit(m["id"], {"stop_price": 1.0})
        self.assertEqual(m3["status"], "needs_check")      # changed after confirming → check again

    def test_bad_image_daily_limit_and_unmatched_mark(self):
        with self.assertRaises(ValueError):
            M.upload(b"not an image", None, call=self.reply)
        with mock.patch.object(store, "reads_today", return_value=60):
            with self.assertRaises(M.ReadLimit):
                M.upload(PNG, None, call=self.reply)
        m = M.add_manual({"symbol": "AAA", "timeframe": "day", "direction": "long", "entry_date": "1999-01-01"})
        self.assertIsNone(m["bar_ts"])
        with self.assertRaises(ValueError):
            M.edit(m["id"], {}, confirm=True)

    def test_ai_failure_is_kept_as_an_error_mark(self):
        def boom(data, mime):
            raise TimeoutError
        m = M.upload(PNG, None, call=boom)
        self.assertEqual(m["status"], "error")
        self.assertTrue(store.delete_mark(m["id"]))

    def test_error_keeps_the_message_and_can_be_read_again(self):
        def bad(data, mime):
            raise RuntimeError("invalid x-api-key sk-ant-abcdefghijklmnop")
        m = M.upload(PNG, "dip", call=bad)
        self.assertEqual(m["status"], "error")
        self.assertIn("RuntimeError: invalid x-api-key", m["error"])
        self.assertNotIn("ijklmnop", m["error"])
        m2 = M.reread(m["id"], call=self.reply)
        self.assertEqual(m2["status"], "needs_check")
        self.assertIsNone(m2["error"])
        self.assertEqual(m2["symbol"], m["symbol"] or m2["symbol"])
        self.assertEqual(m2["tag"], "dip")
        self.assertIsInstance(m2["ai_read"], dict)
        self.assertTrue(store.delete_mark(m["id"]))


class StudyTests(Base):
    def test_study_finds_lookalikes_and_keeps_marks_out(self):
        raw = F.compute(self.series["AAA"], None, None)
        picks = [i for i in range(80, 480) if (f := F.at(raw, i, "long")) and f["range_pos"] > 0.9 and f["move_5"] > 1][:35]
        self.assertGreaterEqual(len(picks), 10)
        for i in picks:
            m = M.add_manual({"symbol": "AAA", "timeframe": "day", "direction": "long",
                              "entry_date": self.series["AAA"][i]["ts"][:10], "tag": "breakout"})
            M.edit(m["id"], {}, confirm=True)
        with mock.patch.object(L, "universe", return_value=["AAA", "BBB", "CCC"]):
            out = L.run_study({"direction": "long", "timeframe": "day", "market": "nse", "tag": "breakout"})
        self.assertEqual(out["marks_used"], len(picks))
        self.assertTrue(out["rule"]["rules"])
        self.assertGreater(out["lookalikes"]["all"]["n"], 0)
        aaa_marks = {("AAA", self.series["AAA"][i]["ts"]) for i in picks}
        self.assertFalse(aaa_marks & {(r["symbol"], r["bar_ts"]) for r in out["lookalikes"]["rows"]})
        self.assertEqual(out["your_marks"]["note"][:9], "hindsight")
        self.assertTrue(out["verdict"])
        self.assertEqual(out["outcome_model"]["cost_bps_per_side"], 12.0)

    def test_no_confirmed_marks(self):
        with self.assertRaises(ValueError):
            L.run_study({"direction": "short", "timeframe": "day", "market": "nse"})


class ApiTests(Base):
    def test_routes(self):
        from tests._support import csrf_headers, fresh_test_client, login
        with fresh_test_client() as client:
            login(client)
            h = csrf_headers(client)
            r = client.post("/api/chart-learning/marks", json={"symbol": "AAA", "timeframe": "day", "direction": "long",
                                                               "entry_date": self.series["AAA"][200]["ts"][:10]}, headers=h)
            self.assertEqual(r.status_code, 200, r.text)
            mid = r.json()["id"]
            r = client.put(f"/api/chart-learning/marks/{mid}", json={"confirm": True}, headers=h)
            self.assertEqual(r.json()["status"], "confirmed")
            s = client.get("/api/chart-learning/status").json()
            self.assertEqual(s["counts"]["confirmed"], 1)
            self.assertEqual(s["groups"][0]["confirmed"], 1)
            self.assertEqual(client.get(f"/api/chart-learning/marks/{mid}/image").status_code, 404)
            self.assertEqual(client.post("/api/chart-learning/marks/upload", content=b"x", headers=h).status_code, 400)
            r = client.post(f"/api/chart-learning/marks/upload?tag={'a' * 41}", content=PNG, headers=h)   # 31 Dec 2026
            self.assertEqual((r.status_code, r.json()["detail"]), (422, "Tag is too long (40 characters maximum)"))
            self.assertEqual(client.get("/api/chart-learning/status").json()["reads_today"], 0)
            self.assertEqual(client.delete(f"/api/chart-learning/marks/{mid}", headers=h).status_code, 200)


if __name__ == "__main__":
    unittest.main()


class WeeklyTests(Base):
    def test_reader_snap_and_market(self):
        self.assertEqual(reader.parse('{"timeframe": "1W", "direction": "long"}')["timeframe"], "week")
        self.assertEqual(reader.parse('{"timeframe": "weekly"}')["timeframe"], "week")
        self.assertEqual(B.study_market("nse", "week"), "cash")
        weeks = B.series("AAA", "week")
        self.assertTrue(all(datetime.fromisoformat(b["ts"]).weekday() == 0 for b in weeks["bars"]))
        self.assertTrue(all(b["ts"][8:10] == "01" for b in weeks["htf"]))
        wed = weeks["bars"][30]["ts"][:10]
        wed = (date.fromisoformat(wed) + timedelta(days=2)).isoformat()
        hit = B.snap(weeks["bars"], "week", wed, "10:00", None)
        self.assertEqual(hit["index"], 30)
        self.assertFalse(B.snap(weeks["bars"], "week", "2019-01-02", None, None)["ok"])

    def test_monthly_bars(self):
        rows = [{"ts": "2026-01-05T00:00:00", "open": 1, "high": 5, "low": 1, "close": 2, "volume": 10},
                {"ts": "2026-01-20T00:00:00", "open": 2, "high": 7, "low": 0.5, "close": 6, "volume": 5},
                {"ts": "2026-02-02T00:00:00", "open": 6, "high": 6, "low": 4, "close": 5, "volume": 1}]
        m = B.resample_monthly(rows)
        self.assertEqual([(b["ts"][:10], b["high"], b["low"], b["close"], b["volume"]) for b in m],
                         [("2026-01-01", 7, 0.5, 6, 15), ("2026-02-01", 6, 4, 5, 1)])

    def test_weekly_study(self):
        self.series = {k: daily(1500, s) for k, s in (("AAA", 1), ("BBB", 2), ("CCC", 3))}
        weeks = B.series("AAA", "week")["bars"]
        raw = F.compute(weeks, B.resample_monthly(self.series["AAA"]), None)
        picks = [i for i in range(70, len(weeks) - 15) if (f := F.at(raw, i, "long")) and f["range_pos"] > 0.85][:30]
        self.assertGreaterEqual(len(picks), 5)
        for i in picks:
            m = M.add_manual({"symbol": "AAA", "timeframe": "week", "direction": "long",
                              "entry_date": weeks[i]["ts"][:10]})
            M.edit(m["id"], {}, confirm=True)
        with mock.patch.object(L, "universe", return_value=["AAA", "BBB", "CCC"]):
            out = L.run_study({"direction": "long", "timeframe": "week", "market": "nse"})
        self.assertEqual(out["marks_used"], len(picks))
        self.assertEqual(out["outcome_model"]["hold_bars"], 12)
        self.assertEqual(out["params"]["study_market"], "cash")
