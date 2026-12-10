"""Projects: python3 -m unittest tests.test_projects"""
import io
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

os.environ["LIFE_DB"] = os.path.join(tempfile.mkdtemp(), "life.db")
os.environ["ANTHROPIC_API_KEY"] = ""
os.environ.pop("LIFE_PASSWORD", None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cos  # noqa: E402
import db  # noqa: E402
import projects  # noqa: E402


def run(*argv):
    out = io.StringIO()
    with redirect_stdout(out):
        cos.main(list(argv))
    return out.getvalue()


class ProjectsTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        self.repo = tempfile.mkdtemp()
        git = ["git", "-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t"]
        subprocess.run(git[:3] + ["init", "-q", "-b", "main"], check=True)
        open(os.path.join(self.repo, "a.txt"), "w").write("x")
        subprocess.run(git + ["add", "."], check=True)
        subprocess.run(git + ["commit", "-qm", "First thing"], check=True)

    def test_git_facts_are_read_live(self):
        facts = projects.git_facts(self.repo)
        self.assertEqual(facts["last_msg"], "First thing")
        self.assertEqual(facts["unsaved"], 0)
        open(os.path.join(self.repo, "b.txt"), "w").write("y")
        self.assertEqual(projects.git_facts(self.repo)["unsaved"], 1)

    def test_missing_folder_and_no_folder_do_not_crash(self):
        self.assertTrue(projects.git_facts("/no/such/folder")["missing"])
        self.assertIsNone(projects.git_facts(None))

    def test_add_set_and_list(self):
        run("project-add", "Budget", "--folder", self.repo, "--next", "pull Monarch")
        out = run("projects")
        self.assertIn("Budget", out)
        self.assertIn("pull Monarch", out)
        self.assertIn("last change today", out)
        run("project-set", "budg", "--next", "add charts", "--waiting", "")
        row = db.connect().execute("SELECT * FROM projects").fetchone()
        self.assertEqual(row["next_step"], "add charts")
        self.assertIsNone(row["waiting_on"])

    def test_ideas_get_their_own_list_and_button(self):
        import app
        import work
        real_tmux, real_dir = work._tmux, work.WORK_DIR
        work._tmux = lambda *a: type("R", (), {"returncode": 1 if a[0] == "has-session" else 0,
                                               "stdout": "", "stderr": ""})()
        work.WORK_DIR = tempfile.mkdtemp()
        run("projects")                       # creates the scratch database
        try:
            client = app.app.test_client()
            with client.session_transaction() as sess:
                sess["in"] = True
            empty = client.get("/projects").get_data(as_text=True)
            self.assertIn('id="idea-add" hidden', empty)     # the add box waits behind + Add
            added = client.post("/projects/add", data={"name": "Recipe scaler", "status": "idea",
                                                       "about": "double a recipe"})
            self.assertTrue(added.location.endswith("/projects"))   # back to the tab, not the idea
            page = client.get("/projects").get_data(as_text=True)
            self.assertIn("Ideas", page)
            self.assertIn("double a recipe", page)
            row = db.connect().execute("SELECT * FROM projects").fetchone()
            self.assertEqual(row["status"], "idea")
            self.assertIn("Work on this", client.get(f"/projects/{row['id']}").get_data(as_text=True))
            started = client.post(f"/projects/{row['id']}/work")
            self.assertTrue(started.location.endswith("/projects"))
            self.assertEqual(db.get_project(db.connect(), row["id"])["status"], "active")
        finally:
            work._tmux, work.WORK_DIR = real_tmux, real_dir

    def test_bad_status_is_refused_on_add(self):
        with self.assertRaises(SystemExit):
            run("project-add", "X", "--status", "someday")

    def test_ambiguous_name_changes_nothing(self):
        run("project-add", "Bot one")
        run("project-add", "Bot two")
        with self.assertRaises(SystemExit):
            run("project-set", "bot", "--next", "x")

    def test_done_projects_hidden_unless_all(self):
        run("project-add", "Old", "--status", "done")
        self.assertNotIn("Old", run("projects"))
        self.assertIn("Old", run("projects", "--all"))

    def test_page_renders_and_saves(self):
        import app
        run("project-add", "TeeBooker", "--folder", self.repo, "--about", "golf")
        client = app.app.test_client()
        with client.session_transaction() as sess:
            sess["in"] = True                 # past the login, if .env sets one
        page = client.get("/projects").get_data(as_text=True)
        self.assertIn("TeeBooker", page)
        self.assertIn("today", page)
        detail = client.get("/projects/1").get_data(as_text=True)
        self.assertIn("golf", detail)
        self.assertIn("First thing", detail)
        self.assertEqual(client.get("/projects/new").status_code, 200)
        client.post("/projects/1/save", data={"name": "TeeBooker", "next_step": "scan faster",
                                          "status": "paused"})
        row = db.connect().execute("SELECT * FROM projects").fetchone()
        self.assertEqual((row["next_step"], row["status"]), ("scan faster", "paused"))

    def test_status_buttons(self):
        import app
        run("project-add", "TeeBooker")
        client = app.app.test_client()
        with client.session_transaction() as sess:
            sess["in"] = True
        detail = client.get("/projects/1").get_data(as_text=True)
        self.assertIn('value="done"', detail)
        client.post("/projects/1/status", data={"status": "done"})
        status = lambda: db.connect().execute("SELECT status FROM projects").fetchone()[0]
        self.assertEqual(status(), "done")
        client.post("/projects/1/status", data={"status": "bogus"})
        self.assertEqual(status(), "done")       # unknown status changes nothing
        client.post("/projects/1/status", data={"status": "active"})
        self.assertEqual(status(), "active")


if __name__ == "__main__":
    unittest.main()
