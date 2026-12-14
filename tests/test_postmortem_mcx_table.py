"""Weekly review: MCX results by commodity × setup (asked 14 Dec 2026)."""

import unittest

from tests.test_postmortem_evidence import _row


class McxTableTests(unittest.TestCase):
    def test_groups_by_commodity_setup_and_book(self):
        from backend.journal.postmortem import mcx_by_commodity_setup
        rows = [
            _row(-1.0, "2026-12-01", segment="mcx", symbol="SILVERM", setup="breakout", direction="short",
                 decision="approved"),
            _row(2.0, "2026-12-02", segment="mcx", symbol="SILVERM26FEBFUT", setup="breakout", direction="short",
                 decision="approved"),
            _row(-0.5, "2026-12-02", segment="mcx", symbol="GOLDM", setup="mcx_trend", direction="long",
                 decision="soft_rejected"),
            _row(1.0, "2026-12-03", segment="stock_futures", symbol="INFY"),   # not MCX
        ]
        got = mcx_by_commodity_setup(rows)
        self.assertEqual(set(got["paper"]), {"SILVERM · breakout short"})
        self.assertEqual(got["paper"]["SILVERM · breakout short"]["n"], 2)
        self.assertEqual(set(got["all"]), {"SILVERM · breakout short", "GOLDM · mcx_trend long"})

    def test_prompt_mentions_the_table(self):
        from backend.journal import postmortem
        self.assertIn("mcx_by_commodity_setup", postmortem._prompt({"week_start": "2026-12-07"}, []))

    def test_excel_has_the_sheet(self):
        from backend.journal.postmortem_file import postmortem_sheets
        rolling = {"mcx_by_commodity_setup": {"paper": {}, "all": {"GOLDM · breakout long": {"n": 3}}}}
        names = [n for n, _ in postmortem_sheets({"summary": {"rolling": rolling}, "trades": []})]
        self.assertIn("MCX by commodity", names)


if __name__ == "__main__":
    unittest.main()
