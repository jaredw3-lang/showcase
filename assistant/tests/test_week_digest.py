"""Run: python3 -m unittest discover tests"""
import importlib.machinery
import importlib.util
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin" / "week-digest"


def load():
    loader = importlib.machinery.SourceFileLoader("week_digest", str(BIN))
    spec = importlib.util.spec_from_loader("week_digest", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class WeekDigestTest(unittest.TestCase):
    def setUp(self):
        self.w = load()

    def test_keeps_his_typed_words(self):
        self.assertEqual(self.w.his_words("  ok give the bot browser tools "), "ok give the bot browser tools")

    def test_unwraps_telegram(self):
        msg = '<channel source="telegram" chat_id="1" user="alex">book a tee time sat</channel>'
        self.assertEqual(self.w.his_words(msg), "book a tee time sat")

    def test_marks_voice(self):
        msg = "[Voice message from Alex via his iPhone Action Button. Reply on Telegram.] add milk"
        self.assertEqual(self.w.his_words(msg), "🎤 add milk")

    def test_drops_machine_prompts(self):
        for msg in ("You're working on Alex's project “Budget”, started from ...",
                    "You are the nightly librarian for ~/ai-memory",
                    "You're Alex's to-do agent. This item is on his list",
                    "Triage: You decide whether an AI agent should try to work on one item from",
                    "<system-reminder>x</system-reminder>", "", "<command-name>/clear</command-name>"):
            self.assertIsNone(self.w.his_words(msg), msg)


if __name__ == "__main__":
    unittest.main()
