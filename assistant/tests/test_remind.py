"""Run: python3 -m unittest discover tests"""
import datetime as dt
import importlib.machinery
import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin" / "remind"


def load(memory):
    os.environ["AI_MEMORY"] = str(memory)
    loader = importlib.machinery.SourceFileLoader("remind", str(BIN))
    spec = importlib.util.spec_from_loader("remind", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class RemindTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.r = load(self.dir)
        self.sent = []
        self.to_app = []
        self.r.to_app = lambda when, text: self.to_app.append((when, text))

    def add(self, when, text, repeat=None):
        argv = ["add", when.strftime(self.r.FMT), text] + (["--repeat", repeat] if repeat else [])
        self.r.main(argv)

    def send_due(self):
        self.r.cmd_send_due(None, send=self.sent.append)

    def stored(self):
        return json.loads((self.dir / "reminders.json").read_text())["reminders"]

    def put(self, when, text):
        """A one-off already in reminders.json, from before they moved to the app."""
        (self.dir / "reminders.json").write_text(json.dumps({"next_id": 2, "reminders": [
            {"id": 1, "when": when, "text": text, "repeat": None, "created": when}]}))

    def test_one_off_goes_to_the_app_not_here(self):
        when = dt.datetime.now() + dt.timedelta(hours=1)
        self.add(when, "wet wipes")
        self.assertEqual(self.to_app, [(when.strftime(self.r.FMT), "wet wipes")])
        self.assertFalse((self.dir / "reminders.json").exists())

    def test_future_reminder_waits(self):
        self.add(dt.datetime.now() + dt.timedelta(hours=1), "later", repeat="daily")
        self.send_due()
        self.assertEqual(self.sent, [])
        self.assertEqual(len(self.stored()), 1)

    def test_due_reminder_sends_once_and_is_journaled(self):
        self.put((dt.datetime.now() - dt.timedelta(minutes=1)).strftime(self.r.FMT), "venmo")
        self.send_due()
        self.send_due()
        self.assertEqual(self.sent, ["⏰ Reminder: venmo"])
        self.assertEqual(self.stored(), [])
        journal = (self.dir / "journal" / f"{dt.date.today()}.md").read_text()
        self.assertIn("Reminder sent to Alex: venmo", journal)

    def test_repeat_rolls_forward(self):
        past = dt.datetime.now().replace(second=0, microsecond=0) - dt.timedelta(days=3, minutes=5)
        self.add(past, "vitamins", repeat="daily")
        self.send_due()
        self.assertEqual(len(self.sent), 1)
        nxt = dt.datetime.strptime(self.stored()[0]["when"], self.r.FMT)
        self.assertTrue(dt.datetime.now() < nxt <= dt.datetime.now() + dt.timedelta(days=1))

    def test_failed_send_is_retried(self):
        self.put("2000-01-01 00:00", "x")

        def boom(_):
            raise OSError("offline")
        self.r.cmd_send_due(None, send=boom)
        self.assertEqual(len(self.stored()), 1)

    def test_past_one_off_rejected(self):
        with self.assertRaises(SystemExit):
            self.add(dt.datetime.now() - dt.timedelta(hours=1), "too late")

    def test_to_bot_is_kept_here_and_types_into_the_bot(self):
        when = dt.datetime.now() + dt.timedelta(minutes=5)
        self.r.main(["add", when.strftime(self.r.FMT), "book the campsite", "--to-bot"])
        self.assertEqual(self.to_app, [])
        self.assertTrue(self.stored()[0]["to_bot"])
        typed = []
        data = json.loads((self.dir / "reminders.json").read_text())
        for r in data["reminders"]:
            r["when"] = "2000-01-01 00:00"
        (self.dir / "reminders.json").write_text(json.dumps(data))
        self.r.cmd_send_due(None, send=self.sent.append, to_bot=typed.append)
        self.assertEqual(typed, ["book the campsite"])
        self.assertEqual(self.sent, [])
        self.assertEqual(self.stored(), [])

    def test_to_bot_failure_is_retried(self):
        self.r.main(["add", (dt.datetime.now() + dt.timedelta(minutes=5)).strftime(self.r.FMT),
                     "book", "--to-bot"])
        data = json.loads((self.dir / "reminders.json").read_text())
        data["reminders"][0]["when"] = "2000-01-01 00:00"
        (self.dir / "reminders.json").write_text(json.dumps(data))

        def busy(_):
            raise RuntimeError("dialog up")
        self.r.cmd_send_due(None, send=self.sent.append, to_bot=busy)
        self.assertEqual(len(self.stored()), 1)

    def test_cancel(self):
        self.add(dt.datetime.now() + dt.timedelta(hours=1), "a", repeat="weekly")
        self.r.main(["cancel", "1"])
        self.assertEqual(self.stored(), [])


if __name__ == "__main__":
    unittest.main()


class RepeatingBotJobsMoved(unittest.TestCase):
    def test_repeat_to_bot_points_to_chief_of_staff(self):
        import importlib.machinery, importlib.util, os
        path = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin", "remind")
        loader = importlib.machinery.SourceFileLoader("remind_mod", path)
        mod = importlib.util.module_from_spec(importlib.util.spec_from_loader("remind_mod", loader))
        loader.exec_module(mod)
        with self.assertRaises(SystemExit) as e:
            mod.main(["add", "2030-01-01 10:00", "check x", "--repeat", "weekly", "--to-bot"])
        self.assertIn("cos job-add", str(e.exception))
