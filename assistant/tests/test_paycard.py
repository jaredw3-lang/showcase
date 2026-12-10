"""Run: python3 -m unittest discover tests

bin/paycard is Node; these check its pure helpers (reading a 1Password card,
picking the vault card, what goes in each checkout field) through node.
Fake card numbers only.
"""
import json
import subprocess
import unittest
from pathlib import Path

BIN = Path(__file__).resolve().parent.parent / "bin" / "paycard"

ITEM = {"title": "Test Visa", "fields": [
    {"id": "cardholder", "label": "cardholder name", "value": "Test Person"},
    {"id": "ccnum", "label": "number", "type": "CREDIT_CARD_NUMBER", "value": "4242 4242 4242 4242"},
    {"id": "cvv", "label": "verification number", "type": "CONCEALED", "value": "123"},
    {"id": "expiry", "label": "expiry date", "type": "MONTH_YEAR", "value": "12/2028"},
]}
CARD = {"number": "4242424242424242", "cvv": "123", "name": "Test Person",
        "expiry": {"month": 3, "year": 2028}}
LIST = [{"title": "Alex Visa"}, {"title": "Alex travel card"}, {"title": "Alex HSA card"}]


def js(expr):
    code = f"const s = require({json.dumps(str(BIN))}); console.log(JSON.stringify({expr}));"
    out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
    if out.returncode:
        raise AssertionError(out.stderr)
    return json.loads(out.stdout)


class PaycardTest(unittest.TestCase):
    def test_expiry_formats(self):
        for v in ["202812", "12/2028", "12/28", "2028/12", "12 - 2028"]:
            self.assertEqual(js(f"s.parseExpiry({json.dumps(v)})"), {"month": 12, "year": 2028}, v)
        self.assertIsNone(js("s.parseExpiry('13/2028')"))
        self.assertIsNone(js("s.parseExpiry('')"))

    def test_card_from_item(self):
        c = js(f"s.cardFrom({json.dumps(ITEM)})")
        self.assertEqual(c["number"], "4242424242424242")
        self.assertEqual(c["last4"], "4242")
        self.assertEqual(c["cvv"], "123")
        self.assertEqual(c["name"], "Test Person")
        self.assertEqual(c["expiry"], {"month": 12, "year": 2028})

    def test_pick_card(self):
        pick = lambda want: [i["title"] for i in js(f"s.pickCard({json.dumps(LIST)}, {json.dumps(want)})")]
        self.assertEqual(pick("visa"), ["Alex Visa"])
        self.assertEqual(pick("Alex travel card"), ["Alex travel card"])
        self.assertEqual(len(pick("alex")), 3)  # ambiguous: caller refuses
        self.assertEqual(pick(None), [])  # several cards: must name one
        self.assertEqual(js("s.pickCard([{title: 'Only'}], null).length"), 1)

    def test_values_for_fields(self):
        v = lambda found: js(f"s.valuesFor({json.dumps(CARD)}, {json.dumps(found)})")
        self.assertEqual(v({"number": {}, "cvv": {}, "exp": {"placeholder": "MM / YY", "maxLength": 7}}),
                         {"number": "4242424242424242", "cvv": "123", "exp": "03/28"})
        self.assertEqual(v({"exp": {"placeholder": "MM/YYYY", "maxLength": -1}}), {"exp": "03/2028"})
        self.assertEqual(v({"month": {"select": True}, "year": {"select": True, "maxLength": -1}}),
                         {"month": "03", "year": "2028"})
        self.assertEqual(v({"year": {"maxLength": 2}}), {"year": "28"})
        self.assertEqual(v({"name": {}}), {"name": "Test Person"})
        # Stripe's one-box field ignores the security code until the expiry is in.
        order = js(f"Object.keys(s.valuesFor({json.dumps(CARD)}, "
                   "{cvv: {}, name: {}, number: {}, month: {}, year: {}}))")
        self.assertEqual(order, ["number", "month", "year", "cvv", "name"])

    def test_args(self):
        self.assertEqual(js("s.parseArgs(['nordstrom.com', '--card', 'Alex Visa'])"),
                         {"target": "nordstrom.com", "card": "Alex Visa", "list": False,
                          "boxes": {}, "testCard": False, "check": False, "again": False})
        self.assertTrue(js("s.parseArgs(['x.com', '--check'])")["check"])
        a = js("s.parseArgs(['x.com', '--test-card', '--box', 'number=iframe input[aria-label=\\'Card number\\']', '--box', 'cvv=#cvc'])")
        self.assertTrue(a["testCard"])
        self.assertEqual(a["boxes"], {"number": "iframe input[aria-label='Card number']", "cvv": "#cvc"})
        with self.assertRaises(AssertionError):
            js("s.parseArgs(['x.com', '--box', 'pin=#p'])")

    def test_find_fields_skips_gift_card_and_obeys_boxes(self):
        # Runs FIND_FIELDS on a tiny fake DOM (no browser): rag-bone.com's
        # checkout has a visible gift card "cardNumber" box before the card iframe.
        code = r"""
        const s = require(%s);
        const mk = (attrs) => ({ ...attrs, tagName: 'INPUT', type: attrs.type || 'text', labels: [], disabled: false, readOnly: false,
          placeholder: '', autocomplete: attrs.autocomplete || '', maxLength: -1, _a: {},
          getAttribute(k) { return this._a[k] ?? this[k] ?? null; }, setAttribute(k, v) { this._a[k] = v; },
          hasAttribute(k) { return k in this._a; }, removeAttribute(k) { delete this._a[k]; },
          getBoundingClientRect: () => ({ width: 10, height: 10 }), closest: (sel) => attrs.giftWrap && /gift/.test(sel) ? {} : null,
          matches: () => true });
        const gift = mk({ name: 'dwfrm_adyenGiftCard_cardNumber', id: 'g', type: 'tel' });
        const real = mk({ name: 'number', id: 'cc', autocomplete: 'cc-number' });
        const cvc = mk({ name: 'x', id: 'cvc' });
        const els = [gift, real, cvc];
        global.window = {}; global.window.top = global.window;
        global.getComputedStyle = () => ({ visibility: 'visible', display: 'block' });
        global.location = { href: 'https://x' };
        global.document = { querySelectorAll: (q) => q === '[data-paycard]' ? els.filter((e) => e.hasAttribute('data-paycard')) : els,
          querySelector: (q) => q === '#cvc' ? cvc : null };
        const auto = eval(s.FIND_FIELDS);
        const byBox = eval(s.findFields({ cvv: '#cvc', name: '#missing' }));
        console.log(JSON.stringify({ autoNumber: real._a['data-paycard'], gift: gift._a['data-paycard'] || null,
          boxCvv: cvc._a['data-paycard'], boxFound: Object.keys(byBox.found).sort() }));
        """ % json.dumps(str(BIN))
        out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(out.returncode, 0, out.stderr)
        r = json.loads(out.stdout)
        self.assertEqual(r["autoNumber"], "number")
        self.assertIsNone(r["gift"])
        self.assertEqual(r["boxCvv"], "cvv")
        self.assertNotIn("name", r["boxFound"])  # a box that isn't there is not guessed instead

    def test_hosted_cvv_password_box(self):
        # Spreedly (Pirate Ship, 2026-11-30): the security code is a password box.
        # A password box labeled as the card's code counts on any site; others never do.
        def run(in_iframe, label, ac='off'):
            code = r"""
            const s = require(%s);
            const el = { tagName: 'INPUT', type: 'password', id: 'spreedly-hosted-cvv-input', name: '', labels: [],
              disabled: false, readOnly: false, placeholder: '', autocomplete: %s, maxLength: -1, _a: { 'aria-label': %s },
              getAttribute(k) { return this._a[k] ?? null; }, setAttribute(k, v) { this._a[k] = v; },
              hasAttribute(k) { return k in this._a; }, removeAttribute(k) { delete this._a[k]; },
              getBoundingClientRect: () => ({ width: 10, height: 10 }), closest: () => null, matches: () => true };
            global.window = { name: '' }; global.window.top = %s ? {} : global.window;
            global.getComputedStyle = () => ({ visibility: 'visible', display: 'block' });
            global.location = { href: 'https://x', pathname: '/x' };
            global.document = { querySelectorAll: (q) => q === '[data-paycard]' ? [] : [el], querySelector: () => null };
            const r = eval(s.FIND_FIELDS);
            console.log(JSON.stringify([Object.keys(r.found), r.others]));
            """ % (json.dumps(str(BIN)), json.dumps(ac), json.dumps(label), "true" if in_iframe else "false")
            out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            return json.loads(out.stdout)
        self.assertEqual(run(True, "CVV security code")[0], ["cvv"])
        self.assertEqual(run(False, "CVV security code")[0], ["cvv"])
        found, others = run(True, "Password")
        self.assertEqual(found, [])
        self.assertEqual(run(False, "Enter the one-time security code we texted you")[0], [])
        self.assertEqual(run(True, "", ac="cc-csc")[0], ["cvv"])
        # unclaimed boxes are listed by label only, never by what is typed in them
        self.assertEqual(others, [{"type": "password", "id": "spreedly-hosted-cvv-input", "hint": "spreedly-hosted-cvv-input Password /x"}])


    def test_fill_cooldown(self):
        import tempfile
        with tempfile.TemporaryDirectory() as home:
            code = """
            process.env.HOME = %s; const os = require('node:os'); os.homedir = () => %s;
            const s = require(%s);
            const before = s.lastFill('pirateship.com', 1000);
            s.recordFill('pirateship.com', 1000);
            console.log(JSON.stringify([before, s.lastFill('pirateship.com', 1000 + 60000), s.lastFill('pirateship.com', 1000 + 16 * 60000), s.lastFill('other.com', 2000)]));
            """ % (json.dumps(home), json.dumps(home), json.dumps(str(BIN)))
            out = subprocess.run(["node", "-e", code], capture_output=True, text=True, timeout=30)
            self.assertEqual(out.returncode, 0, out.stderr)
            self.assertEqual(json.loads(out.stdout), [None, 1000, None, None])


if __name__ == "__main__":
    unittest.main()
