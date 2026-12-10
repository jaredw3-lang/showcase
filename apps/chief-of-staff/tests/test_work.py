"""The "Work on this" button: python3 -m pytest tests/test_work.py

tmux and Telegram are faked: a test must never open a real Claude session or
message Alex."""
import datetime
import os
import tempfile
import time
import unittest
from types import SimpleNamespace

import cos
import db
import work


def project(**kw):
    base = dict(id=3, name="Budget", folder=tempfile.mkdtemp(), about="spending",
                next_step="pull Monarch", waiting_on=None, status="active")
    base.update(kw)
    return base


class FakeTmux:
    def __init__(self, running=False, screen="", created=None):
        self.calls, self.running, self.screen = [], running, screen
        self.created = created if created is not None else time.time() - 60

    def __call__(self, *args):
        self.calls.append(args)
        if args[0] == "has-session":
            return SimpleNamespace(returncode=0 if self.running else 1, stdout="", stderr="")
        if args[0] == "capture-pane":
            return SimpleNamespace(returncode=0, stdout=self.screen, stderr="")
        if args[0] == "display-message":
            return SimpleNamespace(returncode=0, stdout=f"{int(self.created)}\n", stderr="")
        if args[0] == "kill-session":
            self.running = False
        if args[0] == "new-session":
            self.running = True
        return SimpleNamespace(returncode=0, stdout="", stderr="")


class WorkTest(unittest.TestCase):
    def setUp(self):
        self.real_tmux = work._tmux
        self.real_dir = work.WORK_DIR
        work.WORK_DIR = tempfile.mkdtemp()

    def tearDown(self):
        work._tmux = self.real_tmux
        work.WORK_DIR = self.real_dir

    def test_prompt_carries_the_card_and_the_report_back(self):
        text = work.build_prompt(project(), note="fix login first")
        self.assertIn("pull Monarch", text)
        self.assertIn("fix login first", text)
        self.assertIn("project-set p3", text)
        self.assertIn("cos tell", text)

    def test_an_idea_is_told_to_build_it_and_record_the_folder(self):
        text = work.build_prompt(project(status="idea", folder=None, next_step=None))
        self.assertIn("nothing has been built yet", text)
        self.assertIn("project-set p3 --folder", text)
        self.assertNotIn("nothing has been built yet", work.build_prompt(project()))

    def test_start_opens_a_named_session_in_the_trusted_folder(self):
        fake = work._tmux = FakeTmux()
        p = project()
        self.assertIsNone(work.start(p))
        new = [c for c in fake.calls if c[0] == "new-session"][0]
        self.assertIn("work-p3", new)
        self.assertEqual(new[new.index("-c") + 1], work.START_FOLDER)
        prompt = open(os.path.join(work.WORK_DIR, os.listdir(work.WORK_DIR)[0])).read()
        self.assertIn(f"Work in {p['folder']}", prompt)
        self.assertIn("--remote-control Budget", new[-1])

    def test_second_press_does_not_open_a_second_session(self):
        work._tmux = FakeTmux(running=True)
        self.assertIn("already open", work.start(project()))

    def test_status_reads_busy_or_waiting(self):
        work._tmux = FakeTmux(running=True, screen="✻ Thinking… esc to interrupt")
        self.assertEqual(work.status(project()), "busy")
        work._tmux = FakeTmux(running=True, screen="❯ ")
        self.assertEqual(work.status(project()), "waiting")
        work._tmux = FakeTmux()
        self.assertIsNone(work.status(project()))

    def test_a_session_that_reported_back_with_nothing_waiting_is_done(self):
        work._tmux = FakeTmux(running=True, screen="❯ ")
        work.mark_reported(3)
        self.assertEqual(work.status(project()), "done")
        # ...but a blocker on the card means it needs him.
        self.assertEqual(work.status(project(waiting_on="your password")), "waiting")

    def test_a_report_from_before_this_session_does_not_count(self):
        work.mark_reported(3)
        work._tmux = FakeTmux(running=True, screen="❯ ", created=time.time() + 60)
        self.assertEqual(work.status(project()), "waiting")

    def test_project_set_records_the_report(self):
        conn = db.init()
        pid = db.add_project(conn, "Sweep test", next_step="x")
        conn.commit()
        conn.close()
        cos.main(["project-set", f"p{pid}", "--next", "done it", "--waiting", ""])
        self.assertTrue(os.path.exists(work.report_file(pid)))

    def test_sweep_closes_only_finished_sessions_after_a_while(self):
        fake = work._tmux = FakeTmux(running=True, screen="❯ ")
        work.mark_reported(3)
        self.assertEqual(work.sweep([project()]), [])           # just finished
        later = datetime.datetime.now() + work.CLOSE_AFTER
        self.assertEqual(work.sweep([project(waiting_on="a question")], now=later), [])
        self.assertEqual(work.sweep([project()], now=later), ["Budget"])
        self.assertIn(("kill-session", "-t", "work-p3"), fake.calls)

    def test_missing_folder_is_refused(self):
        work._tmux = FakeTmux()
        self.assertIn("doesn't exist", work.start(project(folder="/no/such/place")))

    def test_tell_sends_and_logs(self):
        sent = []
        real_send, real_journal = cos.telegram_send, cos.journal
        cos.telegram_send, cos.journal = sent.append, lambda line: None
        try:
            cos.main(["tell", "Budget: did it"])
        finally:
            cos.telegram_send, cos.journal = real_send, real_journal
        self.assertEqual(sent, ["🛠 Budget: did it"])
        self.assertTrue(db.connect().execute(
            "SELECT 1 FROM log WHERE kind='work'").fetchone())
