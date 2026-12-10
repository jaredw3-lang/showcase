"""python3 -m unittest discover tests"""
import datetime
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
FIX = os.path.join(ROOT, "tests", "fixtures")
CARD = os.path.join(FIX, "Chase4321_Activity20261011.CSV")
CHECKING = os.path.join(FIX, "Chase8765_Activity20261011.CSV")

import db  # noqa: E402
import importer  # noqa: E402


def read(path):
    with open(path, encoding="utf-8-sig") as f:
        return f.read()


class ImporterTest(unittest.TestCase):
    def test_card(self):
        kind, rows = importer.parse(read(CARD), CARD)
        self.assertEqual(kind, "card")
        self.assertEqual(len(rows), 8)
        by_desc = {r["description"]: r for r in rows}
        self.assertEqual(by_desc["Payment Thank You-Mobile"]["kind"], "transfer")
        self.assertEqual(by_desc["HARVEST LANE MARKET #552"]["chase_category"], "Groceries")
        self.assertEqual(by_desc["HARVEST LANE MARKET #552"]["date"], "2026-10-09")

    def test_same_purchase_twice_is_two_rows(self):
        _, rows = importer.parse(read(CARD), CARD)
        coffees = [r for r in rows if "DRIFTWOOD" in r["description"]]
        self.assertEqual(len({r["fingerprint"] for r in coffees}), 2)

    def test_checking(self):
        kind, rows = importer.parse(read(CHECKING), CHECKING)
        self.assertEqual(kind, "checking")
        k = {r["description"].split()[0] + str(r["amount"]): r for r in rows}
        self.assertEqual(k["Zelle-45.0"]["kind"], "spend")
        self.assertEqual(k["Zelle-45.0"]["chase_category"], "Zelle")
        self.assertEqual(k["Zelle30.0"]["kind"], "income")
        self.assertEqual(k["Payment-1250.0"]["kind"], "transfer")
        self.assertEqual(k["ACME2800.0"]["kind"], "income")
        self.assertEqual(k["GREENLEAF-2100.0"]["kind"], "spend")
        # Chase pads descriptions with runs of spaces
        self.assertNotIn("  ", k["ACME2800.0"]["description"])

    def test_not_chase(self):
        with self.assertRaises(importer.ImportError_):
            importer.parse(read(os.path.join(FIX, "not_chase.csv")), "not_chase.csv")

    def test_last_four(self):
        self.assertEqual(importer.last_four("Chase4321_Activity20261011.CSV"), "4321")
        self.assertIsNone(importer.last_four("export.csv"))


class DbTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(os.path.join(self.tmp.name, "t.db"))
        for path in (CARD, CHECKING):
            kind, rows = importer.parse(read(path), path)
            acct = db.account_for(self.conn, kind, importer.last_four(path))
            db.add_transactions(self.conn, acct, rows)

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_reimport_skips_everything(self):
        kind, rows = importer.parse(read(CARD), CARD)
        acct = db.account_for(self.conn, kind, "4321")
        self.assertEqual(db.add_transactions(self.conn, acct, rows), (0, 8))

    def test_october_totals_ignore_transfers(self):
        start, end, label = db.period("month", datetime.date(2026, 10, 15))
        self.assertEqual(label, "October 2026")
        t = db.totals(self.conn, start, end)
        # 64.18 + 5.75*2 + 89.99 - 24.99 refund + 45 Zelle + 2100 rent
        self.assertAlmostEqual(t["spent"], 2285.68)
        self.assertAlmostEqual(t["income"], 2830.00)

    def test_week(self):
        start, end, label = db.period("week", datetime.date(2026, 10, 11))  # a Sunday
        self.assertEqual(start, datetime.date(2026, 10, 5))
        self.assertEqual(label, "Oct 5–11")
        self.assertAlmostEqual(db.totals(self.conn, start, end)["spent"], 64.18 + 11.5 + 89.99 + 45)

    def test_step_months_across_year(self):
        self.assertEqual(db.step("month", datetime.date(2026, 1, 31), -1), datetime.date(2025, 12, 1))

    def test_rule_recategorizes_past_and_future(self):
        tx = next(t for t in db.transactions(self.conn, datetime.date(2026, 10, 1), datetime.date(2026, 11, 1))
                  if t["description"].startswith("GREENLEAF"))
        others = db.update_transaction(self.conn, tx["id"], "Rent", "spend", "GREENLEAF RENT")
        self.assertEqual(others, 0)
        cats = {r["cat"]: r["spent"] for r in db.by_category(self.conn, datetime.date(2026, 10, 1), datetime.date(2026, 11, 1))}
        self.assertAlmostEqual(cats["Rent"], 2100)
        # a later import of a new rent payment picks the rule up
        acct = db.account_for(self.conn, "checking", "8765")
        db.add_transactions(self.conn, acct, [{
            "date": "2026-11-01", "description": "GREENLEAF RENT PAYMENT PPD ID: 1", "amount": -2100.0,
            "chase_category": "", "chase_type": "ACH_DEBIT", "kind": "spend", "fingerprint": "x"}])
        cats = {r["cat"] for r in db.by_category(self.conn, datetime.date(2026, 11, 1), datetime.date(2026, 12, 1))}
        self.assertEqual(cats, {"Rent"})


class ChatToolTest(DbTest):
    """The chat's tools, run directly: no model involved."""

    def run_tool(self, name, **data):
        import chat
        return chat.run_tool(self.conn, {"name": name, "input": data, "id": "t"})

    def test_search_and_spending(self):
        out, changed = self.run_tool("search_transactions", text="boxwave", start="", end="",
                                     category="", kind="")
        self.assertFalse(changed)
        self.assertTrue(out.startswith("2 matches"))
        out, _ = self.run_tool("spending", start="2026-10-01", end="2026-10-31")
        self.assertIn("spent $2,285.68", out)
        self.assertIn("Groceries: $64.18", out)
        self.assertIn("end not before start", self.run_tool("spending", start="2026-10-31", end="2026-10-01")[0])

    def test_rule_with_only_a_kind_keeps_categories(self):
        out, changed = self.run_tool("add_rule", pattern="BOXWAVE MKTPL", category="", kind="transfer")
        self.assertTrue(changed)
        self.assertIn("2 past transactions changed", out)
        rows, _ = db.search(self.conn, "BOXWAVE")
        self.assertEqual({(r["cat"], r["kind"]) for r in rows}, {("Shopping", "transfer")})
        # and the rules page can show a rule that has no category
        import chat
        self.assertIn("“BOXWAVE MKTPL” → ignored (transfer)", chat._rules_text(self.conn))
        # future imports follow it
        acct = db.account_for(self.conn, "card", "4321")
        db.add_transactions(self.conn, acct, [{
            "date": "2026-11-02", "description": "BOXWAVE MKTPL*NEW", "amount": -10.0,
            "chase_category": "Shopping", "chase_type": "Sale", "kind": "spend", "fingerprint": "n"}])
        self.assertEqual(db.search(self.conn, "MKTPL*NEW")[0][0]["kind"], "transfer")

    def test_remove_rule_and_guards(self):
        self.run_tool("add_rule", pattern="FUELSTOP", category="Automotive", kind="")
        rid = db.rules(self.conn)[0]["id"]
        self.assertIn("removed", self.run_tool("remove_rule", rule_id=rid)[0])
        self.assertIn("no such rule_id", self.run_tool("remove_rule", rule_id=rid)[0])
        self.assertIn("too short", self.run_tool("add_rule", pattern="a", category="X", kind="")[0])
        self.assertIn("nothing to do", self.run_tool("add_rule", pattern="FUELSTOP", category="", kind="")[0])

    def test_update_specific_transactions(self):
        tj = db.search(self.conn, "HARVEST LANE")[0][0]
        out, changed = self.run_tool("update_transactions", ids=[tj["id"], 9999], category="Gifts & Donations", kind="")
        self.assertEqual((out, changed), ("1 transaction changed", True))
        self.assertEqual(db.get_transaction(self.conn, tj["id"])["cat"], "Gifts & Donations")
        self.assertIn("search first", self.run_tool("update_transactions", ids=[9999], category="X", kind="")[0])

    def test_ask_runs_tools_then_answers(self):
        """A scripted model: it adds a rule, then says so."""
        import ai
        import chat
        rounds = [
            ("", [{"name": "add_rule", "id": "c1",
                   "input": {"pattern": "DRIFTWOOD", "category": "Coffee", "kind": ""}}]),
            ("Done: Driftwood Coffee is now Coffee (2 changed).", []),
        ]
        seen = []

        def fake_stream(system, messages, tools=None, **kw):
            seen.append(list(messages))
            text, calls = rounds.pop(0)
            if text:
                yield ("text", text)
            yield ("done", (text, calls, [{"type": "text", "text": text or "."}]))

        old = (ai.available, ai.chat_stream)
        ai.available, ai.chat_stream = (lambda: True), fake_stream
        try:
            db.add_message(self.conn, "user", "earlier")      # an unanswered turn
            db.add_message(self.conn, "user", "file driftwood as coffee")
            events = list(chat.ask_events(self.conn, "file driftwood as coffee"))
        finally:
            ai.available, ai.chat_stream = old
        self.assertEqual(events[-1], ("done", ("Done: Driftwood Coffee is now Coffee (2 changed).", 1)))
        self.assertIn(("status", "saving that…"), events)
        first = seen[0]
        self.assertEqual([m["role"] for m in first], ["user"])  # earlier turn folded in
        self.assertIn("earlier", first[0]["content"][1]["text"])
        self.assertIn("RULES:", first[0]["content"][0]["text"])
        self.assertEqual(db.search(self.conn, "DRIFTWOOD")[0][0]["cat"], "Coffee")
        self.assertIn("Coffee", db.categories_in_use(self.conn))


def monarch_tx(id, date, amount, merchant, cat_id, account="a1", name="Rewards Card", **kw):
    return {"id": id, "date": date, "amount": amount, "merchant": {"name": merchant},
            "plaidName": merchant.upper(), "category": {"id": cat_id, "name": CATS[cat_id][0]},
            "account": {"id": account, "displayName": name}, "pending": False,
            "hideFromReports": False, **kw}


CATS = {"c1": ("Groceries", "spend"), "c2": ("Paychecks", "income"),
        "c3": ("Credit Card Payment", "transfer"), "c4": ("Taxes", "spend")}


class MonarchSyncTest(unittest.TestCase):
    def setUp(self):
        import monarch_sync
        self.ms = monarch_sync
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(os.path.join(self.tmp.name, "m.db"))
        self.upstream = [
            monarch_tx("1", "2026-10-05", -50.0, "Corner Grocer", "c1"),
            monarch_tx("2", "2026-10-06", 2800.0, "Acme Payroll", "c2"),
            monarch_tx("3", "2026-10-07", -1250.0, "Chase Payment", "c3"),
            monarch_tx("4", "2026-10-08", -20.0, "Venmo", "c1", hideFromReports=True),
        ]
        kinds = {k: v[1] for k, v in CATS.items()}

        async def fake_fetch(days):
            return "2026-09-01", "2026-10-11", [self.ms.to_row(t, kinds) for t in self.upstream]
        self.ms._fetch = fake_fetch

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def oct(self):
        return db.totals(self.conn, datetime.date(2026, 10, 1), datetime.date(2026, 11, 1))

    def test_first_sync(self):
        s = self.ms.sync(conn=self.conn)
        self.assertEqual((s["added"], s["updated"], s["removed"]), (4, 0, 0))
        # transfer and hidden-from-reports rows don't count
        self.assertEqual(self.oct(), {"spent": 50.0, "income": 2800.0, "n": 1})
        self.assertEqual([a["name"] for a in db.accounts(self.conn)], ["Rewards Card"])

    def test_resync_updates_removes_and_keeps_edits(self):
        self.ms.sync(conn=self.conn)
        tx = next(t for t in db.transactions(self.conn, datetime.date(2026, 10, 1), datetime.date(2026, 11, 1))
                  if t["description"] == "Corner Grocer")
        db.update_transaction(self.conn, tx["id"], "Home", "spend")
        self.upstream[0]["amount"] = -55.0                    # amount corrected upstream
        self.upstream[0]["category"] = {"id": "c2", "name": "Paychecks"}  # recategorized upstream
        del self.upstream[1]                                  # deleted upstream
        s = self.ms.sync(conn=self.conn)
        self.assertEqual((s["added"], s["updated"], s["removed"]), (0, 1, 1))
        t = db.get_transaction(self.conn, tx["id"])
        self.assertEqual((t["amount"], t["kind"], t["cat"]), (-55.0, "spend", "Home"))
        self.assertEqual(self.oct()["income"], 0)


class LeftOutTest(unittest.TestCase):
    def test_taxes_count_toward_nothing(self):
        import monarch_sync
        kinds = {k: v[1] for k, v in CATS.items()}
        row = monarch_sync.to_row(monarch_tx("1", "2026-09-12", -1000.0, "IRS", "c4"), kinds)
        self.assertEqual(row["kind"], "transfer")


class TwinAccountTest(unittest.TestCase):
    def rows(self, txs):
        import monarch_sync
        kinds = {k: v[1] for k, v in CATS.items()}
        return monarch_sync.drop_twin_accounts([monarch_sync.to_row(t, kinds) for t in txs])

    def test_same_account_linked_twice_counts_once(self):
        rows = self.rows([
            monarch_tx("1", "2026-10-05", -50.0, "Corner Grocer", "c1", account="a1", name="Checking"),
            monarch_tx("2", "2026-10-06", -9.0, "RideHop", "c1", account="a1", name="Checking"),
            monarch_tx("3", "2026-10-05", -50.0, "Corner Grocer", "c1", account="a2", name="Checking"),
            monarch_tx("4", "2026-10-06", -9.0, "RideHop", "c1", account="a2", name="Checking"),
        ])
        self.assertEqual([r["fingerprint"] for r in rows], ["monarch:1", "monarch:2"])

    def test_different_accounts_with_one_name_both_kept(self):
        rows = self.rows([
            monarch_tx("1", "2026-10-05", -50.0, "Corner Grocer", "c1", account="a1", name="Cash Management"),
            monarch_tx("2", "2026-10-06", 75.0, "Dividend", "c2", account="a2", name="Cash Management"),
        ])
        self.assertEqual(len(rows), 2)


class OnePasswordTest(unittest.TestCase):
    def test_credentials_read_from_item(self):
        import json
        import monarch_sync
        item = {"fields": [{"id": "username", "purpose": "USERNAME", "value": "me@example.com"},
                           {"id": "password", "purpose": "PASSWORD", "value": "pw"},
                           {"id": "totp", "type": "OTP", "value": "otpauth://..."}]}
        calls = []

        def fake_op(*args):
            calls.append(args)
            return "123456" if "--otp" in args else json.dumps(item)
        real, monarch_sync._op = monarch_sync._op, fake_op
        try:
            self.assertEqual(monarch_sync._credentials(), ("me@example.com", "pw", "123456"))
            item["fields"].pop()
            self.assertEqual(monarch_sync._credentials()[2], None)
        finally:
            monarch_sync._op = real
        self.assertIn("Private", calls[0])


class AlertsTest(unittest.TestCase):
    """Odd-charge and maybe-split flags, and the Telegram message."""

    def setUp(self):
        import alerts
        self.alerts = alerts
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(os.path.join(self.tmp.name, "a.db"))
        self.acct = db.account_for(self.conn, "monarch", "x", "Rewards")
        self.n = 0
        # a year of ordinary history, so "new place" and "usual" mean something
        for m in range(1, 10):
            self.add(f"2026-{m:02d}-03", -40.0, "Corner Grocer", "Groceries")
            self.add(f"2026-{m:02d}-10", -12.0, "Driftwood Coffee", "Coffee Shops")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add(self, date, amount, desc, cat, kind="spend", pending=0):
        self.n += 1
        db.upsert_synced(self.conn, self.acct, [{
            "date": date, "description": desc, "amount": amount, "chase_category": cat,
            "chase_type": "", "kind": kind, "fingerprint": f"f{self.n}", "pending": pending}],
            "2000-01-01", "1999-01-01")  # an empty window: remove nothing

    def flagged(self):
        self.alerts.scan(self.conn, datetime.date(2026, 10, 13))
        return {(f["description"], f["type"]): f for f in self.alerts.flags(self.conn)}

    def test_what_gets_flagged(self):
        self.add("2026-10-10", -612.40, "Larkspur Bistro", "Restaurants & Bars")
        self.add("2026-10-05", -214.37, "Skylark Air", "Travel & Vacation")
        self.add("2026-10-05", -214.37, "Skylark Air", "Travel & Vacation")
        self.add("2026-10-06", -300.0, "Corner Grocer", "Groceries")          # 7.5x usual
        self.add("2026-10-07", -900.0, "Oak & Ash Furniture", "Furniture")          # new and big
        self.add("2026-10-08", -80.0, "Brightside Cleaning", "Home")
        self.add("2026-10-09", -80.0, "Brightside Cleaning", "Home")                  # twice in a row
        self.add("2026-10-08", -35.0, "Card Issuer", "Financial Fees")
        self.add("2026-10-08", -15.0, "Driftwood Coffee", "Coffee Shops")    # "Coffee" isn't a fee
        self.add("2026-10-11", -400.0, "Juniper Kitchen", "Restaurants & Bars", pending=1)
        self.add("2026-10-12", 150.0, "Venmo", "Transfer", kind="transfer")
        f = self.flagged()
        self.assertEqual(set(f), {("Larkspur Bistro", "split"), ("Skylark Air", "split"),
                                  ("Corner Grocer", "odd"), ("Oak & Ash Furniture", "odd"), ("Brightside Cleaning", "odd"),
                                  ("Card Issuer", "odd")})
        self.assertIn("2 charges", f[("Skylark Air", "split")]["reason"])
        self.assertIn("Venmo", f[("Larkspur Bistro", "split")]["paid"])
        self.assertIn("charged twice", f[("Brightside Cleaning", "odd")]["reason"])

    def test_answers_stick_and_telegram_sends_once(self):
        self.add("2026-10-10", -612.40, "Larkspur Bistro", "Restaurants & Bars")
        sent = []
        self.alerts.run(self.conn, send=sent.append, today=datetime.date(2026, 10, 13))
        self.assertEqual(len(sent), 1)
        self.assertIn("1 possible split", sent[0])       # the first run is a summary
        self.add("2026-10-12", -900.0, "Oak & Ash Furniture", "Furniture")
        self.alerts.run(self.conn, send=sent.append, today=datetime.date(2026, 10, 13))
        self.assertIn("Oak & Ash Furniture $900.00", sent[1])
        self.assertNotIn("Larkspur Bistro", sent[1])
        self.assertIsNone(self.alerts.run(self.conn, send=sent.append, today=datetime.date(2026, 10, 13)))
        self.assertEqual(len(sent), 2)
        split = next(x for x in self.alerts.flags(self.conn) if x["type"] == "split")
        self.assertFalse(self.alerts.answer(self.conn, split["flag_id"], "fine"))
        self.assertTrue(self.alerts.answer(self.conn, split["flag_id"], "requested"))
        self.alerts.scan(self.conn, datetime.date(2026, 10, 13))
        self.assertEqual(self.alerts.open_count(self.conn), 1)

    def test_never_split_place(self):
        self.add("2026-10-10", -243.60, "Hollow Oak Winery", "Restaurants & Bars")
        self.add("2026-10-11", -243.60, "Hollow Oak Winery", "Restaurants & Bars")
        self.add("2026-10-10", -612.40, "Larkspur Bistro", "Restaurants & Bars")
        self.flagged()
        self.assertEqual(self.alerts.add_never_split(self.conn, "  hollow oak "), 2)
        self.add("2026-10-12", -260.0, "HOLLOW OAK WINERY #2", "Food & Drink")
        f = self.flagged()
        self.assertNotIn(("HOLLOW OAK WINERY #2", "split"), f)
        self.assertNotIn(("Hollow Oak Winery", "split"), f)
        self.assertIn(("Hollow Oak Winery", "odd"), f)      # a double charge still shows
        self.assertIn(("Larkspur Bistro", "split"), f)             # other places still ask
        self.alerts.add_never_split(self.conn, "hollow oak")  # twice is harmless
        self.assertEqual(self.alerts.never_split(self.conn), ["hollow oak"])
        with self.assertRaises(ValueError):
            self.alerts.add_never_split(self.conn, "  ")

    def test_flag_goes_when_transaction_does(self):
        self.add("2026-10-10", -612.40, "Larkspur Bistro", "Restaurants & Bars")
        self.flagged()
        self.conn.execute("DELETE FROM transactions WHERE description = 'Larkspur Bistro'")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM flags").fetchone()[0], 0)


class MonthlyTest(unittest.TestCase):
    """Month totals with and without home projects, and this month's run rate."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.conn = db.connect(os.path.join(self.tmp.name, "m.db"))
        acct = db.account_for(self.conn, "monarch", "x", "Card")
        rows = [("2026-09-05", -300.0, "Corner Grocer", "Groceries"),
                ("2026-09-20", -5000.0, "Lakeside Builders", "Services"),
                ("2026-10-02", -100.0, "Corner Grocer", "Groceries"),
                ("2026-10-08", -1000.0, "Lakeside Builders", "Services"),
                ("2026-10-09", 50.0, "Corner Grocer", "Groceries")]  # a refund
        db.upsert_synced(self.conn, acct, [
            {"date": d, "description": desc, "amount": a, "chase_category": c, "chase_type": "",
             "kind": "spend", "fingerprint": f"m{i}", "pending": 0}
            for i, (d, a, desc, c) in enumerate(rows)], "2000-01-01", "1999-01-01")
        db.add_rule(self.conn, "Lakeside Builders", "Home Projects", "spend")

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def test_with_and_without_projects_and_pace(self):
        today = datetime.date(2026, 10, 10)
        oct_, sep = db.monthly(self.conn, 2, today=today)
        self.assertEqual((sep["spent"], sep["projects"], sep["without"], sep["pace"]),
                         (5300.0, 5000.0, 300.0, None))
        self.assertEqual((oct_["spent"], oct_["projects"], oct_["without"]), (1050.0, 1000.0, 50.0))
        # 10 of October's 31 days gone; the project isn't extrapolated
        self.assertEqual(oct_["pace"], {"spent": 1155.0, "without": 155.0, "days": 10, "of": 31})

    def test_an_earlier_month_has_no_pace(self):
        (sep,) = db.monthly(self.conn, 1, datetime.date(2026, 9, 1), today=datetime.date(2026, 10, 10))
        self.assertEqual(sep["label"], "September 2026")
        self.assertIsNone(sep["pace"])


class AppTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        os.environ["BUDGET_DB"] = os.path.join(self.tmp.name, "app.db")
        # Empty, not unset: app.py's load_dotenv would refill an unset one
        # from a real .env (as on a server that runs the app from this checkout).
        os.environ["BUDGET_PASSWORD"] = ""
        db.DB_PATH = os.environ["BUDGET_DB"]
        import app as app_module
        self.app = app_module
        self.client = app_module.app.test_client()

    def tearDown(self):
        self.tmp.cleanup()

    def test_pages_render_empty_and_after_import(self):
        self.assertIn(b"No transactions yet", self.client.get("/").data)
        self.assertIn(b"Month by month", self.client.get("/months").data)
        with open(CARD, "rb") as a, open(CHECKING, "rb") as b, open(os.path.join(FIX, "not_chase.csv"), "rb") as c:
            r = self.client.post("/import", data={"files": [
                (a, "Chase4321_Activity20261011.CSV"), (b, "Chase8765_Activity20261011.CSV"),
                (c, "not_chase.csv")]}, content_type="multipart/form-data")
        self.assertEqual(r.status_code, 200)
        self.assertIn(b"8 new", r.data)
        self.assertIn(b"doesn&#39;t look like a Chase download", r.data)
        for url in ("/?view=month&d=2026-10-11", "/?view=week&d=2026-10-11",
                    "/transactions?view=month&d=2026-10-01&cat=Shopping", "/rules", "/import",
                    "/tx/1", "/check"):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertIn("$2,285.68", self.client.get("/?view=month&d=2026-10-11").get_data(as_text=True))
        self.assertIn("Without home projects", self.client.get("/?view=month&d=2026-10-11").get_data(as_text=True))
        r = self.client.post("/tx/1", data={"kind": "spend", "category": "Groceries",
                                            "remember": "1", "pattern": "HARVEST LANE", "back": "/"})
        self.assertEqual(r.status_code, 302)
        self.assertIn(b"HARVEST LANE", self.client.get("/rules").data)

    def test_chat_page_and_ask_without_a_key(self):
        os.environ.pop("ANTHROPIC_API_KEY", None)
        self.assertIn(b"The chat is off", self.client.get("/chat").data)
        r = self.client.post("/chat/ask-stream", data={"q": "hello"})
        self.assertIn(b'"noai": true', r.data)
        self.assertIn(b"hello", self.client.get("/chat").data)
        self.client.post("/chat/clear")
        self.assertNotIn(b"hello", self.client.get("/chat").data)

    def test_suggest_pattern(self):
        self.assertEqual(self.app.suggest_pattern("HARVEST LANE MARKET #552"), "HARVEST LANE MARKET")
        self.assertEqual(self.app.suggest_pattern("FUELSTOP 57444"), "FUELSTOP")


if __name__ == "__main__":
    unittest.main()
