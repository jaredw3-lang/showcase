"""Tests for bin/mailme (SMTP is never contacted)."""
import importlib.machinery
import importlib.util
import io
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PATH = str(Path(__file__).resolve().parent.parent / "bin" / "mailme")


def load():
    loader = importlib.machinery.SourceFileLoader("mailme", PATH)
    spec = importlib.util.spec_from_loader("mailme", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class MailmeTest(unittest.TestCase):
    def setUp(self):
        self.m = load()
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name).resolve()
        (self.home / "docs").mkdir()
        self.ok = self.home / "docs" / "letter.pdf"
        self.ok.write_bytes(b"%PDF-1.4 hi")

    def tearDown(self):
        self.tmp.cleanup()

    def put(self, rel, data=b"x"):
        f = self.home / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(data)
        return f

    def ok_(self, f, secrets=frozenset()):
        return self.m.check_file(f, home=self.home, secrets=secrets)

    def refused(self, f, secrets=frozenset()):
        with self.assertRaises(self.m.Refused):
            self.ok_(f, secrets)

    def test_normal_documents_allowed(self):
        for rel in ["docs/a.pdf", "docs/b.docx", "Desktop/c.jpg", "Downloads/d.xlsx",
                    "sam-tax-2022/notes.md"]:
            self.ok_(self.put(rel))

    def test_wrong_types_refused(self):
        for rel in ["docs/prod.env", "docs/key.pem", "docs/creds.json", "docs/db.sqlite",
                    "docs/export.1pux", "docs/noext", "docs/run.sh"]:
            self.refused(self.put(rel))

    def test_blocked_places(self):
        for rel in [".ssh/id.txt", ".claude/notes.md", "docs/.hidden.pdf", ".Trash/a.pdf",
                    "Library/Application Support/Google/Chrome/Default/x.txt",
                    "code/chief-of-staff/notes.txt", "ai-memory/me.md"]:
            self.refused(self.put(rel))

    def test_renamed_secret_refused_by_content(self):
        f = self.put("docs/notes.txt", b"hello\nPASSWORD=abcdefghijklmnop\n")
        self.refused(f, secrets={b"abcdefghijklmnop"})
        for tok in [b"-----BEGIN OPENSSH PRIVATE KEY-----", b"ghp_" + b"a" * 36,
                    b"sk-ant-" + b"b" * 30, b"123456789:AA" + b"c" * 33, b"AKIA" + b"D" * 16]:
            self.refused(self.put("docs/t.txt", b"x " + tok))

    def test_outside_home_refused(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf") as f:
            self.refused(f.name)

    def test_tmp_allowed(self):
        with tempfile.NamedTemporaryFile(suffix=".pdf", dir="/tmp") as f:
            self.ok_(f.name)

    def test_symlink_to_secret_refused(self):
        secret = self.put(".ssh/id_rsa", b"k")
        link = self.home / "docs" / "innocent.pdf"
        link.symlink_to(secret)
        self.refused(link)

    def test_missing_and_directory(self):
        self.refused(self.home / "nope.pdf")
        self.refused(self.home / "docs")

    def test_recipient_fixed(self):
        msg = self.m.build("me@x", "Subj", "hi", [("letter.pdf", b"%PDF")])
        self.assertEqual(msg["To"], "me@x")       # always the sender
        self.assertEqual([p.get_filename() for p in msg.iter_attachments()], ["letter.pdf"])

    def test_html_body(self):
        h = "<h3>Hi</h3><p>One &amp; two</p><ol><li>a</li><li>b</li></ol>"
        msg = self.m.build("me@x", "S", "", [("a.pdf", b"%PDF")], h)
        self.assertEqual(msg.get_body(("html",)).get_content().strip(), h)
        plain = msg.get_body(("plain",)).get_content()
        self.assertIn("One & two", plain)
        self.assertIn("- a", plain)
        self.assertEqual([p.get_filename() for p in msg.iter_attachments()], ["a.pdf"])

    def test_subject_newlines_flattened(self):
        self.assertEqual(self.m.clean_subject("a\r\nBcc: x@evil.com"), "a Bcc: x@evil.com")

    def run_main(self, argv):
        out = io.StringIO()
        with redirect_stdout(out), \
                mock.patch.object(self.m, "secret_values", return_value=set()), \
                mock.patch.object(self.m, "HOME", self.home), \
                mock.patch.object(self.m, "read_env", return_value={"MAILME_FROM": "me@x",
                                                                     "MAILME_APP_PASSWORD": "pw"}), \
                mock.patch.object(self.m, "sent_today", return_value=0), \
                mock.patch.object(self.m.smtplib, "SMTP_SSL") as smtp:
            code = self.m.main(argv)
        return code, out.getvalue(), smtp

    def test_main_exit_codes(self):
        code, out, smtp = self.run_main(["Subj", "--dry-run", str(self.ok)])
        self.assertEqual(code, 0)
        smtp.assert_not_called()
        self.assertEqual(self.run_main(["Subj", "--to", "evil@x.com", str(self.ok)])[0], 1)
        self.assertEqual(self.run_main(["Subj"])[0], 1)  # nothing to send
        self.assertEqual(self.run_main([])[0], 1)  # bad args -> 1, not argparse's 2

    def test_note_with_token_refused(self):
        self.assertEqual(self.run_main(["Subj", "--body", "ghp_" + "a" * 36])[0], 1)

    def test_daily_count(self):
        import datetime
        log = self.home / "log.jsonl"
        log.write_text('{"at": "2026-12-07T10:00:00"}\n{"at": "2026-12-06T10:00:00"}\nbad\n')
        self.assertEqual(self.m.sent_today(log, datetime.datetime(2026, 12, 7, 12)), 1)


if __name__ == "__main__":
    unittest.main()
