"""Live game sharing: .venv/bin/python -m unittest tests/test_live.py"""
import os
import sys
import tempfile
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.setdefault("ANTHROPIC_API_KEY", "test")

import live  # noqa: E402
import server  # noqa: E402

USERS = {"alex": {"password": "pw1"}, "sam": {"password": "pw2"}}
GAME = {"players": ["A", "B", "C"], "settings": {}, "holes": {}}


class LiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        live.LIVE_DIR = self.tmp.name
        server.users_mod.load_users = lambda: USERS
        self.c = server.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def login(self, name, pw):
        self.c.post("/login", data={"username": name, "password": pw})

    def publish(self, **body):
        return self.c.post("/api/live", json={"kind": "wolf", "game": GAME, **body})

    def test_signed_out_cannot_publish(self):
        self.assertEqual(self.publish().status_code, 401)

    def test_share_and_watch_without_login(self):
        self.login("alex", "pw1")
        gid = self.publish().get_json()["id"]
        watcher = server.app.test_client()          # no cookie
        self.assertEqual(watcher.get(f"/watch/{gid}").status_code, 200)
        self.assertEqual(watcher.get("/wolf-rules.js").status_code, 200)
        d = watcher.get(f"/api/watch/{gid}").get_json()
        self.assertEqual(d["kind"], "wolf")
        self.assertEqual(d["game"]["players"], ["A", "B", "C"])
        self.assertNotIn("owner", d)
        self.assertFalse(d["mine"])                 # a stranger: no way into scoring
        self.assertTrue(self.c.get(f"/api/watch/{gid}").get_json()["mine"])
        # the rest of the app stays behind the login
        self.assertEqual(watcher.get("/api/tips").status_code, 401)
        self.assertEqual(watcher.get("/wolf").status_code, 302)

    def test_update_and_owner_only(self):
        self.login("alex", "pw1")
        gid = self.publish().get_json()["id"]
        game2 = dict(GAME, holes={"1": {"scores": [4, 5, 6]}})
        self.assertEqual(self.c.post("/api/live", json={"kind": "wolf", "id": gid, "game": game2}).status_code, 200)
        self.assertIn("1", self.c.get(f"/api/watch/{gid}").get_json()["game"]["holes"])

        other = server.app.test_client()
        other.post("/login", data={"username": "sam", "password": "pw2"})
        r = other.post("/api/live", json={"kind": "wolf", "id": gid, "game": GAME})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(other.post("/api/live/stop", json={"id": gid}).status_code, 403)

        self.assertEqual(self.c.post("/api/live/stop", json={"id": gid}).status_code, 200)
        self.assertEqual(self.c.get(f"/api/watch/{gid}").status_code, 404)

    def test_bad_input(self):
        self.login("alex", "pw1")
        self.assertEqual(self.c.post("/api/live", json={"kind": "poker", "game": GAME}).status_code, 400)
        self.assertEqual(self.c.post("/api/live", json={"kind": "wolf", "game": "x"}).status_code, 400)
        self.assertEqual(self.publish(id="../../users").status_code, 400)
        big = dict(GAME, junk="x" * 70000)
        self.assertEqual(self.c.post("/api/live", json={"kind": "wolf", "game": big}).status_code, 413)
        self.assertEqual(self.c.get("/api/watch/..%2F..%2Fusers").status_code, 404)

    def test_expires(self):
        self.login("alex", "pw1")
        gid = self.publish().get_json()["id"]
        real = time.time
        try:
            live.time.time = lambda: real() + live.EXPIRE_HOURS * 3600 + 60
            self.assertEqual(self.c.get(f"/api/watch/{gid}").status_code, 404)
        finally:
            live.time.time = real
        self.assertFalse(os.listdir(live.LIVE_DIR))


if __name__ == "__main__":
    unittest.main()
