"""Facts before a sweep's entry, and the stop / target order inside one hour (31 Dec 2026, backtest only)."""

import unittest
from datetime import datetime, timedelta

from backend.backtest import sweep_entry_facts as ef
from tests.test_sweep_momentum import flip, trade as base_trade

NONE = {"level": False, "reaction": False, "break": False, "nifty": False}


def days(closes, wick=0.5):
    t0 = datetime(2026, 1, 1)
    return [{"ts": (t0 + timedelta(days=i)).isoformat(), "open": c, "high": c + wick, "low": c - wick, "close": c,
             "volume": 1000} for i, c in enumerate(closes)]


def quiet(n=80):
    return days([100 + 0.3 * (i % 2) for i in range(n)])


def read(daily, extreme, direction="long", nifty=None, n=None):
    f = ef.Facts(daily, {"2026-06-01T12:15": nifty} if nifty is not None else {})
    return f.tags(n or len(daily), {"extreme": extreme}, direction, "2026-06-01T12:15:00")["entry_facts"]


class FactTests(unittest.TestCase):
    def both(self, daily, extreme, key, want):
        self.assertIs(read(daily, extreme)[key], want)
        self.assertIs(read(flip(daily), 200 - extreme, "short")[key], want)

    def test_old_daily_level(self):
        d = quiet()
        d[40] = {**d[40], "low": 95.0}
        self.both(d, 95.4, "level", True)
        self.both(d, 98.5, "level", False)                             # too far
        d[60] = {**d[60], "close": 94.0, "low": 93.9}
        self.both(d, 95.4, "level", False)                             # closed beyond it since
        young = quiet()
        young[75] = {**young[75], "low": 95.0}
        self.both(young, 95.4, "level", False)

    def test_heavy_volume_bounce_that_still_holds(self):
        d = quiet()
        d[74] = {**d[74], "close": 97.0, "low": 96.5}
        d[75] = {**d[75], "close": 101.0, "low": 96.8, "volume": 2000}
        self.both(d, 97.0, "reaction", True)
        self.both(d, 96.0, "reaction", False)                          # went back beyond where it began
        d[75]["volume"] = 1200
        self.both(d, 97.0, "reaction", False)

    def test_fresh_range_break_either_way(self):
        d = quiet()
        self.both(d, 99.0, "break", False)
        d[77] = {**d[77], "close": 97.0, "low": 96.5}
        self.assertTrue(read(d, 99.0)["break"])
        self.assertTrue(read(d, 99.0, "short")["break"])
        self.assertFalse(read(d + quiet(10), 99.0)["break"])           # no longer fresh

    def test_nifty_stretch_and_missing_history(self):
        d = quiet()
        self.assertIs(read(d, 99.0, nifty=-1.6)["nifty"], True)
        self.assertIs(read(d, 99.0, "short", nifty=-1.6)["nifty"], False)
        self.assertIsNone(read(d, 99.0)["nifty"])
        self.assertIsNone(read(d, 99.0, n=20)["level"])

    def test_only_completed_days_are_read(self):
        d = quiet(90)
        later = d[:80] + [{**b, "close": 50.0, "low": 49.0, "high": 150.0, "volume": 9e6} for b in d[80:]]
        self.assertEqual(read(d, 99.0, n=80), read(later, 99.0, n=80))

    def test_nifty_stretch_uses_bars_up_to_each_one(self):
        bars = days([100 + (i % 5) for i in range(60)])
        full, part = ef.nifty_stretch(bars), ef.nifty_stretch(bars[:45])
        self.assertTrue(part)
        self.assertEqual(part, {k: full[k] for k in part})


def fine(*bars, start="2026-12-30T09:15:00", step=10):
    t0 = datetime.fromisoformat(start)
    rows = [{"ts": (t0 + timedelta(minutes=step * i)).isoformat(), "low": lo, "high": hi} for i, (lo, hi) in enumerate(bars)]
    return ef.FineBars(lambda interval: rows if interval == f"{step}minute" else [])


class OrderTests(unittest.TestCase):
    C = {"direction": "long", "entry": 180.06, "stop": 178.85, "target": 182.48}
    HOUR = {"ts": "2026-12-30T09:15:00", "high": 183.95, "low": 178.5}
    OUT = {"status": "closed", "exit_reason": "stop", "exit_ts": "2026-12-30T09:15:00", "exit_price": 178.85,
           "fill_ts": "2026-12-29T14:15:00", "fill_price": 180.06, "risk_per_unit": 1.21}

    def order(self, bars, step=10, **out):
        return ef.order(self.C, {**self.OUT, **out}, [self.HOUR], fine(*bars, step=step))

    def test_target_before_the_stop(self):               # RVNL, 30 Dec 2026
        want = {"hour_order": "target_first", "pnl_r_ordered": 2.0}
        self.assertEqual(self.order([(180.5, 183.95), (179.8, 181.0), (178.5, 180.0)]), want)
        self.assertEqual(self.order([(180.5, 183.95), (178.5, 180.0)], step=15), want)

    def test_mirror_for_sells(self):
        c = {"direction": "short", "entry": 100.0, "stop": 101.0, "target": 98.0}
        out = {**self.OUT, "exit_price": 101.0, "fill_price": 100.0, "risk_per_unit": 1.0}
        got = ef.order(c, out, [{**self.HOUR, "high": 101.5, "low": 97.5}], fine((97.5, 100.2), (99.0, 101.5)))
        self.assertEqual(got, {"hour_order": "target_first", "pnl_r_ordered": 2.0})

    def test_stop_first_or_unclear_stays_a_loss(self):
        self.assertEqual(self.order([(178.5, 180.0), (180.0, 183.95)]), {"hour_order": "stop_first"})
        for bars in ([(178.5, 183.95)], [], [(180.5, 183.0), (178.5, 180.0)]):      # one bar, no bars, another range
            self.assertEqual(self.order(bars), {"hour_order": "unclear"})

    def test_a_target_from_before_the_fill_does_not_count(self):
        same = {"fill_ts": "2026-12-30T09:15:00"}
        self.assertEqual(self.order([(181.0, 183.95), (178.5, 181.0)], **same), {"hour_order": "stop_first"})
        self.assertEqual(self.order([(180.0, 183.95), (178.5, 181.0)], **same), {"hour_order": "unclear"})

    def test_other_exits_are_left_alone(self):
        self.assertEqual(self.order([(180.5, 183.95), (178.5, 180.0)], exit_reason="gap_stop"), {})
        self.assertEqual(ef.order({**self.C, "target": 190.0}, self.OUT, [self.HOUR], fine()), {})

    def test_the_hour_starts_at_quarter_past(self):
        f = fine((1, 2), (1, 2), (1, 2), (1, 2), (1, 2), (1, 2), (5, 6))
        self.assertEqual(len(f.hour({"ts": "2026-12-30T09:15:00", "high": 2, "low": 1})), 6)


def trade(day, r, symbol="A", **kw):
    facts = {**NONE, **kw.pop("facts", {})}
    return {**base_trade(day, r, symbol=symbol), "entry_facts": facts, **kw}


class SummaryTests(unittest.TestCase):
    SPLIT = "2026-04-20"

    def test_a_fact_that_separates_passes_and_the_others_do_not(self):
        rows = [trade(2 * i, 1.0 if i % 3 else -0.5, facts={"level": True}) for i in range(110)]
        rows += [trade(2 * i, -0.6 if i % 3 else 0.5, symbol="B") for i in range(110)]
        got = ef.summary(rows, self.SPLIT)
        self.assertEqual(got["verdicts"], {n: k == "level" for k, n in ef.FACTS.items()})
        turned = [{**t, "entry_facts": {**NONE, "level": not t["entry_facts"]["level"]}} for t in rows]
        self.assertTrue(ef.summary(turned, self.SPLIT)["verdicts"][ef.FACTS["level"]])      # either side can be better

    def test_a_fact_that_worked_in_one_period_only_fails(self):
        rows = [trade(2 * i, 1.0 if i < 55 else -0.5, facts={"level": True}) for i in range(110)]
        rows += [trade(2 * i, 0.1, symbol="B") for i in range(110)]
        self.assertFalse(ef.summary(rows, self.SPLIT)["verdicts"][ef.FACTS["level"]])

    def test_corrected_order_is_used_here_only(self):
        rows = [trade(0, -1.0, hour_order="target_first", pnl_r_ordered=2.0), trade(4, -1.0, hour_order="unclear"),
                trade(8, -1.0, symbol="C", decision="soft_rejected", reject_reason="stop only 0.67% away (minimum 1%)",
                      hour_order="target_first", pnl_r_ordered=2.0),
                trade(8, -1.0, symbol="D", decision="soft_rejected", reject_reason="stop only 0.6% away (minimum 1%); x")]
        got = ef.summary(rows)
        cost = got["groups"][ef.BASE]["avg_cost_r"]
        self.assertAlmostEqual(got["groups"][ef.BASE]["avg_r"], -1 - cost, places=3)
        self.assertAlmostEqual(got["groups"][ef.FIXED]["avg_r"], 0.5 - cost, places=3)
        self.assertEqual(got["groups"][ef.CLOSE_FIXED]["trades"], 1)
        self.assertAlmostEqual(got["groups"][ef.CLOSE_FIXED]["avg_r"], 2 - cost, places=3)
        self.assertIn("3 trades", got["notes"][1])
        self.assertEqual(got["checks"], [])
        self.assertEqual(rows[0]["pnl_r"], -1.0)

    def test_older_runs_and_the_live_rule(self):
        from backend.backtest import engine
        from backend.signals import liquidity_sweep
        self.assertIsNone(ef.summary([base_trade(0, 1.0)]))
        s = engine.summarize([{**trade(0, 1.0), "regime": "SIDEWAYS", "decision": "passed", "shortlisted": True,
                               "exit_reason": "target"}], "sweep_proxy", "2026-06-01")
        self.assertEqual(set(s["sweep_entry_facts"]["verdicts"]), set(ef.FACTS.values()))
        self.assertFalse(set(ef.settings()) & set(liquidity_sweep.DEFAULTS))


if __name__ == "__main__":
    unittest.main()
