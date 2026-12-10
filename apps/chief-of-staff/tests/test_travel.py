"""Travel tab: python3 -m unittest tests.test_travel"""
import datetime
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

os.environ.setdefault("LIFE_DB", os.path.join(tempfile.mkdtemp(), "life.db"))
os.environ.setdefault("TRAVEL_NOTES", os.path.join(tempfile.mkdtemp(), "travel.md"))
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import db  # noqa: E402
import travel  # noqa: E402

TODAY = datetime.date(2026, 10, 19)


def booking(**kw):
    b = {"action": "new", "kind": "flight", "direction": "out", "title": "United SFO → ORD",
         "provider": "United", "confirmation": "QXT4LM", "start_date": "2026-10-22",
         "start_time": "07:00", "end_date": "2026-10-22", "end_time": "15:10",
         "place": "SFO → ORD → ORD", "city": "Chicago", "details": "UA 1234, UA 567"}
    b.update(kw)
    return b


HOTEL = dict(kind="stay", direction="none", title="Lakeview Hotel", provider="Lakeview",
             confirmation="SH123", start_date="2026-10-22", start_time="15:00",
             end_date="2026-10-25", end_time="11:00", place="1400 Woodward Ave",
             city="Chicago", details=None)
BACK = dict(direction="back", title="United ORD → SFO", start_date="2026-10-25",
            start_time="17:00", end_date="2026-10-25", end_time="19:30",
            place="ORD → SFO", city="San Francisco")


class TravelTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        self.conn = db.init()

    def tearDown(self):
        self.conn.close()

    def file(self, **kw):
        return travel.apply(self.conn, booking(**kw), source_ref="<m1@x>", today=TODAY)

    def only_trip(self):
        trips = db.list_trips(self.conn)
        self.assertEqual(len(trips), 1)
        return trips[0]

    # -- the filter that decides what is worth a model call

    def test_filter_keeps_bookings_and_drops_the_rest(self):
        keep = [("United Airlines <Receipts@united.com>", "eTicket Itinerary and Receipt for Confirmation QXT4LM"),
                ("Lakeview Hotel Reservations <reservations@lakeviewhotel.example>", "Your Lakeview Hotel Reservation is Confirmed"),
                ("Airbnb <automated@airbnb.com>", "Confirmed: Your February 12 – 16 trip, here’s  your Airbnb receipt"),
                ("American Airlines <no-reply@info.email.aa.com>", "Your trip confirmation (SFO - JFK)"),
                ("The Brick House Hotel <noreply@mews.li>", "Reservation confirmed at The Brick House Hotel. Confirmation number 55021")]
        drop = [("Uber Receipts <noreply@uber.com>", "Your Saturday evening trip with Uber"),
                ("Resy Reservations <noreply@resy.com>", "Your reservation at Saffron Table is confirmed"),
                ("Bayside Golf Course <prophet-cps@prophetservices.com>", "Your booking at Bayside Golf Course"),
                ("Seaside Inn <seasideinn@grfeedback-b.com>", "Did you enjoy your stay at Seaside Inn?"),
                ("Booking.com <email.campaign@sg.booking.com>", "Save 15% or more on stays this Thanksgiving"),
                ("Credit Karma <notifications@creditkarma.com>", "Your score changed, Alex. Check in to see.")]
        for sender, subject in keep:
            self.assertTrue(travel.looks_like_travel(sender, subject), subject)
        for sender, subject in drop:
            self.assertFalse(travel.looks_like_travel(sender, subject), subject)

    # -- filing

    def test_new_flight_starts_a_trip_named_for_the_city(self):
        line = self.file()
        self.assertIn("new trip: Chicago", line)
        trip = self.only_trip()
        self.assertEqual((trip["start_date"], trip["end_date"]), ("2026-10-22", "2026-10-22"))

    def test_hotel_and_flight_home_join_the_same_trip_and_stretch_it(self):
        self.file()
        self.assertIn("to Chicago", self.file(**HOTEL))
        self.assertIn("to Chicago", self.file(**BACK, confirmation="OTHER1"))
        trip = self.only_trip()
        self.assertEqual(trip["end_date"], "2026-10-25")
        self.assertEqual(len(db.trip_items(self.conn, trip["id"])), 3)

    def test_round_trip_on_one_confirmation_is_two_flights_one_trip(self):
        self.file()
        self.file(**BACK)                         # same QXT4LM, other direction
        trip = self.only_trip()
        dirs = sorted(i["direction"] for i in db.trip_items(self.conn, trip["id"]))
        self.assertEqual(dirs, ["back", "out"])

    def test_far_apart_dates_are_separate_trips(self):
        self.file()
        self.file(confirmation="NYC1", title="AA SFO → JFK", city="New York",
                  start_date="2026-11-20", end_date="2026-11-20")
        self.assertEqual([t["name"] for t in db.list_trips(self.conn)], ["Chicago", "New York"])

    def test_same_email_twice_is_quiet(self):
        self.file()
        self.assertIsNone(self.file())
        self.assertIsNone(self.file(details="UA 1234, UA 567 · seat 21C"))   # a detail, not a move
        item = db.trip_items(self.conn, self.only_trip()["id"])[0]
        self.assertIn("21C", item["details"])

    def test_change_moves_the_booking_and_says_what_it_was(self):
        self.file()
        line = self.file(action="change", start_time="09:30")
        self.assertIn("is now Thu 22 Oct, 9:30am", line)
        self.assertIn("was Thu 22 Oct, 7:00am", line)
        item = db.trip_items(self.conn, self.only_trip()["id"])[0]
        self.assertEqual(item["start_time"], "09:30")
        self.assertIn("was Thu 22 Oct, 7:00am", item["change_note"])

    def test_cancel_crosses_it_out_and_it_stops_counting(self):
        self.file(**HOTEL)
        self.assertIn("Cancelled: Lakeview Hotel", self.file(**HOTEL, action="cancel"))
        v = travel.view(self.conn, self.only_trip(), TODAY)
        self.assertEqual(v["bookings"][0]["status"], "cancelled")
        self.assertIn(("Place to stay", False, "not booked yet"), v["checklist"])
        self.assertIsNone(self.file(**HOTEL))     # re-reading the old confirmation

    def test_a_change_shrinks_the_trip_to_what_is_still_booked(self):
        self.file(start_date="2026-12-09", end_date="2026-12-10")
        self.file(**{**BACK, "start_date": "2026-12-13", "end_date": "2026-12-13"})
        self.file(action="change", start_date="2026-12-02", end_date="2026-12-03")
        self.file(**{**BACK, "start_date": "2026-12-06", "end_date": "2026-12-06"})
        trip = self.only_trip()
        self.assertEqual((trip["start_date"], trip["end_date"]), ("2026-12-02", "2026-12-06"))

    def test_two_hotels_for_one_night_is_flagged(self):
        self.file(**HOTEL)
        self.file(**{**HOTEL, "title": "The Brick House Hotel", "confirmation": "55021",
                     "end_date": "2026-10-24"})
        v = travel.view(self.conn, self.only_trip(), TODAY)
        double = [c for c in v["checklist"] if c[0] == "Double-booked"]
        self.assertEqual(double, [("Double-booked", False,
                                   "Lakeview Hotel and The Brick House Hotel are both booked for "
                                   "Thu 22 Oct, Fri 23 Oct. Cancel one?")])

    def test_past_bookings_are_not_filed(self):
        self.assertIsNone(self.file(start_date="2026-09-01", end_date="2026-09-01"))
        self.assertEqual(db.list_trips(self.conn), [])

    # -- the checklist

    def test_checklist_names_what_is_missing(self):
        self.file()
        self.file(**{**HOTEL, "end_date": "2026-10-24"})
        trip = self.only_trip()
        db.update_trip(self.conn, trip["id"], end_date="2026-10-25")
        v = travel.view(self.conn, db.get_trip(self.conn, trip["id"]), TODAY)
        marks = {label: (ok, text) for label, ok, text in v["checklist"]}
        self.assertTrue(marks["Flight there"][0])
        self.assertEqual(marks["Place to stay"], (False, "nothing booked for the night of Sat 24 Oct"))
        self.assertEqual(marks["Flight home"], (False, "not booked yet"))

    def test_not_needed_silences_a_gap(self):
        trip_id = db.add_trip(self.conn, "Tahoe", start_date="2026-10-23", end_date="2026-10-25",
                              no_flight=1)
        v = travel.view(self.conn, db.get_trip(self.conn, trip_id), TODAY)
        self.assertEqual([c[1] for c in v["checklist"]], [None, False, None])
        self.assertEqual(travel.heads_up(self.conn, TODAY),
                         ["Tahoe starts in 4 days, and place to stay: not booked yet."])

    # -- the scan and the notes file

    def test_scan_reads_each_email_once_and_writes_the_notes(self):
        mails = [{"id": "<a@x>", "from": "United <Receipts@united.com>",
                  "subject": "eTicket Itinerary and Receipt for Confirmation QXT4LM"},
                 {"id": "<b@x>", "from": "Uber <noreply@uber.com>", "subject": "Your trip with Uber"}]
        calls = []

        def extract(full, today):
            calls.append(full["id"])
            return [booking()]

        kw = dict(today=TODAY, extract_fn=extract, search_fn=lambda d: mails,
                  read_fn=lambda mid: {"id": mid, "from": "", "subject": "", "date": "", "body": ""})
        news = travel.scan(self.conn, **kw)
        self.assertEqual(len(news), 1)
        self.assertEqual(calls, ["<a@x>"])            # Uber never reached the model
        self.assertEqual(travel.scan(self.conn, **kw), [])
        self.assertEqual(calls, ["<a@x>"])            # and nothing was read twice
        with open(travel.NOTES_PATH) as f:
            notes = f.read()
        self.assertIn("## Chicago", notes)
        self.assertIn("confirmation QXT4LM", notes)
        self.assertIn("⚠️ Place to stay: not booked yet", notes)


class FakeCal:
    """Stands in for cal.py: remembers what's on the calendar."""
    class CalendarConflict(RuntimeError):
        pass

    def __init__(self):
        self.events, self.calls = {}, []

    def create_event(self, url, title, uid=None, **kw):
        href = f"{url}/{uid}.ics"
        self.events[href] = {"title": title, **kw}
        self.calls.append(("create", title))
        return uid, href, "e1"

    def update_event(self, href, **kw):
        self.events[href].update(kw)
        self.calls.append(("update", kw["title"]))
        return "e2"

    def delete_event(self, href, etag=None):
        self.events.pop(href, None)
        self.calls.append(("delete", href))


class FlightCalendarTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        self.conn = db.init()
        self.cal = FakeCal()
        travel.apply(self.conn, booking(details="UA 1234, UA 567 · seat 21C"),
                     source_ref="<m1@x>", today=TODAY)
        travel.apply(self.conn, booking(**BACK, details="UA 99"), source_ref="<m1@x>",
                     today=TODAY)

    def tearDown(self):
        self.conn.close()

    def sync(self):
        return travel.sync_calendar(self.conn, TODAY, cal_mod=self.cal, collection="https://cal")

    def flights(self):
        return [dict(r) for r in self.conn.execute(
            "SELECT * FROM trip_items WHERE kind = 'flight' ORDER BY id")]

    def test_flight_line_has_airline_numbers_takeoff_and_landing(self):
        out, back = self.flights()
        self.assertEqual(travel.flight_text(out),
                         "Thu 22 Oct · United UA 1234, UA 567 · SFO 7:00am → ORD 3:10pm, via ORD")
        self.assertEqual(travel.flight_text(back),
                         "Sun 25 Oct · United UA 99 · ORD 5:00pm → SFO 7:30pm")
        red_eye = dict(out, start_time="21:52", end_date="2026-10-23", end_time="06:20")
        self.assertIn("ORD 6:20am (Fri 23 Oct)", travel.flight_text(red_eye))

    def test_both_legs_on_the_checklist(self):
        v = travel.view(self.conn, self.only_trip(), TODAY)
        lines = {label: text for label, _, text in v["checklist"]}
        self.assertIn("SFO 7:00am → ORD 3:10pm", lines["Flight there"])
        self.assertIn("ORD 5:00pm → SFO 7:30pm", lines["Flight home"])

    def only_trip(self):
        return db.list_trips(self.conn)[0]

    def test_landing_time_is_in_the_arrival_airports_zone(self):
        import cal
        ev = travel.flight_event(self.flights()[0])
        lines = cal.time_lines(**ev["when"])
        # 7:00 Pacific (PDT) = 14:00Z; 15:10 Eastern (EDT) = 19:10Z: 5h10m.
        self.assertEqual(lines, ["DTSTART:20261022T140000Z", "DTEND:20261022T191000Z"])

    def test_upcoming_flights_go_on_the_calendar_once(self):
        self.sync()
        self.assertEqual([c[0] for c in self.cal.calls], ["create", "create"])
        titles = sorted(e["title"] for e in self.cal.events.values())
        self.assertTrue(titles[0].startswith("✈️ United UA 1234"), titles)
        rows = [r for r in db.list_social(self.conn) if r["cal_key"].startswith("trip-item-")]
        self.assertEqual(len(rows), 2)
        self.assertTrue(all(r["social"] == 0 and r["social_by_hand"] for r in rows))
        # The mirror row holds Pacific times: lands 3:10pm Eastern = 12:10pm here.
        self.assertEqual(rows[0]["end_time"], "12:10")
        self.sync()
        self.assertEqual(len(self.cal.calls), 2)        # nothing changed, nothing sent

    def test_a_changed_flight_is_updated_and_a_cancelled_one_removed(self):
        self.sync()
        travel.apply(self.conn, booking(action="change", start_time="09:00", end_time="17:10",
                                        details="UA 1234, UA 567"), today=TODAY)
        self.sync()
        self.assertEqual(self.cal.calls[-1][0], "update")
        self.assertIn("SFO 9:00am", self.cal.calls[-1][1])
        travel.apply(self.conn, booking(**BACK, action="cancel"), today=TODAY)
        self.sync()
        self.assertEqual(self.cal.calls[-1][0], "delete")
        self.assertEqual(len(self.cal.events), 1)

    def test_deleting_the_trip_takes_its_flights_off(self):
        self.sync()
        db.delete_trip(self.conn, self.only_trip()["id"])
        self.sync()
        self.assertEqual(self.cal.events, {})

    def test_deleted_on_a_phone_stays_deleted(self):
        self.sync()
        for r in db.list_social(self.conn):
            db.delete_social(self.conn, r["id"])       # what the calendar read does
        self.sync()
        self.assertEqual(len(self.cal.calls), 2)


class CosTravelTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        import cos
        cos.journal = lambda line: None
        self.cos = cos

    def run_cos(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            self.cos.main(list(argv))
        return out.getvalue()

    def test_trip_and_booking_by_hand(self):
        self.run_cos("trip-add", "Chicago", "2027-10-22", "2027-10-25")
        self.run_cos("trip-item-add", "1", "stay", "Lakeview", "Hotel", "--start", "2027-10-22",
                     "--end", "2027-10-25", "--conf", "SH123")
        self.run_cos("trip-set", "1", "--no-flight")
        out = self.run_cos("trips")
        self.assertIn("Chicago", out)
        self.assertIn("✅ Place to stay: Lakeview Hotel", out)
        self.assertIn("— Flight there: not needed", out)

    def test_travel_scan_messages_telegram_only_when_something_happened(self):
        sent = []
        import travel as t
        orig = t.scan
        try:
            t.scan = lambda conn, days: []
            args = self.cos.build_parser().parse_args(["travel-scan", "--notify"])
            conn = db.init()
            with redirect_stdout(io.StringIO()):
                self.cos.cmd_travel_scan(conn, args, send=sent.append)
            self.assertEqual(sent, [])
            t.scan = lambda conn, days: ["Added United SFO → ORD, Thu 22 Oct, to a new trip: Chicago."]
            with redirect_stdout(io.StringIO()):
                self.cos.cmd_travel_scan(conn, args, send=sent.append)
            self.assertEqual(len(sent), 1)
            self.assertIn("✈️ Travel", sent[0])
        finally:
            t.scan = orig


class TravelPagesTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        db.init().close()
        import app
        app.app.config["TESTING"] = True
        os.environ.pop("LIFE_PASSWORD", None)
        self.client = app.app.test_client()

    def test_add_trip_then_booking_then_page_shows_it(self):
        start = (datetime.date.today() + datetime.timedelta(days=10)).isoformat()
        end = (datetime.date.today() + datetime.timedelta(days=13)).isoformat()
        r = self.client.post("/travel/add", data={"name": "Chicago", "start_date": start, "end_date": end})
        self.assertEqual(r.status_code, 302)
        r = self.client.post("/travel/1/item", data={"kind": "stay", "title": "Lakeview Hotel",
                                                     "start_date": start, "end_date": end})
        page = self.client.get("/travel").get_data(as_text=True)
        self.assertIn("Chicago", page)
        self.assertIn("Lakeview Hotel", page)
        self.assertIn("not booked yet", page)           # no flights yet
        detail = self.client.get("/travel/1").get_data(as_text=True)
        self.assertIn("Confirmation", detail)
        r = self.client.post("/travel/item/1/save", data={"kind": "stay", "title": "Lakeview",
                                                          "cancelled": "1"})
        self.assertEqual(db.get_trip_item(db.connect(), 1)["status"], "cancelled")


    def test_one_tap_not_needed_and_cancelled(self):
        start = (datetime.date.today() + datetime.timedelta(days=10)).isoformat()
        end = (datetime.date.today() + datetime.timedelta(days=12)).isoformat()
        self.client.post("/travel/add", data={"name": "San Diego", "start_date": start, "end_date": end})
        self.client.post("/travel/1/item", data={"kind": "stay", "title": "Brick House", "start_date": start, "end_date": end})
        self.client.post("/travel/1/item", data={"kind": "stay", "title": "Lakeview", "start_date": start, "end_date": end})
        page = self.client.get("/travel/1").get_data(as_text=True)
        self.assertIn("I cancelled Brick House", page)          # the double-booking line offers both
        self.assertIn("I cancelled Lakeview", page)
        self.client.post("/travel/item/1/status", data={"status": "cancelled"})
        conn = db.connect()
        self.assertEqual(db.get_trip_item(conn, 1)["status"], "cancelled")
        self.assertNotIn("Double-booked", self.client.get("/travel/1").get_data(as_text=True))
        self.client.post("/travel/1/need", data={"what": "flight", "needed": "0"})
        self.assertEqual(db.get_trip(conn, 1)["no_flight"], 1)
        self.assertIn("Needed after all", self.client.get("/travel/1").get_data(as_text=True))
        self.client.post("/travel/1/need", data={"what": "flight", "needed": "1"})
        self.assertEqual(db.get_trip(conn, 1)["no_flight"], 0)


if __name__ == "__main__":
    unittest.main()


class PackingListTest(unittest.TestCase):
    def setUp(self):
        db.remove_scratch_db()
        db.init().close()
        import app
        app.app.config["TESTING"] = True
        os.environ.pop("LIFE_PASSWORD", None)
        self.app = app
        self.client = app.app.test_client()

    def items(self):
        conn = db.connect()
        try:
            return {r["label"]: r for r in db.packing_items(conn)}
        finally:
            conn.close()

    def test_seeded_once(self):
        items = self.items()
        self.assertEqual(len(items), 20)
        self.assertIn("Medications", items)
        # Re-running init (every deploy) neither duplicates nor revives removed ones.
        self.client.post(f"/travel/packing/{items['Floss']['id']}/delete")
        db.init().close()
        self.assertEqual(len(self.items()), 19)

    def test_page_shows_list_and_clear_all(self):
        html = self.client.get("/travel").get_data(as_text=True)
        self.assertIn("Packing list", html)
        self.assertIn("Sunscreen", html)
        self.assertIn("Clear all", html)
        self.assertIn("20 to pack", html)

    def test_tick_then_clear_all(self):
        items = self.items()
        r = self.client.post(f"/travel/packing/{items['Laptop']['id']}", data={"packed": "1"})
        self.assertEqual(r.status_code, 302)
        r = self.client.post(f"/travel/packing/{items['Keys']['id']}", data={"packed": "1"},
                             headers={"X-Requested-With": "fetch"})
        self.assertEqual(r.status_code, 204)
        self.assertEqual(sum(r["packed"] for r in self.items().values()), 2)
        self.assertIn("18 to pack", self.client.get("/travel").get_data(as_text=True))
        self.client.post("/travel/packing/clear")
        after = self.items()
        self.assertEqual(sum(r["packed"] for r in after.values()), 0)
        self.assertEqual(len(after), 20)          # cleared, not deleted

    def test_add_goes_under_its_section(self):
        self.client.post("/travel/packing/add", data={"label": "Retainer", "section": "Toiletries"})
        self.client.post("/travel/packing/add", data={"label": "Golf glove", "section": "Golf"})
        conn = db.connect()
        sections = dict(db.packing_sections(conn))
        conn.close()
        self.assertEqual(sections["Toiletries"][-1]["label"], "Retainer")
        self.assertEqual([r["label"] for r in sections["Golf"]], ["Golf glove"])
        self.assertEqual(list(dict(db.packing_sections(db.connect())))[-1], "Golf")

    def test_sam_does_not_see_or_change_it(self):
        with self.client.session_transaction() as s:
            s["user"] = "sam"
        html = self.client.get("/travel").get_data(as_text=True)
        self.assertNotIn("Packing list", html)
        self.assertNotIn("packing_clear", self.app.PARTNER_ENDPOINTS)
