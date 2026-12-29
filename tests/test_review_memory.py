"""Weekly AI reviews remember earlier weeks (asked 14 Dec 2026): earlier reviews' sections, backtests
run since, what is live / shadow / retired now, and the prompts ask for an "Earlier suggestions"
section first."""

import unittest
from datetime import date

from tests._support import IsolatedStateTestCase

EARLIER = """## What went right
Nothing much.

## What went wrong
ORB shorts lost again: 12 trades, -0.35R.

## Proposed experiments
1. Block ORB shorts in STRONG_UP (strategies.orb.blocked).

## Earlier suggestions
- old quote that must not be repeated
"""


class SectionTests(unittest.TestCase):
    def test_keeps_only_wanted_sections(self):
        from backend.review_memory import LIVE_SECTIONS, sections
        got = sections(EARLIER, LIVE_SECTIONS)
        self.assertEqual(set(got), {"What went wrong", "Proposed experiments"})
        self.assertIn("ORB shorts", got["What went wrong"])
        self.assertNotIn("old quote", got["Proposed experiments"])

    def test_empty_text(self):
        from backend.review_memory import sections
        self.assertEqual(sections(None, ("Patterns",)), {})


class MemoryTests(IsolatedStateTestCase, unittest.TestCase):
    def _store(self, table, week, text, status="ok"):
        from backend.db import get_db
        with get_db() as conn:
            conn.execute(f"INSERT INTO {table} (week_start, week_end, ai_status, ai_review) VALUES (?, ?, ?, ?)",
                         (week, week, status, text))

    def test_live_memory_has_earlier_reviews_oldest_first_and_books(self):
        from backend.journal.postmortem import ensure_table
        from backend.review_memory import memory
        ensure_table()
        self._store("weekly_postmortems", "2026-11-23", EARLIER)
        self._store("weekly_postmortems", "2026-11-30", EARLIER)
        self._store("weekly_postmortems", "2026-12-07", EARLIER, status="error: Timeout")   # no AI text: skipped
        self._store("weekly_postmortems", "2026-12-14", EARLIER)                            # this week: not earlier
        mem = memory("live", date(2026, 12, 14))
        self.assertEqual([r["week_start"] for r in mem["earlier_reviews"]], ["2026-11-23", "2026-11-30"])
        self.assertEqual(mem["backtests_since"], "2026-11-23")
        books = mem["books_now"]
        self.assertIn("vcp", books["retired_books"])
        self.assertIn("experiments_being_tested", books)

    def test_no_earlier_reviews(self):
        from backend.review_memory import memory
        mem = memory("live", date(2026, 12, 14))
        self.assertEqual(mem["earlier_reviews"], [])
        self.assertEqual(mem["backtests_since"], "2026-12-14")

    def test_research_memory_lists_retired_strategies(self):
        from backend.research.postmortem import ensure_table
        from backend.review_memory import memory
        ensure_table()
        self._store("research_postmortems", "2026-12-07", "## What to watch\nPairs metals drawdown.\n")
        mem = memory("research", date(2026, 12, 14))
        self.assertEqual(len(mem["earlier_reviews"]), 1)
        self.assertIn("pairs_metals", mem["books_now"]["retired"])
        self.assertNotIn("pairs_metals", mem["books_now"]["settings"])


class PromptTests(IsolatedStateTestCase, unittest.TestCase):
    def test_live_prompt_asks_for_earlier_suggestions_and_carries_memory(self):
        from backend.journal.postmortem import _prompt, ensure_table
        ensure_table()
        from backend.db import get_db
        with get_db() as conn:
            conn.execute("INSERT INTO weekly_postmortems (week_start, week_end, ai_status, ai_review) "
                         "VALUES ('2026-12-07', '2026-12-13', 'ok', ?)", (EARLIER,))
        text = _prompt({"week_start": "2026-12-14"}, [])
        self.assertIn("## Earlier suggestions\n## The week in numbers", text)
        self.assertIn("MEMORY (JSON)", text)
        self.assertIn("ORB shorts lost again", text)
        self.assertIn("(recurring since", text)

    def test_research_prompt_has_memory(self):
        from backend.research.postmortem import _prompt
        text = _prompt({"week": ["2026-12-14", "2026-12-20"], "strategies": {}})
        self.assertIn("## Earlier suggestions\n## This week", text)
        self.assertIn("books_now", text)
        self.assertIn("retired", text)


if __name__ == "__main__":
    unittest.main()
