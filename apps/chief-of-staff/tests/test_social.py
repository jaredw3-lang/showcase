"""Social tab: python3 -m unittest tests.test_social"""
import datetime
import os
import sys
import tempfile
import unittest

os.environ.setdefault("LIFE_DB", os.path.join(tempfile.mkdtemp(), "life.db"))
os.environ.setdefault("SOCIAL_NOTES", os.path.join(tempfile.mkdtemp(), "social.md"))
os.environ.setdefault("TRAVEL_NOTES", os.path.join(tempfile.mkdtemp(), "travel.md"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
import social  # noqa: E402

TODAY = datetime.date(2026, 10, 19)


def ev(uid, title, starts_at, ends_at=None, location=None, all_day=False):
    return {"uid": f"{uid}@{starts_at}", "base_uid": uid, "repeats": False,
            "calendar": "Family Calendar", "title": title, "starts_at": starts_at,
            "ends_at": ends_at, "all_day": all_day, "location": location}


CALENDAR = [
    ev("a", "Priya's 32nd Birthday", "2026-10-23T18:30", "2026-10-23T21:30",
       "Nightjar\n12 Mission St\nSan Francisco"),
    ev("b", "Allergy appointment", "2026-10-24T17:00", "2026-10-24T18:00"),
    ev("c", "Alex dinner with Marco", "2026-10-21T19:00"),
    ev("d", "JONAH & MAYA WEDDING WEEKEND", "2026-10-30", "2026-11-02", all_day=True),
    ev("e", "Reservation at Juniper for 2", "2026-11-06T19:30", None,
       "410 Valencia Street, San Francisco"),
]


def fake_sort(entries):
    out = {}
    for e in entries:
        t = e["title"].lower()
        who = "alex" if t.startswith("alex") else "both"
        out[e["id"]] = ("appointment" not in t, who)
    return out


def plan(**kw):
    p = {"action": "new", "title": "Dinner at Juniper", "who": "both", "invited": False,
         "place": "Juniper, 410 Valencia St", "start_date": "2026-11-06",
         "start_time": "19:30", "end_date": None, "end_time": None,
         "confirmation": "R123", "details": "Party of 2"}
    p.update(kw)
    return p


class SocialTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        self.conn = db.init()

    def tearDown(self):
        self.conn.close()

    def sync(self, events=CALENDAR, sort=fake_sort):
        return social.sync_calendar(self.conn, TODAY, fetch_fn=lambda: events, sort_fn=sort)

    def row(self, title):
        return next(r for r in db.list_social(self.conn) if r["title"] == title)

    def test_filter_keeps_reservations_and_tickets_only(self):
        keep = [("Resy Reservations <noreply@resy.com>", "Your reservation at Saffron Table is confirmed"),
                ("OpenTable <member_services@opentable.com>", "Your reservation confirmation for Harborview Grill Monterey"),
                ("StubHub <noreply@stubhub.com>", "Thanks for your order - Order #100200300"),
                ("\"SeatGeek\" <transactions@seatgeek.com>", "You accepted 2 tickets from Jordan Reyes!"),
                ("\"Ticketmaster\" <customer_support@email.ticketmaster.com>", "Morgan has transferred you ticket(s) for The Lanterns"),
                ("tickets@cityarena.example", "City Arena Ticket Confirmation")]
        drop = [("\"Chris @ StubHub\" <events@mail.stubhub.com>", "Your event lineup: Athletics at San Francisco Giants"),
                ("\"Chris @ StubHub\" <events@mail.stubhub.com>", "Electric Christmas tickets are live"),
                ("OpenTable Member Services <no-reply@opentable.com>", "Confirm It's You"),
                ("\"Equifax\" <info@e.equifax.com>", "You're Invited ✉️"),
                ("Noodle Bar <no-reply@toasttab.com>", "Tell us how we did! Receipt for Order #12")]
        for sender, subject in keep:
            self.assertTrue(social.looks_like_social(sender, subject), subject)
        for sender, subject in drop:
            self.assertFalse(social.looks_like_social(sender, subject), subject)

    def test_calendar_sync_sorts_social_and_whose(self):
        self.assertEqual(self.sync()["added"], 5)
        self.assertEqual(self.row("Allergy appointment")["social"], 0)
        self.assertEqual(self.row("Alex dinner with Marco")["who"], "alex")
        wedding = self.row("JONAH & MAYA WEDDING WEEKEND")
        self.assertEqual((wedding["start_date"], wedding["end_date"]), ("2026-10-30", "2026-11-01"))
        groups, hidden = social.upcoming(self.conn, TODAY)
        self.assertEqual([h for h, _ in groups], ["This week", "Next week", "November"])
        self.assertEqual([r["title"] for r in hidden], ["Allergy appointment"])
        self.assertEqual(social.when_line(self.row("Priya's 32nd Birthday")),
                         "Fri 23 Oct, 6:30pm – 9:30pm")
        self.assertEqual(social.cells(self.row("Priya's 32nd Birthday")),
                         {"date": "23 Oct", "day": "Fri", "time": "6:30pm"})
        self.assertEqual(social.cells(self.row("JONAH & MAYA WEDDING WEEKEND"))["time"], "→ 1 Nov")

    def test_moves_and_deletes_follow_the_calendar_but_hand_choices_stick(self):
        self.sync()
        nicole = self.row("Priya's 32nd Birthday")
        db.update_social(self.conn, nicole["id"], who="sam", who_by_hand=1)
        moved = [e for e in CALENDAR if e["base_uid"] not in ("a", "c")]
        moved.append(ev("a", "Priya's 32nd Birthday!", "2026-10-24T19:00"))
        counts = self.sync(moved, sort=lambda entries: {e["id"]: (True, "both") for e in entries})
        self.assertEqual((counts["changed"], counts["removed"]), (1, 1))
        row = db.get_social(self.conn, nicole["id"])
        self.assertEqual((row["start_date"], row["who"]), ("2026-10-24", "sam"))
        self.assertIn("was Fri 23 Oct, 6:30pm", row["change_note"])
        self.assertFalse([r for r in db.list_social(self.conn) if r["title"].startswith("Alex")])

    def test_email_adds_details_to_the_calendar_entry(self):
        self.sync()
        self.assertIsNone(social.apply(self.conn, plan(), source_ref="<m@x>", today=TODAY))
        octavia = self.row("Reservation at Juniper for 2")
        self.assertEqual((octavia["confirmation"], octavia["details"]), ("R123", "Party of 2"))
        self.assertEqual(len(db.list_social(self.conn)), 5)       # merged, not added
        line = social.apply(self.conn, plan(action="cancel"), today=TODAY)
        self.assertIn("Cancelled", line)
        self.assertEqual(self.row("Reservation at Juniper for 2")["status"], "cancelled")
        # The same confirmation email read again doesn't bring it back.
        self.assertIsNone(social.apply(self.conn, plan(), today=TODAY))
        self.assertEqual(self.row("Reservation at Juniper for 2")["status"], "cancelled")

    def test_email_first_then_calendar_entry_absorbs_it(self):
        line = social.apply(self.conn, plan(title="The Lanterns", place="Bill Graham Civic",
                                            start_date="2026-11-12", start_time="20:00",
                                            confirmation="TM9", details="2 tickets"),
                            source_ref="<t@x>", today=TODAY)
        self.assertIn("not on the shared calendar", line)
        self.sync(CALENDAR + [ev("f", "Billy strings (Alex)", "2026-11-12T19:00")])
        rows = [r for r in db.list_social(self.conn) if "illy" in r["title"]]
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["source"], rows[0]["confirmation"], rows[0]["source_ref"]),
                         ("calendar", "TM9", "<t@x>"))

    def test_scan_reads_each_email_once_and_writes_notes(self):
        self.sync()
        calls = []
        mail = [{"id": "<1@x>", "from": "Resy <noreply@resy.com>", "date": "Mon, 19 Oct 2026",
                 "subject": "Your reservation at Saffron Table is confirmed"},
                {"id": "<2@x>", "from": "Equifax <info@e.equifax.com>", "date": "",
                 "subject": "You're Invited"}]

        def extract(m, today):
            calls.append(m["subject"])
            return [plan(title="Dinner at Saffron Table", place="Saffron Table", start_date="2026-11-20",
                         confirmation="S1")]
        kw = dict(fetch_fn=lambda: CALENDAR, sort_fn=fake_sort, extract_fn=extract,
                  search_fn=lambda d: mail, read_fn=lambda mid: {**mail[0], "body": "..."})
        news, problems = social.scan(self.conn, today=TODAY, **kw)
        self.assertEqual((len(news), problems, len(calls)), (1, [], 1))
        social.scan(self.conn, today=TODAY, **kw)
        self.assertEqual(len(calls), 1)
        with open(social.NOTES_PATH) as f:
            notes = f.read()
        self.assertIn("[Alex] Wed 21 Oct, 7:00pm · Alex dinner with Marco", notes)
        self.assertIn("Dinner at Saffron Table", notes)
        self.assertNotIn("Allergy", notes)

    def test_an_empty_read_never_wipes_the_rows(self):
        self.sync()
        with self.assertRaises(RuntimeError):
            self.sync([])
        self.assertEqual(len(db.list_social(self.conn)), 5)

    def test_calendar_failure_still_reads_email(self):
        def broken():
            raise RuntimeError("no network")
        news, problems = social.scan(self.conn, today=TODAY, fetch_fn=broken,
                                     search_fn=lambda d: [], extract_fn=None)
        self.assertEqual(problems, ["calendar: no network"])


class SocialCosTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        db.init().close()

    def run_cos(self, *argv):
        import contextlib
        import io
        import cos
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cos.main(list(argv))
        return out.getvalue()

    def test_add_set_and_drop(self):
        day = (datetime.date.today() + datetime.timedelta(days=3)).isoformat()
        self.assertIn("Added #1", self.run_cos("social-add", day, "Drinks", "with", "Dana",
                                               "--time", "18:00", "--who", "sam"))
        self.assertIn("[Sam]", self.run_cos("social"))
        self.run_cos("social-set", "1", "--who", "both", "--details", "Bar Crudo")
        row = db.get_social(db.connect(), 1)
        self.assertEqual((row["who"], row["details"]), ("both", "Bar Crudo"))
        self.run_cos("social-drop", "1")
        self.assertIsNone(db.get_social(db.connect(), 1))

    def test_calendar_rows_are_dropped_with_cal_drop_not_social_drop(self):
        conn = db.connect()
        db.add_social(conn, source="calendar", cal_key="k", title="Dinner",
                      start_date=(datetime.date.today() + datetime.timedelta(days=2)).isoformat())
        with self.assertRaises(SystemExit):
            self.run_cos("social-drop", "1")
        self.run_cos("social-set", "1", "--hide")
        self.assertEqual(db.get_social(db.connect(), 1)["social"], 0)


class SocialPagesTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        db.init().close()
        import app
        app.app.config["TESTING"] = True
        os.environ.pop("LIFE_PASSWORD", None)
        self.client = app.app.test_client()
        with self.client.session_transaction() as s:
            s["in"] = True

    def test_add_change_whose_hide_and_cancel(self):
        day = (datetime.date.today() + datetime.timedelta(days=20)).isoformat()
        self.client.post("/social/add", data={"title": "Dinner with Marco and Lena",
                                              "start_date": day, "start_time": "18:30"})
        page = self.client.get("/social").get_data(as_text=True)
        self.assertIn("Dinner with Marco and Lena", page)
        self.assertIn("who-both", page)
        self.client.post("/social/1/who", data={"who": "alex"})
        conn = db.connect()
        self.assertEqual(db.get_social(conn, 1)["who"], "alex")
        self.client.post("/social/1/status", data={"status": "cancelled"})
        self.assertEqual(db.get_social(conn, 1)["status"], "cancelled")
        self.client.post("/social/1/counts", data={"social": "0"})
        page = self.client.get("/social").get_data(as_text=True)
        self.assertIn("not counted as social", page)
        self.client.post("/social/1/delete")
        self.assertIsNone(db.get_social(conn, 1))


if __name__ == "__main__":
    unittest.main()
