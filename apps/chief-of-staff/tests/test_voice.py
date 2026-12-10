"""Voice shortcut endpoint: python3 -m unittest tests.test_voice"""
import os
import stat
import sys
import tempfile
import unittest

os.environ.pop("LIFE_PASSWORD", None)
os.environ.pop("VOICE_TOKEN", None)
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import app  # noqa: E402
import db  # noqa: E402


def fake_script(body):
    path = os.path.join(tempfile.mkdtemp(), "voice")
    with open(path, "w") as f:
        f.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, stat.S_IRWXU)
    return path


class VoiceTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        db.init().close()
        self.client = app.app.test_client()
        with self.client.session_transaction() as sess:
            sess["in"] = True
        page = self.client.get("/capture").get_data(as_text=True)
        self.assertIn("api/voice", page)
        with app.app.app_context():
            app.g.db = db.connect()
            self.token = app.voice_token()
            self.assertNotEqual(self.token, app.capture_token())
        self.assertIn(self.token, page)
        self.out = os.path.join(tempfile.mkdtemp(), "got")

    def post(self, text, token=None):
        return self.client.post("/api/voice", json={"text": text},
                                headers={"X-Voice-Token": token or self.token})

    def test_bad_token(self):
        self.assertEqual(self.post("hi", token="nope").status_code, 403)

    def test_passes_words_to_script(self):
        app.VOICE_SCRIPT = fake_script(f"cat > {self.out}; echo Sent")
        r = self.post("what's on my list")
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["spoken"], "")
        self.assertEqual(open(self.out).read(), "what's on my list")

    def test_script_failure_is_spoken(self):
        app.VOICE_SCRIPT = fake_script("echo \"The Telegram bot isn't running on the Mac.\"; exit 2")
        r = self.post("hi")
        self.assertEqual(r.status_code, 502)
        self.assertIn("isn't running", r.get_json()["spoken"])

    def test_skips_the_login_page(self):
        # The Shortcut has no cookie; with a password set it must still get in.
        os.environ["LIFE_PASSWORD"] = "x"
        try:
            r = self.client.__class__(app.app).post(
                "/api/voice", json={"text": "hi"}, headers={"X-Voice-Token": "nope"})
        finally:
            os.environ.pop("LIFE_PASSWORD")
        self.assertEqual(r.status_code, 403)

    def test_sam_has_her_own_token_and_bot(self):
        with app.app.app_context():
            app.g.db = db.connect()
            htoken = app.sam_voice_token()
        self.assertNotEqual(htoken, self.token)
        app.PARTNER_VOICE_SCRIPT = fake_script(f"cat > {self.out}; echo Sent")
        # Alex's token can't reach her bot, hers can't reach his.
        self.assertEqual(self.client.post("/api/voice/sam", json={"text": "hi"},
                                          headers={"X-Voice-Token": self.token}).status_code, 403)
        self.assertEqual(self.post("hi", token=htoken).status_code, 403)
        r = self.client.post("/api/voice/sam", json={"text": "what's on saturday"},
                             headers={"X-Voice-Token": htoken})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(open(self.out).read(), "what's on saturday")

    def test_sam_sees_her_phone_tab(self):
        c = app.app.test_client()
        with c.session_transaction() as sess:
            sess["in"] = True
            sess["user"] = "sam"
        page = c.get("/phone").get_data(as_text=True)
        self.assertIn("api/voice/sam", page)
        self.assertNotIn(self.token, page)
        self.assertEqual(c.get("/capture").status_code, 302)  # still only her tabs

    def test_empty(self):
        self.assertEqual(self.post("  ").status_code, 400)


if __name__ == "__main__":
    unittest.main()
