"""The command line the Telegram bot drives: python3 -m unittest tests.test_cos"""
import datetime
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

os.environ["LIFE_DB"] = os.path.join(tempfile.mkdtemp(), "life.db")
os.environ["ANTHROPIC_API_KEY"] = ""      # parser only; never a model call in tests
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cos  # noqa: E402
import db  # noqa: E402


def run(*argv):
    out = io.StringIO()
    with redirect_stdout(out):
        cos.main(list(argv))
    return out.getvalue()


class CosTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        cos.journal = lambda line: None       # keep ~/ai-memory out of tests

    def test_add_uses_the_shared_parser(self):
        out = run("add", "pay the water bill by friday #money")
        self.assertIn("pay the water bill", out)
        row = db.connect().execute("SELECT * FROM tasks").fetchone()
        self.assertTrue(row["due_date"])
        self.assertEqual(row["hard"], 1)          # "by friday" is a hard deadline

    def test_bare_day_is_soft(self):
        run("add", "call the vet friday")
        row = db.connect().execute("SELECT * FROM tasks").fetchone()
        self.assertTrue(row["due_date"])
        self.assertEqual(row["hard"], 0)

    def test_duplicate_is_not_added_twice(self):
        run("add", "call the vet tomorrow")
        run("add", "call the vet tomorrow")
        self.assertEqual(db.connect().execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)

    def test_done_and_reopen(self):
        run("add", "call the vet")
        run("done", "1")
        self.assertEqual(db.connect().execute("SELECT status FROM tasks").fetchone()[0], "done")
        run("reopen", "1")
        self.assertEqual(db.connect().execute("SELECT status FROM tasks").fetchone()[0], "open")

    def test_defer_moves_the_date_counts_the_push_and_stays_hard(self):
        run("add", "pay the water bill by friday")
        out = run("defer", "1", "2030-01-01")
        row = db.connect().execute("SELECT * FROM tasks").fetchone()
        self.assertEqual(row["defer_count"], 1)
        self.assertEqual(row["due_date"], "2030-01-01")
        self.assertEqual(row["hard"], 1)
        self.assertIn("push number 1", out)

    def test_edit_date_flags(self):
        run("add", "call the vet")
        run("edit", "1", "--due", "2030-01-01")
        row = db.get_task(db.connect(), 1)
        self.assertEqual((row["due_date"], row["hard"]), ("2030-01-01", 1))
        run("edit", "1", "--soft")
        self.assertEqual(db.get_task(db.connect(), 1)["hard"], 0)
        run("edit", "1", "--date", "2030-02-02", "--hard")
        row = db.get_task(db.connect(), 1)
        self.assertEqual((row["due_date"], row["hard"]), ("2030-02-02", 1))

    def test_only_a_missed_hard_date_is_overdue(self):
        conn = db.init()
        past = (datetime.date.today() - datetime.timedelta(days=2)).isoformat()
        bill = db.add_task(conn, "pay the bill", due_date=past, hard=True)
        call = db.add_task(conn, "call mum", due_date=past)
        db.add_task(conn, "someday thing")
        self.assertEqual([r["id"] for r in db.overdue_tasks(conn)], [bill])
        # A missed soft day rolls forward onto today instead.
        self.assertEqual([r["id"] for r in db.planned_for(conn)], [call])
        self.assertEqual([r["id"] for r in db.slipped_tasks(conn)], [call])
        c = db.counts(conn)
        self.assertEqual((c["overdue"], c["today"], c["undated"]), (1, 1, 1))

    def test_migration_from_two_dates(self):
        import sqlite3
        conn = sqlite3.connect(db.DB_PATH)
        conn.executescript(db.SCHEMA.replace(
            "    hard          INTEGER NOT NULL DEFAULT 0,     -- 1 = a real deadline; see above\n",
            "    do_date       TEXT,\n"))
        rows = [  # title, deadline, plan -> date, hard
            ("bill, plan before deadline", "2030-01-10", "2030-01-05"),
            ("deadline only", "2030-01-10", None),
            ("plan only", None, "2030-01-05"),
            ("plan after deadline", "2030-01-10", "2030-01-15"),
            ("same day", "2030-01-10", "2030-01-10"),
            ("neither", None, None),
        ]
        for title, due, do in rows:
            conn.execute("INSERT INTO tasks (title, due_date, do_date, created_at) "
                         "VALUES (?,?,?,'x')", (title, due, do))
        conn.commit()
        conn.close()
        got = {r["title"]: (r["due_date"], r["hard"])
               for r in db.init().execute("SELECT * FROM tasks")}
        self.assertEqual(got, {
            "bill, plan before deadline": ("2030-01-10", 1),
            "deadline only": ("2030-01-10", 1),
            "plan only": ("2030-01-05", 0),
            "plan after deadline": ("2030-01-15", 0),
            "same day": ("2030-01-10", 0),
            "neither": (None, 0),
        })

    def test_unreadable_date_changes_nothing(self):
        run("add", "call the vet")
        with self.assertRaises(SystemExit):
            run("defer", "1", "blorp")
        self.assertEqual(db.connect().execute("SELECT defer_count FROM tasks").fetchone()[0], 0)

    def test_unknown_task(self):
        with self.assertRaises(SystemExit):
            run("done", "99")

    def test_notify_sends_reminders_any_hour_and_suggestions_only_by_day(self):
        conn = db.init()
        db.add_reminder(conn, "take the bins out", "2026-01-01 00:00")
        db.add_suggestion(conn, "Renew passport", "email", source_ref="m1")
        conn.commit()
        sent = []
        cos.cmd_notify(conn, None, send=sent.append, now=datetime.datetime(2026, 10, 11, 23, 0))
        self.assertEqual(sent, ["⏰ take the bins out"])
        cos.cmd_notify(conn, None, send=sent.append, now=datetime.datetime(2026, 10, 12, 9, 0))
        cos.cmd_notify(conn, None, send=sent.append, now=datetime.datetime(2026, 10, 12, 9, 1))
        self.assertEqual(len(sent), 2)            # each thing exactly once
        self.assertIn("Renew passport", sent[1])
        self.assertIn("s1", sent[1])

    def test_failed_send_is_retried(self):
        conn = db.init()
        db.add_reminder(conn, "x", "2026-01-01 00:00")
        conn.commit()

        def boom(_):
            raise OSError("offline")
        cos.cmd_notify(conn, None, send=boom, now=datetime.datetime(2026, 10, 11, 12, 0))
        sent = []
        cos.cmd_notify(conn, None, send=sent.append, now=datetime.datetime(2026, 10, 11, 12, 1))
        self.assertEqual(sent, ["⏰ x"])

    def test_remind_me_with_a_time_is_one_todo_that_pings_once(self):
        out = run("add", "Remind me to put wet wipes in backpack tonight 7pm")
        self.assertIn("pings on Telegram at 19:00", out)
        conn = db.init()
        row = conn.execute("SELECT * FROM tasks").fetchone()
        self.assertEqual(row["title"], "put wet wipes in backpack")
        self.assertEqual(row["due_time"], "19:00")
        today = datetime.date.today()
        at = lambda h, m: datetime.datetime.combine(today, datetime.time(h, m))  # noqa: E731
        sent = []
        cos.cmd_notify(conn, None, send=sent.append, now=at(18, 59))
        self.assertEqual(sent, [])
        cos.cmd_notify(conn, None, send=sent.append, now=at(19, 0))
        cos.cmd_notify(conn, None, send=sent.append, now=at(19, 1))
        self.assertEqual(len(sent), 1)
        self.assertIn("put wet wipes in backpack", sent[0])

    def test_done_todos_do_not_ping_and_a_new_time_pings_again(self):
        run("remind", "2030-01-01 09:00", "remind me to call Dana")
        conn = db.init()
        row = conn.execute("SELECT * FROM tasks").fetchone()
        self.assertEqual((row["title"], row["due_date"], row["due_time"]),
                         ("Call Dana", "2030-01-01", "09:00"))
        sent = []
        cos.cmd_notify(conn, None, send=sent.append, now=datetime.datetime(2030, 1, 1, 9, 0))
        self.assertEqual(len(sent), 1)
        run("edit", str(row["id"]), "--time", "10:00")
        cos.cmd_notify(conn, None, send=sent.append, now=datetime.datetime(2030, 1, 1, 10, 0))
        self.assertEqual(len(sent), 2)
        run("edit", str(row["id"]), "--time", "11:00")
        run("done", str(row["id"]))
        cos.cmd_notify(conn, None, send=sent.append, now=datetime.datetime(2030, 1, 1, 11, 0))
        self.assertEqual(len(sent), 2)

    def test_remind_on_something_already_listed_sets_its_time(self):
        run("add", "call Dana")
        out = run("remind", "2030-01-01 09:00", "call Dana")
        self.assertIn("Set it to 2030-01-01 09:00", out)
        self.assertEqual(db.connect().execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)

    def test_accept_suggestion_makes_a_task(self):
        conn = db.init()
        db.add_suggestion(conn, "Renew passport", "email", source_ref="m1")
        conn.commit()
        out = run("accept", "s1")
        self.assertIn("Renew passport", out)
        self.assertEqual(db.connect().execute("SELECT COUNT(*) FROM tasks").fetchone()[0], 1)


class MailTest(unittest.TestCase):
    """mail-search / mail-read, with email_scan faked so no IMAP is touched."""

    def setUp(self):
        import email_scan
        self.calls = []
        self.saved = (email_scan.search, email_scan.read)

        def search(query, **kw):
            self.calls.append(("search", query, kw))
            return [{"date": "2026-08-31", "from": "tickets@cityarena.example",
                     "subject": "City Arena Ticket Confirmation", "id": "<abc@x>"}]

        def read(message_id, **kw):
            self.calls.append(("read", message_id, kw))
            return None if message_id == "missing" else {
                "from": "tickets@cityarena.example", "to": "me", "date": "Mon",
                "subject": "City Arena Ticket Confirmation", "body": "Order TS-1",
                "truncated": False}

        email_scan.search, email_scan.read = search, read

    def tearDown(self):
        import email_scan
        email_scan.search, email_scan.read = self.saved

    def test_search_looks_everywhere_for_a_year(self):
        out = run("mail-search", "tickets@cityarena.example")
        self.assertIn("City Arena Ticket Confirmation", out)
        self.assertIn("id: <abc@x>", out)
        _, query, kw = self.calls[0]
        self.assertEqual(query, "tickets@cityarena.example")
        self.assertEqual(kw, {"days": 365, "deep": False, "everywhere": True})

    def test_read_prints_the_body(self):
        out = run("mail-read", "<abc@x>")
        self.assertIn("Order TS-1", out)
        self.assertTrue(self.calls[0][2]["everywhere"])

    def test_read_unknown_id(self):
        self.assertIn("No message", run("mail-read", "missing"))


if __name__ == "__main__":
    unittest.main()
