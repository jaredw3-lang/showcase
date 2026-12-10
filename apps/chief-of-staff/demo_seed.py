"""Build a fresh demo database for Chief of Staff: a made-up couple, Alex and
Sam, and a few weeks of to-dos, plans and trips around today.

    LIFE_DB=data/demo.db python3 demo_seed.py

Deletes the database at LIFE_DB (or the default path) first, so running it
again resets the demo. Every name, place and booking here is invented.
"""
import datetime
import os

import db

TODAY = datetime.date.today()


def d(days):
    return (TODAY + datetime.timedelta(days=days)).isoformat()


def build():
    if os.path.exists(db.DB_PATH):
        os.remove(db.DB_PATH)
    conn = db.init()

    # ---- to-dos: overdue first, then today, then the rest -----------------
    reg = db.add_task(conn, "Renew the car registration", area="Admin", due_date=d(-3), hard=True,
                      notes="Online at the DMV site; needs the smog certificate.")
    for _ in range(3):
        db.defer_task(conn, reg, d(-3))
    dentist = db.add_task(conn, "Call the dentist to move the cleaning", area="Health", due_date=d(-1))
    for _ in range(4):
        db.defer_task(conn, dentist, d(-1))
    db.add_task(conn, "Return the library books", area="Home", due_date=d(0), priority=1)
    gift = db.add_task(conn, "Mom's birthday present", area="Family", due_date=d(6), hard=True)
    db.add_task(conn, "Pick something from her wish list", parent_id=gift, area="Family")
    db.add_task(conn, "Order it with gift wrap", parent_id=gift, area="Family", due_date=d(2))
    db.add_task(conn, "Card and a note", parent_id=gift, area="Family")
    db.add_task(conn, "Pay the water bill", area="Money", due_date=d(2), hard=True)
    db.add_task(conn, "RSVP to Priya's 30th", area="Family", due_date=d(3), hard=True)
    db.add_task(conn, "Cancel the streaming service nobody watches", area="Money", due_date=d(5))
    db.add_task(conn, "Get the bike tuned up", area="Home", due_date=d(9))
    db.add_task(conn, "Book the HVAC service before winter", area="Home", due_date=d(12))
    db.add_task(conn, "Look into a standing desk", area="Work")
    db.add_task(conn, "Sort the photos from the summer trip", area="Family")
    snoozed = db.add_task(conn, "Think about a new couch", area="Home")
    db.snooze_task(conn, snoozed, d(30))
    vet = db.add_task(conn, "Book Biscuit's vet checkup", area="Family", due_date=d(4))
    for title in ("Renew passport photos", "Send the thank-you notes"):
        t = db.add_task(conn, title, area="Admin", due_date=d(-5))
        conn.execute("UPDATE tasks SET status = 'done', done_at = ? WHERE id = ?", (db.now(), t))
    conn.commit()
    db.add_reminder(conn, "Return the library books", f"{d(0)} 17:30")

    # ---- repeating to-dos, and the bot's scheduled jobs --------------------
    db.add_template(conn, "Water the plants", "days", area="Home", rule_n=3, anchor_date=d(-1))
    db.add_template(conn, "Take out the recycling", "weekly", area="Home", rule_dow=1)
    db.add_template(conn, "Pay the credit card", "monthly", area="Money", rule_day=20, lead_days=3)
    db.add_template(conn, "Change the furnace filter", "days", area="Home", rule_n=90, anchor_date=d(-60))
    db.add_template(conn, "Biscuit's flea medicine", "monthly", area="Family", rule_day=1)
    db.add_template(conn, "Inbox sweep: flag anything with a deadline", "weekly", agent=True,
                    rule_dow=4, run_time="08:00",
                    notes="Search the last week of email for bills, forms and RSVPs; add each as a "
                          "suggestion, never straight onto the list.")
    db.add_template(conn, "Close-out sweep: tick off what's already done", "days", agent=True,
                    rule_n=1, run_time="21:15",
                    notes="For each open to-do, look for proof it's finished (a receipt, a "
                          "confirmation email). Tick off only what's proven; list the rest.")
    db.add_template(conn, "Price check on the standing desk", "weekly", agent=True,
                    rule_dow=0, run_time="09:30", approved=False,
                    notes="Check the three desks in the Shop app for price drops; tell Alex on Telegram.")

    # ---- suggestions from email (nothing is added until you say so) --------
    db.add_suggestion(conn, "Pay the City Power bill ($84.20)", "email", source_ref="<demo-1@x>",
                      area="Money", due_date=d(8), source_desc="from City Power, yesterday",
                      rationale="The bill says payment is due on the 15th.")
    db.add_suggestion(conn, "Sign the school field-trip form for Theo", "email", source_ref="<demo-2@x>",
                      area="Family", due_date=d(4), source_desc="from Oak Street School, today",
                      rationale="The form has to be back by Friday.")
    db.add_suggestion(conn, "Biscuit's vet checkup is booked", "email", source_ref="<demo-3@x>",
                      kind="done", completes_task_id=vet, source_desc="from Cedar Vet Clinic, today",
                      rationale="Confirmation for next Tuesday at 10am.")

    # ---- projects: what's being built with Claude --------------------------
    for name, status, about, nxt, waiting in [
        ("Recipe Book", "active", "Every recipe we cook, getting better each time.",
         "Add a weekly meal plan view", None),
        ("Workouts", "active", "The dumbbell program as a living document, with a coach.",
         "Coach should suggest a deload week", None),
        ("Budget", "active", "What we spent this week or month, by category.",
         "Monthly email summary", "Bank download for November"),
        ("Shop", "active", "The bot's shopping research as a photo feed.",
         "Price-drop alerts", None),
        ("Telegram assistant", "active", "Claude Code on the home Mac, texted from Telegram.",
         "Voice notes from the Action Button", None),
        ("Photo book of 2026", "paused", "A printed book of the year's best photos.",
         "Pick 60 photos", "Sam's picks"),
        ("Garden watering from the forecast", "idea",
         "Skip the sprinkler reminder when rain is forecast.", None, None),
        ("Kids' chore chart", "idea", "A shared chart on the fridge tablet, with stars.", None, None),
    ]:
        db.add_project(conn, name, status=status, about=about, next_step=nxt, waiting_on=waiting)

    # ---- trips --------------------------------------------------------------
    pdx = db.add_trip(conn, "Portland", start_date=d(12), end_date=d(15))
    db.add_trip_item(conn, trip_id=pdx, kind="flight", direction="out", title="Skylark SFO → PDX",
                     provider="Skylark Air", confirmation="DEMO42", start_date=d(12), start_time="08:10",
                     end_date=d(12), end_time="10:05", place="SFO → PDX", city="Portland",
                     details="SK 214 · seats 14A, 14B")
    db.add_trip_item(conn, trip_id=pdx, kind="flight", direction="back", title="Skylark PDX → SFO",
                     provider="Skylark Air", confirmation="DEMO42", start_date=d(15), start_time="18:40",
                     end_date=d(15), end_time="20:35", place="PDX → SFO", city="San Francisco",
                     details="SK 219")
    bigsur = db.add_trip(conn, "Joshua Tree camping", start_date=d(40), end_date=d(42), no_flight=1)
    db.add_trip_item(conn, trip_id=bigsur, kind="stay", title="Jumbo Rocks Campground, site 17",
                     provider="State Parks", confirmation="RC-55120", start_date=d(40), start_time="14:00",
                     end_date=d(42), end_time="11:00", city="Joshua Tree")

    # ---- the shared calendar and social plans --------------------------------
    for i, (title, day, start, end, place, who, social) in enumerate([
        ("Dinner with Marco and Lena", 2, "19:30", "21:30", "Little Fig, Valencia St", "both", 1),
        ("Priya's 30th", 4, "19:00", None, "Priya's place", "sam", 1),
        ("Book club", 6, "18:30", "20:00", "The Corner Library", "alex", 1),
        ("Pickup soccer", 7, "10:00", "11:30", "Golden Gate Park", "alex", 1),
        ("Sam work dinner", 8, "19:00", None, None, "sam", 1),
        ("Dentist (Alex)", 9, "08:30", "09:30", None, "alex", 0),
        ("Theo and Ava visiting", 18, None, None, None, "both", 1),
        ("Concert: The Lanterns", 22, "20:00", None, "The Fillmore Hall", "both", 1),
    ]):
        db.add_social(conn, cal_key=f"demo-cal-{i}", source="calendar", title=title, start_date=d(day),
                      start_time=start, end_date=d(day + (2 if title.endswith("visiting") else 0)),
                      end_time=end, place=place, who=who, social=social,
                      all_day=0 if start else 1, cal_href=f"demo://calendar/demo-cal-{i}.ics")
    db.add_social(conn, cal_key="demo-cal-pdx", source="calendar", title="PORTLAND", start_date=d(12),
                  end_date=d(15), all_day=1, who="both", social=0,
                  cal_href="demo://calendar/demo-cal-pdx.ics")
    db.add_social(conn, source="email", title="Reservation at Nightjar for 4", start_date=d(11),
                  start_time="20:00", place="Nightjar, 12 Mission St", who="both",
                  confirmation="NJ-8812", details="Party of 4", source_desc="from the booking site, Monday")

    conn.close()
    print(f"demo database ready: {db.DB_PATH}")


if __name__ == "__main__":
    build()
