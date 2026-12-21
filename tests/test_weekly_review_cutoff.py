"""Weekly reviews: output limit, cut-off flag and the per-book exit rules (21 Dec 2026)."""
import json
import unittest
from types import SimpleNamespace
from unittest import mock

from backend.journal import postmortem as pm


def reply(text, reason):
    return SimpleNamespace(content=text, response_metadata={"stop_reason": reason})


class FakeClient:
    def __init__(self, replies, seen):
        self.replies, self.seen = replies, seen

    def __call__(self, provider, model, max_tokens=None, **kw):
        self.seen.append(max_tokens)
        llm = SimpleNamespace(invoke=lambda prompt: self.replies.pop(0))
        return SimpleNamespace(get_llm=lambda: llm)


class CutOffTests(unittest.TestCase):
    def call(self, replies):
        seen = []
        with mock.patch("backend.settings_manager.get_llm_config",
                        return_value={"llm_provider": "anthropic", "deep_think_llm": "m"}), \
             mock.patch("tradingagents.llm_clients.create_llm_client", FakeClient(replies, seen)):
            text, model = pm._default_llm_call("p")
        return text, seen

    def test_finished_reply_is_kept(self):
        text, seen = self.call([reply("done.", "end_turn")])
        self.assertEqual((text, seen), ("done.", [pm.REVIEW_MAX_TOKENS]))
        self.assertNotIn("cut_off", pm.review_result(text, "m"))

    def test_cut_off_reply_is_asked_again_with_twice_the_limit(self):
        text, seen = self.call([reply("half", "max_tokens"), reply("whole.", "end_turn")])
        self.assertEqual(text, "whole.")
        self.assertEqual(seen, [pm.REVIEW_MAX_TOKENS, pm.REVIEW_MAX_TOKENS * 2])

    def test_still_cut_off_is_flagged(self):
        text, _ = self.call([reply("half", "max_tokens"), reply("more", "length")])
        self.assertTrue(text.endswith(pm.CUT_OFF_NOTE))
        self.assertTrue(pm.review_result(text, "m")["cut_off"])

    def test_research_review_flags_it_too(self):
        from backend.research import postmortem as rpm
        summary = {"strategies": {"x": {"since_live_start": {"n": 3}}}}
        with mock.patch.object(rpm, "_prompt", return_value="p"), \
             mock.patch("backend.system_state.is_paused", return_value=False):
            out = rpm.ai_review(summary, lambda p: (f"text\n\n{pm.CUT_OFF_NOTE}", "m"))
        self.assertTrue(out["cut_off"])


class ExitByBookTests(unittest.TestCase):
    def test_books_carry_their_own_exit(self):
        books = pm.exit_by_book()
        self.assertEqual(books["mcx"]["exit"]["mode"], "breakeven_trail")
        self.assertEqual(books["stock_futures"]["exit"]["trail_atr"], 1.5)
        self.assertEqual(books["option_spreads"]["exit"]["mode"], "spread rules")
        self.assertIn("stop_multiple", books["option_spreads"]["exit"])

    def test_exit_rules_come_first_and_survive_the_size_cap(self):
        text = json.dumps(pm._config_excerpt(), default=str)[:8000]
        self.assertTrue(text.startswith('{"exit_by_book"'))
        self.assertIn('"mcx"', text)
        self.assertIn("exit_note", text)


if __name__ == "__main__":
    unittest.main()
