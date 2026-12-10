"""Run: python3 -m unittest discover tests

bin/signin is Node; these check its pure helpers (which vault login fits
which website) by calling them through node.
"""
import json
import subprocess
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin" / "signin"

ITEMS = [
    {"id": "1", "title": "Monarch", "category": "LOGIN", "urls": [{"href": "monarch.com"}]},
    {"id": "2", "title": "accounts.google.com", "category": "LOGIN",
     "urls": [{"href": "https://accounts.google.com/ServiceLogin?x=1"}]},
    {"id": "3", "title": "City Golf", "category": "LOGIN", "urls": []},
    {"id": "4", "title": "Alex travel card", "category": "CREDIT_CARD", "urls": []},
    {"id": "5", "title": "budget app", "category": "LOGIN",
     "urls": [{"href": "https://budget.example.duckdns.org/login?next=/"}]},
]


def js(expr):
    code = f"const s = require({json.dumps(str(BIN))}); console.log(JSON.stringify({expr}));"
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


def match(host, title=None):
    ids = js(f"s.matchItems({json.dumps(ITEMS)}, {json.dumps(host)}, {json.dumps(title)}).map(i => i.id)")
    return ids


class SigninTest(unittest.TestCase):
    def test_host_and_site(self):
        self.assertEqual(js("s.hostOf('https://www.Example.com/login')"), "example.com")
        self.assertEqual(js("s.hostOf('monarch.com')"), "monarch.com")
        self.assertEqual(js("s.siteOf('app.monarch.com')"), "monarch.com")
        self.assertEqual(js("s.siteOf('www.bbc.co.uk')"), "bbc.co.uk")

    def test_matches_by_website(self):
        self.assertEqual(match("app.monarch.com"), ["1"])
        self.assertEqual(match("accounts.google.com"), ["2"])
        self.assertEqual(match("budget.example.duckdns.org"), ["5"])

    def test_no_website_falls_back_to_title(self):
        self.assertEqual(match("citygolfclub.example.com"), [])
        self.assertEqual(match("citygolf.com"), ["3"])

    def test_by_title_and_never_cards(self):
        self.assertEqual(match("whatever.com", "city golf"), ["3"])
        self.assertEqual(match("whatever.com", "united"), [])
        self.assertEqual(match("unknown.com"), [])

    def test_logins_only_typed_on_their_own_site(self):
        def ok(i, host):
            return js(f"s.allowedOn({json.dumps(ITEMS[i])}, {json.dumps(host)})")
        self.assertTrue(ok(0, "monarch.com"))
        self.assertTrue(ok(0, "app.monarch.com"))
        self.assertFalse(ok(0, "monarch.com.evil.io"))
        self.assertFalse(ok(0, "evilmonarch.com"))
        self.assertTrue(ok(4, "budget.example.duckdns.org"))
        self.assertFalse(ok(4, "evil.duckdns.org"))   # shared domain: exact host only
        self.assertFalse(ok(2, "citygolf.com"))         # no website saved: never typed
        self.assertFalse(ok(2, "whatever.com"))
        mac = {"id": "9", "title": "alex mac password", "category": "LOGIN", "urls": []}
        self.assertFalse(js(f"s.allowedOn({json.dumps(mac)}, 'evil.com')"))
        rc = {"id": "8", "title": "reservecalifornia.com", "category": "LOGIN", "urls": []}
        self.assertTrue(js(f"s.allowedOn({json.dumps(rc)}, 'www.reservecalifornia.com')"))

    def test_https_only(self):
        self.assertTrue(js("s.safePageUrl('https://x.com/login')"))
        self.assertFalse(js("s.safePageUrl('http://x.com/login')"))
        self.assertTrue(js("s.safePageUrl('http://127.0.0.1:5010/login')"))
        self.assertFalse(js("s.safePageUrl('data:text/html,hi')"))

    def test_reads_only_op_lines_from_env(self):
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".env", delete=False) as f:
            f.write("FOO=a b c\nOP_VAULT='Chief of Staff'\nOP_SERVICE_ACCOUNT_TOKEN=ops_x\n")
        env = js(f"s.readEnv({json.dumps(f.name)})")
        self.assertEqual(env, {"OP_VAULT": "Chief of Staff", "OP_SERVICE_ACCOUNT_TOKEN": "ops_x"})

    def test_signup_flag(self):
        a = js("s.parseArgs(['https://x.com/sign-up', '--signup', '--item', 'X'])")
        self.assertEqual((a["target"], a["signup"], a["item"]), ("https://x.com/sign-up", True, "X"))
        self.assertFalse(js("s.parseArgs(['x.com'])")["signup"])
        self.assertTrue(js("s.parseArgs(['x.com', '--signup', '--submit'])")["submit"])


if __name__ == "__main__":
    unittest.main()
