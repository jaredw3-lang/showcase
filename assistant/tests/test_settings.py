import json
import os
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


class SettingsTest(unittest.TestCase):
    def test_photo_inbox_readable_without_prompt(self):
        # Telegram photos land here; if it's not allowed, the bot freezes on a
        # "Read outside the working directories" prompt nobody can answer.
        with open(os.path.join(REPO, "telegram-settings.json")) as f:
            settings = json.load(f)
        dirs = settings["permissions"]["additionalDirectories"]
        self.assertIn("/Users/YOU/.claude/channels/telegram/inbox", dirs)   # run.sh fills in $HOME


if __name__ == "__main__":
    unittest.main()
