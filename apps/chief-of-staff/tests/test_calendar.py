"""Calendar tab and writing to the shared calendar: python3 -m unittest tests.test_calendar

iCloud is replaced by FakeICloud, which records what would have been sent."""
import contextlib
import datetime
import io
import os
import sys
import tempfile
import unittest

os.environ.setdefault("LIFE_DB", os.path.join(tempfile.mkdtemp(), "life.db"))
os.environ.setdefault("SOCIAL_NOTES", os.path.join(tempfile.mkdtemp(), "social.md"))
os.environ["ICLOUD_APP_PASSWORD"] = ""
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import cal  # noqa: E402
import calview  # noqa: E402
import db  # noqa: E402
import social  # noqa: E402

DAY = (datetime.date.today() + datetime.timedelta(days=5)).isoformat()


class FakeICloud:
    """Stands in for cal's three writes and the collection lookup."""
    def __init__(self):
        self.created, self.updated, self.deleted = [], [], []

    def install(self, test):
        originals = {n: getattr(cal, n) for n in
                     ("create_event", "update_event", "delete_event", "calendar_url")}
        cal.create_event = self.create
        cal.update_event = self.update
        cal.delete_event = self.delete
        cal.calendar_url = lambda name, cache=None: "https://cal.test/home/shared/"
        test.addCleanup(lambda: [setattr(cal, n, f) for n, f in originals.items()])

    def create(self, url, title, **kw):
        uid = f"uid{len(self.created) + 1}"
        self.created.append((title, kw))
        return uid, f"{url}{uid}.ics", '"etag1"'

    def update(self, href, **changes):
        self.updated.append((href, changes))
        return '"etag2"'

    def delete(self, href, etag=None):
        self.deleted.append((href, etag))


class WritingTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        self.conn = db.init()
        self.icloud = FakeICloud()
        self.icloud.install(self)

    def tearDown(self):
        self.conn.close()

    def test_add_edit_delete(self):
        when = social.when_fields(DAY, "19:00", DAY, "21:00")
        event_id = social.add_to_calendar(self.conn, "Dinner at Juniper", when,
                                          place="Juniper", who="sam", social=True)
        row = db.get_social(self.conn, event_id)
        self.assertEqual((row["source"], row["cal_href"], row["who"], row["social"]),
                         ("calendar", "https://cal.test/home/shared/uid1.ics", "sam", 1))
        self.assertEqual(self.icloud.created[0][1]["start_time"], "19:00")
        moved = social.when_fields(DAY, "20:00", DAY, "22:00")
        self.assertTrue(social.edit_on_calendar(self.conn, row, title="Dinner at Juniper",
                                                place="Juniper", when=moved))
        href, changes = self.icloud.updated[0]
        self.assertEqual(set(changes), {"when"})                 # only what changed
        row = db.get_social(self.conn, event_id)
        self.assertEqual((row["start_time"], row["cal_etag"]), ("20:00", '"etag2"'))
        self.assertFalse(social.edit_on_calendar(self.conn, row, title=row["title"]))
        social.delete_from_calendar(self.conn, row)
        self.assertEqual(self.icloud.deleted, [(href, '"etag2"')])
        self.assertIsNone(db.get_social(self.conn, event_id))

    def test_repeating_events_are_left_to_the_phone(self):
        event_id = db.add_social(self.conn, source="calendar", cal_key="r@x", title="Yoga",
                                 start_date=DAY, repeats=1, cal_href="https://x/r.ics")
        with self.assertRaises(RuntimeError):
            social.edit_on_calendar(self.conn, db.get_social(self.conn, event_id), title="Pilates")
        self.assertEqual(self.icloud.updated, [])

    def test_push_keeps_the_email_details(self):
        event_id = db.add_social(self.conn, source="email", title="The Lanterns",
                                 start_date=DAY, start_time="20:00", end_date=DAY,
                                 confirmation="TM9", details="2 tickets")
        row = db.get_social(self.conn, event_id)
        social.add_to_calendar(self.conn, row["title"], social.when_fields(DAY, "20:00"), row=row)
        row = db.get_social(self.conn, event_id)
        self.assertEqual((row["source"], row["confirmation"], row["cal_key"]),
                         ("calendar", "TM9", "uid1"))
        self.assertEqual(len(db.list_social(self.conn)), 1)

    def run_cos(self, *argv):
        import cos
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            cos.main(list(argv))
        return out.getvalue()

    def test_cos_cal_add_set_drop(self):
        self.conn.close()
        self.assertIn("Added #1", self.run_cos("cal-add", DAY, "Dinner", "with", "Dana",
                                               "--time", "19:00", "--end-time", "21:00",
                                               "--who", "sam"))
        self.run_cos("cal-set", "1", "--time", "20:00")
        when = self.icloud.updated[0][1]["when"]
        self.assertEqual((when["start_time"], when["end_time"]), ("20:00", "22:00"))  # kept 2h
        self.run_cos("cal-add", DAY, "Tahoe", "--all-day", "--end",
                     (datetime.date.fromisoformat(DAY) + datetime.timedelta(days=2)).isoformat())
        self.assertIsNone(self.icloud.created[1][1]["start_time"])
        self.run_cos("cal-drop", "1")
        self.assertEqual(len(self.icloud.deleted), 1)
        self.conn = db.connect()

    def test_one_digit_hours_and_am_pm(self):
        """'9:38' used to crash cal-set (ISO times need two-digit hours)."""
        self.conn.close()
        self.run_cos("cal-add", DAY, "Golf", "--time", "7am", "--end-time", "9:30")
        self.assertEqual((self.icloud.created[0][1]["start_time"],
                          self.icloud.created[0][1]["end_time"]), ("07:00", "09:30"))
        self.run_cos("cal-set", "1", "--time", "9:38")
        when = self.icloud.updated[0][1]["when"]
        self.assertEqual((when["start_time"], when["end_time"]), ("09:38", "12:08"))
        self.run_cos("cal-set", "1", "--time", "6:15pm")
        self.assertEqual(self.icloud.updated[1][1]["when"]["start_time"], "18:15")
        self.conn = db.connect()

    def test_clock_parser(self):
        import cos
        for text, want in (("9:38", "09:38"), ("09:38", "09:38"), ("7pm", "19:00"),
                           ("12am", "00:00"), ("12:30pm", "12:30"), ("7:05 p.m.", "19:05"),
                           ("21:30", "21:30"), ("1500", "15:00"), ("9:38:00", "09:38")):
            self.assertEqual(cos._clock(text), want, text)
        for bad in ("25:00", "9", "13pm", "noonish", "0pm"):
            with self.assertRaises(SystemExit):
                cos._clock(bad)

    def test_rows_with_one_digit_hours_still_move(self):
        """A time stored as '9:00' (e.g. read from an email by the model) must
        not crash a later move."""
        import social
        row = {"start_date": DAY, "start_time": "9:00", "end_date": DAY, "end_time": "10:30"}
        when = social.moved_when(row, time="11:00")
        self.assertEqual((when["start_time"], when["end_time"]), ("11:00", "12:30"))
        self.assertEqual(social.when_fields(DAY, "7:05", None, "8:00")["start_time"], "07:05")
        self.assertEqual(social.pad_clock("09:38:00"), "09:38")
        self.assertIsNone(social.pad_clock(None))


class IcsTest(unittest.TestCase):
    """cal.update_event against a canned iCloud response."""

    def test_edit_keeps_alarms_bumps_sequence_and_sends_if_match(self):
        stored = ("BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:abc\r\n"
                  "DTSTART;TZID=America/Los_Angeles:20261024T183000\r\n"
                  "DTEND;TZID=America/Los_Angeles:20261024T203000\r\nSUMMARY:Dinner\r\n"
                  "SEQUENCE:2\r\nX-APPLE-TRAVEL-ADVISORY-BEHAVIOR:AUTOMATIC\r\n"
                  "BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT1H\r\nDESCRIPTION:Reminder\r\n"
                  "END:VALARM\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n")
        sent = []

        def fake_send(url, method, body=None, headers=None):
            sent.append((method, body, headers))
            if method == "GET":
                return 200, {"ETag": '"v1"'}, stored
            return 204, {"ETag": '"v2"'}, ""
        orig, cal._send = cal._send, fake_send
        try:
            etag = cal.update_event("https://x/abc.ics", title="Dinner at Nightjar, SF",
                                    when={"start_date": "2026-10-24",
                                                  "start_time": "19:00",
                                                  "end_date": "2026-10-24",
                                                  "end_time": "21:00"})
        finally:
            cal._send = orig
        method, body, headers = sent[1]
        self.assertEqual((method, headers["If-Match"], etag), ("PUT", '"v1"', '"v2"'))
        self.assertIn("SUMMARY:Dinner at Nightjar\\, SF", body)
        self.assertIn("DTSTART:20261025T020000Z", body)           # 7pm PDT
        self.assertNotIn("TZID", body)
        self.assertIn("SEQUENCE:3", body)
        self.assertIn("X-APPLE-TRAVEL-ADVISORY-BEHAVIOR:AUTOMATIC", body)
        self.assertIn("BEGIN:VALARM\r\nACTION:DISPLAY\r\nTRIGGER:-PT1H", body)
        self.assertLess(body.index("SEQUENCE:3"), body.index("BEGIN:VALARM"))

    def test_repeating_event_refused(self):
        orig, cal._send = cal._send, lambda *a, **k: (
            200, {}, "BEGIN:VEVENT\r\nRRULE:FREQ=WEEKLY\r\nEND:VEVENT\r\n")
        try:
            with self.assertRaises(RuntimeError):
                cal.update_event("https://x/r.ics", title="x")
        finally:
            cal._send = orig

    def test_long_lines_fold(self):
        line = "LOCATION:" + "Saffron Table, 88 Pine St, San Francisco " * 3
        folded = cal._fold(line)
        self.assertTrue(all(len(p.encode()) <= 75 for p in folded.split("\r\n")))
        self.assertEqual(folded.replace("\r\n ", ""), line)

    def test_all_day_and_default_hour(self):
        self.assertEqual(cal.time_lines("2026-12-18", None, "2026-12-20"),
                         ["DTSTART;VALUE=DATE:20261218", "DTEND;VALUE=DATE:20261221"])
        self.assertEqual(cal.time_lines("2026-12-18", "23:30"),
                         ["DTSTART:20261219T073000Z", "DTEND:20261219T083000Z"])


class MonthGridTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        self.conn = db.init()

    def tearDown(self):
        self.conn.close()

    def test_multi_day_events_are_bars_across_the_days(self):
        add = lambda title, start, end, **kw: db.add_social(           # noqa: E731
            self.conn, source="calendar", cal_key=title, title=title,
            start_date=start, end_date=end, **kw)
        add("JONAH & MAYA WEDDING WEEKEND", "2026-10-30", "2026-11-01")   # Fri-Sun
        add("Theo here", "2026-10-07", "2026-10-10")
        add("Tahoe", "2026-10-09", "2026-10-11")                       # overlaps Theo
        add("Dinner", "2026-10-09", "2026-10-09", start_time="19:00")
        m = calview.month(self.conn, 2026, 10, datetime.date(2026, 10, 19))
        week = m["weeks"][1]                                            # Oct 4-10
        bars = {b["event"]["title"]: b for b in week["bars"]}
        self.assertEqual((bars["Theo here"]["col"], bars["Theo here"]["span"]), (4, 4))
        self.assertEqual((bars["Tahoe"]["col"], bars["Tahoe"]["span"], bars["Tahoe"]["cont_right"]),
                         (6, 2, True))
        self.assertNotEqual(bars["Theo here"]["lane"], bars["Tahoe"]["lane"])
        self.assertEqual(week["lanes"], 2)
        friday = week["days"][5]
        self.assertEqual([e["title"] for e in friday["events"]], ["Dinner"])   # no repeats
        nextweek = m["weeks"][2]
        self.assertTrue(nextweek["bars"][0]["cont_left"])               # Tahoe carries on Sun
        wedding = m["weeks"][4]["bars"][0]
        self.assertEqual((wedding["col"], wedding["span"], wedding["cont_right"]), (6, 2, True))
        self.assertEqual(len(m["weeks"]), 5)
        friday_events = calview.month(self.conn, 2026, 10, datetime.date(2026, 10, 19),
                                      datetime.date(2026, 10, 9))["day_events"]
        self.assertEqual(len(friday_events), 3)                         # the day list has all


class WeeksViewTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        self.conn = db.init()

    def tearDown(self):
        self.conn.close()

    def test_default_is_this_week_and_the_next_three(self):
        today = datetime.date(2026, 10, 19)                        # a Monday
        db.add_social(self.conn, source="calendar", cal_key="a", title="Old",
                      start_date="2026-10-02", end_date="2026-10-02")
        db.add_social(self.conn, source="calendar", cal_key="b", title="Big Game",
                      start_date="2026-11-14", end_date="2026-11-14")
        m = calview.weeks(self.conn, today, today, today)
        days = [d for w in m["weeks"] for d in w["days"]]
        self.assertEqual((days[0]["date"], days[-1]["date"]),
                         (datetime.date(2026, 10, 18), datetime.date(2026, 11, 14)))
        self.assertTrue(days[0]["hidden"])                         # Sunday: gone, blank
        self.assertTrue(days[1]["in_month"])
        titles = [e["title"] for d in days for e in d["events"]]
        self.assertEqual(titles, ["Big Game"])
        shown = calview.weeks(self.conn, today, today, today, show_past=True)
        self.assertFalse(shown["weeks"][0]["days"][0]["in_month"])  # unhidden: grey
        self.assertEqual(m["title"], "18 Oct – 14 Nov 2026")
        self.assertEqual(m["next"], {"start": "2026-11-15"})

    def test_a_trip_that_started_yesterday_is_clipped_to_today(self):
        today = datetime.date(2026, 10, 21)                        # Wednesday
        db.add_social(self.conn, source="calendar", cal_key="t", title="Tahoe",
                      start_date="2026-10-19", end_date="2026-10-23")
        bar = calview.weeks(self.conn, today, today, today)["weeks"][0]["bars"][0]
        self.assertEqual((bar["col"], bar["span"], bar["cont_left"]), (4, 3, True))

    def test_start_for_keeps_this_window_unless_the_day_is_outside_it(self):
        today = datetime.date(2026, 10, 19)
        self.assertEqual(calview.start_for(datetime.date(2026, 11, 10), today),
                         datetime.date(2026, 10, 18))
        self.assertEqual(calview.start_for(datetime.date(2026, 12, 24), today),
                         datetime.date(2026, 12, 20))


class CalendarPageTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        db.init().close()
        self.icloud = FakeICloud()
        self.icloud.install(self)
        import app
        app.app.config["TESTING"] = True
        self.client = app.app.test_client()
        with self.client.session_transaction() as s:
            s["in"] = True
        conn = db.connect()
        db.set_kv(conn, "social_synced_at",                     # fresh: no read on view
                  datetime.datetime.now().astimezone().isoformat(timespec="minutes"))

    def test_month_grid_add_edit_and_delete(self):
        r = self.client.post("/calendar/add", data={"title": "Priya's 30something", "start_date": DAY,
                                                    "start_time": "18:30", "end_time": "21:00",
                                                    "who": "both"})
        self.assertIn(f"day={DAY}", r.headers["Location"])
        page = self.client.get(f"/calendar?month={DAY[:7]}&day={DAY}").get_data(as_text=True)
        self.assertIn('class="chip who-', page)
        self.assertIn("Priya&#39;s 30something", page)
        self.assertIn("Delete from calendar", page)
        self.client.post("/calendar/1/save", data={"title": "Priya's 30th", "start_date": DAY,
                                                   "start_time": "19:00", "end_time": "21:00",
                                                   "place": "", "who": "sam"})
        row = db.get_social(db.connect(), 1)
        self.assertEqual((row["title"], row["who"], row["start_time"]), ("Priya's 30th", "sam", "19:00"))
        self.assertEqual(set(self.icloud.updated[0][1]), {"title", "when"})
        self.client.post("/social/1/delete", data={"back": "calendar"})
        self.assertEqual(len(self.icloud.deleted), 1)

    def test_social_add_goes_on_the_calendar_and_push_works(self):
        self.client.post("/social/add", data={"title": "Dinner with Marco", "start_date": DAY,
                                              "start_time": "18:30", "on_calendar": "1"})
        self.assertEqual(db.get_social(db.connect(), 1)["source"], "calendar")
        self.client.post("/social/add", data={"title": "Maybe drinks", "start_date": DAY})
        self.assertEqual(db.get_social(db.connect(), 2)["source"], "hand")
        self.client.post("/social/2/push")
        self.assertEqual(db.get_social(db.connect(), 2)["source"], "calendar")
        self.assertEqual(len(self.icloud.created), 2)

    def test_bad_month_falls_back_to_this_month(self):
        self.assertEqual(self.client.get("/calendar?month=nope").status_code, 200)

    def test_default_page_is_four_weeks_with_a_month_toggle(self):
        page = self.client.get("/calendar").get_data(as_text=True)
        self.assertIn("4 weeks", page)
        self.assertEqual(page.count('class="cal-week" '), 4)
        page = self.client.get(f"/calendar?month={DAY[:7]}").get_data(as_text=True)
        self.assertGreaterEqual(page.count('class="cal-week" '), 4)


if __name__ == "__main__":
    unittest.main()
