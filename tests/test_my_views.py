"""My view card: save, change, clear; the age follows the direction. No network."""

from __future__ import annotations

import unittest
from datetime import datetime

from tests._support import IsolatedStateTestCase, csrf_headers, fresh_test_client, login


class MyViewsTests(IsolatedStateTestCase, unittest.TestCase):
    def test_since_moves_only_when_the_direction_changes(self):
        from backend.my_views import list_views, save_view
        save_view(" nifty ", "up", "above 20 EMA", datetime(2026, 12, 14, 9))
        v = save_view("NIFTY", "up", "holding", datetime(2026, 12, 15, 9))
        self.assertEqual((v["since"], v["note"]), ("2026-12-14T09:00:00", "holding"))
        v = save_view("NIFTY", "down", "", datetime(2026, 12, 16, 9))
        self.assertEqual(v["since"], "2026-12-16T09:00:00")
        self.assertEqual(len(list_views()), 1)

    def test_api_round_trip_and_errors(self):
        with fresh_test_client() as client:
            login(client)
            h = csrf_headers(client)

            def put(**body):
                return client.put("/api/my-views", json=body, headers=h)
            self.assertEqual(client.get("/api/my-views").json(), [])
            self.assertEqual(put(symbol="m&m", direction="down", note="weak").status_code, 200)
            self.assertEqual(client.get("/api/my-views").json()[0]["symbol"], "M&M")
            self.assertEqual(put(symbol="", direction="up").status_code, 400)
            self.assertEqual(put(symbol="NIFTY", direction="moon").status_code, 400)
            self.assertEqual(put(symbol="NIFTY", direction="up", note="x" * 301).status_code, 400)
            self.assertEqual(client.delete("/api/my-views/M%26M", headers=h).status_code, 200)
            self.assertEqual(client.delete("/api/my-views/M%26M", headers=h).status_code, 404)


if __name__ == "__main__":
    unittest.main()
