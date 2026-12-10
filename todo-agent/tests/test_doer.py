"""Run with: python3 -m unittest discover tests

Never touches the live database, tmux, Claude or Telegram: each test builds a
scratch SQLite file and passes fakes for triage, session start and tell.
"""
import argparse
import datetime
import json
import os
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import doer  # noqa: E402


def make_db(path, rows):
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE tasks (id INTEGER PRIMARY KEY, title TEXT, notes TEXT,
        area TEXT, due_date TEXT, hard INTEGER DEFAULT 0, due_time TEXT,
        status TEXT DEFAULT 'open', snoozed_until TEXT, defer_count INTEGER DEFAULT 0,
        parent_id INTEGER)""")
    for r in rows:
        cols = ", ".join(r)
        conn.execute(f"INSERT INTO tasks ({cols}) VALUES ({', '.join('?' * len(r))})",
                     list(r.values()))
    conn.commit()
    conn.close()


class DoerTest(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp()
        self.db = os.path.join(self.dir, "life.db")
        doer.STATE_PATH = os.path.join(self.dir, "state.json")
        doer.open_sessions = lambda: []
        doer.RULES_PATH = os.path.join(self.dir, "no-rules.md")
        future = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
        make_db(self.db, [
            {"id": 1, "title": "Review window drawings", "notes": "from the architect"},
            {"id": 2, "title": "Attend allergy appointment", "due_date": "2026-10-13", "hard": 1},
            {"id": 3, "title": "Snoozed thing", "snoozed_until": future},
            {"id": 4, "title": "Done thing", "status": "done"},
            {"id": 5, "title": "Find the drawings email", "parent_id": 1},
            {"id": 6, "title": "Renew passport"},
            {"id": 7, "title": "Book dentist"},
        ])
        self.told, self.started = [], []

    def args(self, **kw):
        kw.setdefault("dry_run", False)
        return argparse.Namespace(db=self.db, **kw)

    def ask(self, prompt):
        if "allergy" in prompt:
            return '{"verdict": "skip", "reason": "in person", "plan": ""}'
        return 'Sure: {"verdict": "attempt", "reason": "doable", "plan": "find it"}'

    def start(self, task, plan):
        self.started.append(task["id"])
        return None

    def run_once(self, **kw):
        doer.cmd_run(self.args(**kw), ask=self.ask, start=self.start, tell=self.told.append)

    def test_open_tasks_filters_and_attaches_steps(self):
        tasks = doer.open_tasks(self.db)
        self.assertEqual([t["id"] for t in tasks], [1, 2, 6, 7])
        self.assertEqual(tasks[0]["steps"], ["Find the drawings email"])

    def test_run_caps_new_sessions_and_leaves_rest_for_tomorrow(self):
        self.run_once()
        self.assertEqual(self.started, [1, 6])           # cap of 2; #2 skipped
        state = json.load(open(doer.STATE_PATH))
        self.assertEqual(set(state["tasks"]), {"1", "2", "6"})  # #7 not recorded
        self.assertEqual(len(self.told), 1)
        self.run_once()                                   # next day: picks up #7 only
        self.assertEqual(self.started, [1, 6, 7])

    def test_dry_run_starts_and_records_nothing(self):
        self.run_once(dry_run=True)
        self.assertEqual(self.started, [])
        self.assertFalse(os.path.exists(doer.STATE_PATH))
        self.assertEqual(self.told, [])

    def test_open_session_counts_against_room(self):
        doer.open_sessions = lambda: [6, 7]
        self.run_once()
        self.assertEqual(self.started, [1])               # 3 max open, 2 already

    def test_retitled_task_is_looked_at_again(self):
        self.run_once()
        conn = sqlite3.connect(self.db)
        conn.execute("UPDATE tasks SET title = 'Renew passport before Dec trip' WHERE id = 6")
        conn.commit()
        conn.close()
        self.started.clear()
        self.run_once()
        self.assertIn(6, self.started)

    def test_parse_verdict(self):
        self.assertEqual(doer.parse_verdict('x {"verdict":"skip","reason":"r"} y')["verdict"], "skip")
        with self.assertRaises(ValueError):
            doer.parse_verdict("no json")
        with self.assertRaises(ValueError):
            doer.parse_verdict('{"verdict": "maybe"}')

    def test_prompt_has_the_safety_rules(self):
        task = doer.open_tasks(self.db)[0]
        p = doer.build_prompt(task, "find it")
        self.assertIn("ASK FIRST", p)
        self.assertIn("mark it done yourself with `cos done <id>`", p)
        self.assertIn("Never drop it or change its date", p)
        self.assertIn("Find the drawings email", p)
        self.assertIn("note 1", p)

    def test_rules_reach_triage_and_session(self):
        rules = os.path.join(self.dir, "rules.md")
        with open(rules, "w") as f:
            f.write("- Skip appointments.")
        doer.RULES_PATH = rules
        seen = []
        doer.triage(doer.open_tasks(self.db)[0], ask=lambda p: seen.append(p) or self.ask(p))
        self.assertIn("Skip appointments.", seen[0])
        self.assertIn("Skip appointments.", doer.build_prompt(doer.open_tasks(self.db)[0]))

    def test_append_note(self):
        self.assertEqual(doer.append_note(None, "hi", "2026-10-12"), "🤖 2026-10-12: hi")
        self.assertEqual(doer.append_note("old\n", "hi", "2026-10-12"),
                         "old\n\n🤖 2026-10-12: hi")


if __name__ == "__main__":
    unittest.main()
