"""23 Dec 2026: a Kite session refused mid-day, and open 4H trades on stocks that left the liquid list."""

import unittest
from unittest import mock

from tests._support import IsolatedStateTestCase


class TokenException(Exception):
    pass


class FakeKite:
    error = None

    def __init__(self, api_key=None):
        self.hook = None

    def set_access_token(self, token):
        self.token = token

    def set_session_expiry_hook(self, method):
        self.hook = method

    def profile(self):
        if self.error:
            raise self.error
        return {"user_name": "x"}


class Base(IsolatedStateTestCase, unittest.TestCase):
    def setUp(self):
        super().setUp()
        from backend.db import ensure_db
        ensure_db()


class RefusedSessionTests(Base):
    def setUp(self):
        super().setUp()
        from backend.brokers import kite
        from backend.db import set_setting
        self.kite = kite
        set_setting(kite.KITE_API_KEY, "k")
        set_setting(kite.KITE_API_SECRET, "s")
        set_setting(kite.KITE_ACCESS_TOKEN, "old")
        set_setting(kite.KITE_ACCESS_TOKEN_DATE, kite._today())
        FakeKite.error = None
        p = mock.patch.object(kite, "_kite_connect_cls", return_value=FakeKite)
        p.start()
        self.addCleanup(p.stop)
        s = mock.patch("backend.journal.panel._send", return_value="sent")
        self.send = s.start()
        self.addCleanup(s.stop)

    def test_refused_twice_asks_for_a_login_and_tells_you_once(self):
        client = self.kite.get_authenticated_client()
        FakeKite.error = TokenException("Incorrect `api_key` or `access_token`.")
        client.hook()
        self.assertFalse(self.kite.get_kite_status()["connected_today"])
        self.assertTrue(self.kite.get_kite_status()["configured"])      # the key stays saved
        client.hook()
        self.assertEqual(self.send.call_count, 1)

    def test_other_errors_and_passing_faults_keep_the_session(self):
        client = self.kite.get_authenticated_client()
        for error in (None, ConnectionError("no network"), PermissionError("Insufficient permission")):
            FakeKite.error = error
            client.hook()
            self.assertTrue(self.kite.get_kite_status()["connected_today"])
        self.send.assert_not_called()

    def test_a_newer_login_is_kept(self):
        from backend.db import set_setting
        client = self.kite.get_authenticated_client()
        set_setting(self.kite.KITE_ACCESS_TOKEN, "new")
        FakeKite.error = TokenException("x")
        client.hook()
        self.assertTrue(self.kite.get_kite_status()["connected_today"])


class RefusedSyncTests(Base):
    def run_job(self, result):
        from datetime import datetime
        from backend import scheduler as m
        from backend.marketdata import jobs
        sched, now = m.MarketDataScheduler(), datetime(2026, 12, 23, 9, 10)
        quiet = {n: mock.patch.object(sched, n, return_value=[]) for n in
                 ("_research_postmortem", "_option_data", "_premium_recording", "_weekly_backup", "_autotune_shadow",
                  "_divergence", "_research", "_watchdog")}
        for x in quiet.values():
            x.start()
            self.addCleanup(x.stop)
        with mock.patch.object(sched, "_state", return_value={"paused": False, "kite_connected": True, "instruments_fresh": True}), \
                mock.patch.object(sched, "_postmortem_week", return_value=None), \
                mock.patch.object(m, "due_jobs", return_value=["candles:MCX:day"]), \
                mock.patch.object(jobs, "candle_sync", return_value=result):
            sched.tick(now)
        return sched.done

    def test_a_refused_sync_is_tried_again(self):
        self.assertNotIn("candles:MCX:day", self.run_job({"status": "error", "reason": "Kite session expired."}))

    def test_a_sync_with_one_failed_contract_is_done(self):
        self.assertIn("candles:MCX:day", self.run_job({"status": "error", "series_synced": 9, "errors": ["X: Error"]}))


if __name__ == "__main__":
    unittest.main()
