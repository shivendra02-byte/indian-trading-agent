"""The momentum book closes a position on the last session before its future expires (17 Dec 2026)."""

import json
import unittest
from datetime import datetime
from unittest import mock

from tests._support import IsolatedStateTestCase

# NSE December 2026 contracts expire Tuesday 29 Dec; the last session before is Monday 28 Dec.
EXPIRY, TOKEN = "2026-12-29", 77
TIMES = ("09:15", "10:15", "11:15", "12:15", "13:15", "14:15", "15:15")


def bars(days, close=105.0, until=None):
    out = [{"ts": f"{d}T{t}:00", "open": close, "high": close + 1, "low": close - 1, "close": close, "volume": 1}
           for d in days for t in TIMES]
    return [b for b in out if until is None or b["ts"] <= until]


class ExpiryExitTests(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.marketdata.store import ensure_marketdata_tables
        from backend.momentum import book
        ensure_marketdata_tables()
        book.ensure_tables()
        self.book = book

    def position(self, expiry=EXPIRY, last_ts="2026-12-24T15:15:00"):
        from backend.db import get_db
        with get_db() as conn:
            conn.execute(
                "INSERT INTO momentum_positions (symbol, side, tradingsymbol, token, lot_size, lots, entry_ts, entry, "
                "stop, initial_stop, atr, best, last_ts, extra) VALUES ('TCS','long','TCS26DECFUT',?,100,1,"
                "'2026-12-14T10:15:00',100,95,95,5,105,?,?)",
                (TOKEN, last_ts, json.dumps({"expiry": expiry} if expiry else {})))

    def master(self, token=TOKEN, expiry=EXPIRY):
        from backend.db import get_db
        with get_db() as conn:
            cols = {r["name"]: r for r in conn.execute("PRAGMA table_info(instruments)")}
            row = {"instrument_token": token, "segment": "NFO-FUT", "expiry": expiry}
            for name, c in cols.items():
                if c["notnull"] and c["dflt_value"] is None and name not in row:
                    row[name] = "x"
            conn.execute(f"INSERT INTO instruments ({','.join(row)}) VALUES ({','.join('?' * len(row))})",
                         tuple(row.values()))

    def run_at(self, now, rows):
        from backend.marketdata.candles import save_candles
        save_candles(TOKEN, "60minute", [{**b, "date": datetime.fromisoformat(b["ts"])} for b in rows])
        with mock.patch("backend.system_state.is_paused", return_value=False), \
                mock.patch.object(self.book, "_alert", return_value="sent") as alert:
            self.book.hourly_run(now)
        return self.book.positions()[0], [c[0][0] for c in alert.call_args_list]

    def test_closes_at_1515_the_day_before_expiry_not_earlier(self):
        self.position()
        pos, sent = self.run_at(datetime(2026, 12, 28, 14, 17), bars(["2026-12-28"], until="2026-12-28T13:15:00"))
        self.assertEqual((pos["status"], sent), ("open", []))
        pos, sent = self.run_at(datetime(2026, 12, 28, 15, 17), bars(["2026-12-28"], until="2026-12-28T14:15:00"))
        self.assertEqual((pos["status"], pos["exit_reason"], pos["exit_ts"]),
                         ("closed", "contract_expiry", "2026-12-28T14:15:00"))
        self.assertEqual((pos["exit_price"], pos["pnl_r"], pos["pnl_inr"]), (105, 1.0, 500))
        self.assertIn("contract expiry", sent[0])

    def test_an_earlier_stop_wins(self):
        self.position()
        rows = bars(["2026-12-28"])
        rows[1]["low"] = 90
        pos, _ = self.run_at(datetime(2026, 12, 28, 15, 33), rows)
        self.assertEqual((pos["exit_reason"], pos["exit_ts"]), ("stop", "2026-12-28T10:15:00"))

    def test_a_late_run_still_uses_the_1515_price(self):
        self.position()
        rows = bars(["2026-12-28"]) + bars(["2026-12-29"], close=60)
        pos, _ = self.run_at(datetime(2026, 12, 30, 10, 17), rows)
        self.assertEqual((pos["exit_reason"], pos["exit_price"]), ("contract_expiry", 105))

    def test_missing_bar_waits_until_expired_then_uses_the_last_price(self):
        self.position()
        rows = bars(["2026-12-24"])
        pos, _ = self.run_at(datetime(2026, 12, 29, 10, 17), rows)
        self.assertEqual(pos["status"], "open")
        pos, _ = self.run_at(datetime(2026, 12, 30, 10, 17), rows)
        self.assertEqual((pos["exit_reason"], pos["exit_ts"]), ("contract_expiry", "2026-12-24T15:15:00"))

    def test_position_from_before_the_change_reads_the_master(self):
        self.position(expiry=None)
        self.master()
        pos, _ = self.run_at(datetime(2026, 12, 28, 15, 17), bars(["2026-12-28"], until="2026-12-28T14:15:00"))
        self.assertEqual(pos["exit_reason"], "contract_expiry")

    def test_unknown_expiry_never_closes_and_a_gone_contract_does(self):
        self.position(expiry=None)
        rows = bars(["2026-12-24"])
        pos, _ = self.run_at(datetime(2026, 12, 30, 10, 17), rows)      # master empty: nothing is known
        self.assertEqual(pos["status"], "open")
        self.master(token=1, expiry="2027-01-26")
        pos, _ = self.run_at(datetime(2026, 12, 30, 10, 17), rows)
        self.assertEqual(pos["exit_reason"], "contract_expiry")

    def test_holiday_before_expiry_is_skipped(self):
        # 25 Dec 2026 (Friday) is a holiday, so a Saturday-26 expiry date would mean Thursday 24 Dec
        self.assertEqual(self.book.expiry_exit_day("2026-12-26", "2026-12-14T10:15:00"), "2026-12-24")
        self.assertEqual(self.book.expiry_exit_day(EXPIRY, "2026-12-14T10:15:00"), "2026-12-28")

    def test_entry_alert_names_the_day(self):
        text = self.book.entry_alert({"side": "long", "tradingsymbol": "TCS26DECFUT", "entry": 100, "stop": 95,
                                      "lots": 1, "lot_size": 100, "entry_ts": "2026-12-14T10:15:00",
                                      "extra": {"rank": 1, "score": 0.1, "expiry": EXPIRY}})
        self.assertIn("Out by 28 Dec", text)

    def test_same_key_in_every_rule_set(self):
        import glob
        import yaml
        for path in ["config/decision_engine.yaml", *glob.glob("config/experiments/*.yaml")]:
            with open(path) as f:
                block = yaml.safe_load(f)["instruments"].get("momentum")
            if block:
                self.assertEqual(block["expiry_exit_bar"], "14:15", path)


if __name__ == "__main__":
    unittest.main()
