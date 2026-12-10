"""Plans with friends, for the Social tab, `cos social`, and the notes file
the Telegram bot reads (~/ai-memory/social.md).

Where the events come from, in order of trust:

1. The shared iCloud calendar, "Family Calendar" (SHARED_CALENDAR), which
   Alex and Sam already keep. It is mirrored ~6 months ahead, hourly.
   It holds everything they put there, doctor's appointments and "Send Theo
   money" included, so each new entry is sorted once by a model: is it a
   plan (a dinner, a shower, a game, a wedding, friends staying) or not, and
   whose is it (Sam's, Alex's, or both). The titles often say: "(Alex)",
   "[Sam]", "Sam work dinner". A tap on the tab overrides either answer,
   and a hand-set answer is never re-guessed, even when the title changes.
2. Reservation and ticket emails (Resy, OpenTable, Tock, StubHub, SeatGeek,
   Ticketmaster, Cal athletics, Partiful...), read every evening with the
   travel scan. An email for something already on the calendar adds its
   confirmation number, seats or party size to that entry; one that isn't on
   the calendar shows up on its own until it is. Same two-stage filter as
   travel.py: a sender/subject regex, then one model call per survivor, and
   every email read is remembered in social_reviews.
3. Anything typed into the tab, `cos social-add`, or told to the bot.

Calendar rows follow the calendar: if an entry moves, the row moves (with a
"Moved; was ..." note), and if it is deleted, the row goes. The other way
too (2026-10-19): add_to_calendar / edit_on_calendar / delete_from_calendar
change the shared calendar itself, for the Social and Calendar tabs and
`cos cal-*`. This table is the one mirror of that calendar; the Calendar tab
(calview.py) draws every row of it, the Social tab only the plans.

Who is shown as a colour, not a list of names: Alex said when and where
matter, who's going doesn't, beyond Sam's / Alex's / both (2026-10-19).
"""
import datetime
import json
import os
import re
import urllib.error

import db
import travel

NOTES_PATH = os.environ.get("SOCIAL_NOTES", os.path.expanduser("~/ai-memory/social.md"))
MODEL = os.environ.get("LIFE_SOCIAL_MODEL", "claude-opus-5-5")
SHARED_CALENDAR = os.environ.get("SHARED_CALENDAR", "Family Calendar")
DAYS_AHEAD = 180
# The Calendar tab's month view starts on the 1st, so read back this far too.
DAYS_BACK = 45
WHO_LABEL = {"both": "Both", "sam": "Sam", "alex": "Alex"}

# Subject words IMAP searches for; looks_like_social narrows by sender.
SUBJECT_WORDS = ["reservation", "confirm", "ticket", "order", "invite", "invited",
                 "rsvp", "cancel", "transferred", "accepted", "booked", "updated",
                 "change", "you're going", "you are going"]
SOCIAL_SENDERS = re.compile(
    r"resy|opentable|exploretock|\btock\b|sevenrooms|yelp.*reserv|toasttab.*reserv|"
    r"stubhub|seatgeek|ticketmaster|livenation|axs\.com|vividseats|eventbrite|"
    r"dice\.fm|tixr|etix|seetickets|universe\.com|fandango|partiful|evite|"
    r"paperlesspost|greenvelope|punchbowl|withjoy|zola|theknot|boxoffice|tickets@|"
    r"symphony|ballet|opera",
    re.I)
SOCIAL_WORD = re.compile(
    r"reservation|confirm|your (?:order|tickets?)|tickets? (?:are|is) (?:ready|on)|"
    r"order ?#|transferred|accepted|invit|rsvp|cancel|updated|changed|you'?re going|"
    r"booked", re.I)
# Marketing from the same senders: "Your event lineup", "tickets are live".
NOT_SOCIAL = re.compile(
    r"lineup|interested in|are live|get tickets|almost gone|on sale|presale|"
    r"recommend|% off|\bsale\b|deals?\b|save |price drop|confirm it'?s you|"
    r"verify|sign.?in|password|newsletter|tell us how|rate your|review",
    re.I)


def looks_like_social(sender, subject):
    text = f"{sender} {subject}"
    return (bool(SOCIAL_SENDERS.search(text)) and bool(SOCIAL_WORD.search(subject or ""))
            and not NOT_SOCIAL.search(subject or ""))


def _call(system, user, schema, max_tokens=16000):
    import anthropic
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY not set; the social sort is off.")
    response = anthropic.Anthropic().beta.messages.create(
        model=MODEL,
        max_tokens=max_tokens,
        # Low effort, as for travel: reading a title or an email, not reasoning.
        output_config={"effort": "low",
                       "format": {"type": "json_schema", "schema": schema}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=system,
        messages=[{"role": "user", "content": user}],
    )
    if response.stop_reason == "refusal":
        return {}
    out = next((b.text for b in response.content if b.type == "text"), "")
    return json.loads(out) if out else {}


# ------------------------------------------------------------ sorting entries

SORT_SYSTEM = """You sort entries from the shared calendar of a couple, Alex \
and Sam, who live in San Francisco. For each entry decide two things.

social: true when it is a plan with other people or an outing: dinner or \
drinks out, a party, birthday, baby or bridal shower, wedding, game, concert, \
show, movie, a hang or walk with a friend, friends or family staying, a work \
dinner. false for: medical and personal-care appointments (doctor, dentist, \
haircut, post-op), reminders and to-dos ("Send Theo money", "PREORDER IPHONE"), \
errands and logistics (movers, deliveries, a contractor or architect visit), \
flights, and all-day markers of where they'll be ("TAHOE", "NEW YORK", \
"SAN DIEGO"): trips have their own tab. A wedding or wedding weekend is \
social even when it involves travel.

who: "alex", "sam", or "both".
- The title often says: "(Alex)", "[Alex]", or a title starting "Alex ..." \
means Alex's; "[Sam]", "(Sam)", or starting "Sam ..." means Sam's.
- Otherwise use "both", except for events conventionally one person's: a baby \
or bridal shower, a girls' night or women's haircut is Sam's; a bachelor \
party is Alex's.
- Give who for every entry, social or not."""

SORT_SCHEMA = {
    "type": "object",
    "properties": {"entries": {"type": "array", "items": {
        "type": "object",
        "properties": {"id": {"type": "string"}, "social": {"type": "boolean"},
                       "who": {"type": "string", "enum": list(db.WHO)}},
        "required": ["id", "social", "who"],
        "additionalProperties": False,
    }}},
    "required": ["entries"],
    "additionalProperties": False,
}


def sort_entries(entries):
    """[{id, title, place, date}] -> {id: (social, who)}, one model call."""
    if not entries:
        return {}
    lines = "\n".join(f"{e['id']}\t{e['date']}\t{e['title']}"
                      + (f"\t@ {e['place']}" if e.get("place") else "") for e in entries)
    out = _call(SORT_SYSTEM, f"One entry per line: id, date, title, place.\n\n{lines}",
                SORT_SCHEMA)
    return {e["id"]: (e["social"], e["who"]) for e in out.get("entries", [])}


# ------------------------------------------------------------ the calendar

def _d(iso):
    return travel._d(iso)


def _split(at):
    """'2026-10-24T18:30' -> ('2026-10-24', '18:30'); '2026-10-24' -> (.., None)."""
    if not at:
        return None, None
    return at[:10], (at[11:16] or None)


def _from_calendar(e, keys):
    """A calendar event dict -> social_events fields."""
    start_date, start_time = _split(e["starts_at"])
    end_date, end_time = _split(e.get("ends_at"))
    if e.get("all_day") and end_date:
        # An all-day DTEND is the day AFTER the last day.
        end = _d(end_date) - datetime.timedelta(days=1)
        end_date = max(end, _d(start_date)).isoformat()
    place = (e.get("location") or "").strip() or None
    base = e.get("base_uid") or e["uid"]
    # A repeating series shares one UID, so its instances need the date too.
    key = e["uid"] if e.get("repeats") or keys.count(base) > 1 else base
    return {"cal_key": key, "title": e["title"].strip(), "start_date": start_date,
            "start_time": start_time, "end_date": end_date or start_date,
            "end_time": end_time, "place": place, "cal_href": e.get("href"),
            "cal_etag": e.get("etag"), "all_day": 1 if e.get("all_day") else 0,
            "repeats": 1 if e.get("repeats") else 0}


class _KvCache:
    """cal.calendar_url's cache, kept in the kv table across processes."""
    def __init__(self, conn):
        self.conn = conn

    def get(self, key):
        return db.get_kv(self.conn, f"calendar_url:{key}")

    def __getitem__(self, key):
        return self.get(key)

    def __setitem__(self, key, value):
        db.set_kv(self.conn, f"calendar_url:{key}", value)


def _collection(conn):
    import cal
    return cal.calendar_url(SHARED_CALENDAR, cache=_KvCache(conn))


def _fetch_shared(conn):
    import cal
    if os.environ.get("ICLOUD_APP_PASSWORD"):
        try:
            return cal.fetch_calendar(SHARED_CALENDAR, days_ahead=DAYS_AHEAD,
                                      days_back=DAYS_BACK, url=_collection(conn))
        except urllib.error.HTTPError as exc:
            if exc.code not in (403, 404):
                raise
            # The cached URL went stale (calendar re-created): look it up again.
            db.set_kv(conn, f"calendar_url:{SHARED_CALENDAR.lower()}", "")
            return cal.fetch_calendar(SHARED_CALENDAR, days_ahead=DAYS_AHEAD,
                                      days_back=DAYS_BACK, url=_collection(conn))
    # No app password: the published feed, if it is this calendar. It has no
    # end times, which only costs the "→ 10pm", and can't be written to.
    if not os.environ.get("CALENDAR_ICS_URLS"):
        raise RuntimeError("no calendar configured (ICLOUD_APP_PASSWORD or CALENDAR_ICS_URLS)")
    return [e for e in cal.fetch_feeds(days_ahead=DAYS_AHEAD, days_back=DAYS_BACK)
            if e["calendar"].strip().lower() == SHARED_CALENDAR.lower()]


def sync_calendar(conn, today=None, fetch_fn=None, sort_fn=None):
    """Mirror the shared calendar into social_events. Returns how many rows
    were added, changed and removed. Silent: these are entries Alex or Sam
    made themselves, so there's nothing to tell anyone."""
    today = today or datetime.date.today()
    events = fetch_fn() if fetch_fn else _fetch_shared(conn)
    if not events and any(r["source"] == "calendar" for r in db.list_social(conn, since=today.isoformat())):
        # A feed that failed quietly looks exactly like an empty calendar, and
        # treating it as one would delete every row, hand-set choices and all.
        raise RuntimeError("the calendar came back empty; leaving everything as it was")
    bases = [e.get("base_uid") or e["uid"] for e in events]
    seen, to_sort, counts = set(), [], {"added": 0, "changed": 0, "removed": 0}
    for e in events:
        f = _from_calendar(e, bases)
        seen.add(f["cal_key"])
        row = db.social_by_key(conn, f["cal_key"])
        if not row:
            event_id = db.add_social(conn, source="calendar", **f)
            _absorb_email_row(conn, event_id, f)
            to_sort.append(event_id)
            counts["added"] += 1
            continue
        moved = [k for k in ("start_date", "start_time", "place") if f[k] != row[k]]
        update = {k: v for k, v in f.items() if v != row[k]}
        if not update:
            continue
        if set(update) <= {"cal_href", "cal_etag"}:
            db.update_social(conn, row["id"], **update)     # bookkeeping only
            continue
        if moved and row["start_date"]:
            was = travel.when_text(row["start_date"], row["start_time"])
            update["change_note"] = f"Moved {today:%-d %b}; was {was}"
        db.update_social(conn, row["id"], **update)
        if "title" in update and not (row["social_by_hand"] and row["who_by_hand"]):
            to_sort.append(row["id"])
        counts["changed"] += 1
    # Gone from the calendar: deleted there, so delete here. Only rows inside
    # the window just read, or an event 7 months out would vanish every hour.
    # (A day's margin each end: the window is in UTC.)
    first = (today - datetime.timedelta(days=DAYS_BACK - 1)).isoformat()
    horizon = (today + datetime.timedelta(days=DAYS_AHEAD - 1)).isoformat()
    for row in db.list_social(conn, since=first):
        if (row["source"] == "calendar" and row["cal_key"] not in seen
                and first <= (row["start_date"] or "") <= horizon):
            db.delete_social(conn, row["id"])
            counts["removed"] += 1
    _sort(conn, to_sort, sort_fn or sort_entries)
    db.set_kv(conn, "social_synced_at",
              datetime.datetime.now().astimezone().isoformat(timespec="minutes"))
    return counts


def _sort(conn, ids, sort_fn):
    rows = [r for r in (db.get_social(conn, i) for i in ids) if r]
    if not rows:
        return
    verdicts = sort_fn([{"id": str(r["id"]), "title": r["title"], "place": r["place"],
                         "date": r["start_date"]} for r in rows])
    for r in rows:
        got = verdicts.get(str(r["id"]))
        if not got:
            continue
        social, who = got
        fields = {}
        if not r["social_by_hand"]:
            fields["social"] = 1 if social else 0
        if not r["who_by_hand"] and who in db.WHO:
            fields["who"] = who
        db.update_social(conn, r["id"], **fields)


def sync_if_stale(conn, minutes=2):
    """Re-read the calendar if the last read is older than `minutes`. For
    page views (the tabs open fresh) and the every-minute job (every 10).
    Returns an error sentence, or None."""
    last = db.get_kv(conn, "social_synced_at")
    if last:
        age = datetime.datetime.now().astimezone() - datetime.datetime.fromisoformat(last)
        if age < datetime.timedelta(minutes=minutes):
            return None
    try:
        sync_calendar(conn)
        write_notes(conn)
    except Exception as exc:                    # noqa: BLE001 - shown, not raised
        return f"Couldn't read the shared calendar just now ({exc})."
    return None


# ------------------------------------------------ writing to the calendar
#
# The app, `cos cal-*` and the bot change the shared calendar directly, and
# the local row is updated in the same step, so the tab shows the change
# without waiting for the next read. (cal.py: how an edit keeps alarms and
# refuses to overwrite a change made on a phone in the meantime.)

def pad_clock(value):
    """'9:38' or '09:38:00' -> '09:38'. Rows and ISO strings need two-digit
    hours; anything else is returned unchanged."""
    m = re.fullmatch(r"\s*(\d{1,2}):(\d{2})(?::\d{2})?\s*", value or "")
    return f"{int(m[1]):02d}:{m[2]}" if m else value


def when_fields(start_date, start_time=None, end_date=None, end_time=None):
    """Normalised times for both the calendar and the row. No start time
    means all day; an end before the start is dropped."""
    start_time, end_time = pad_clock(start_time), pad_clock(end_time)
    end_date = end_date or start_date
    if end_date < start_date:
        end_date = start_date
    if not start_time:
        end_time = None
    return {"start_date": start_date, "start_time": start_time or None,
            "end_date": end_date, "end_time": end_time or None}


def moved_when(row, date=None, time=None, end_date=None, end_time=None, all_day=False):
    """New times for an event from only what's being changed. Moving keeps
    its length: dinner 7-9 moved to 8 ends at 10, and a three-day weekend
    moved a week stays three days."""
    start = date or row["start_date"]
    old_st, old_et = pad_clock(row["start_time"]), pad_clock(row["end_time"])
    time = None if all_day else pad_clock(time or old_st)
    old_start = datetime.datetime.fromisoformat(f"{row['start_date']}T{old_st or '00:00'}")
    old_end = datetime.datetime.fromisoformat(
        f"{row['end_date'] or row['start_date']}T{old_et or old_st or '00:00'}")
    new_end = datetime.datetime.fromisoformat(f"{start}T{time or '00:00'}") + (old_end - old_start)
    end_date = end_date or (new_end.date().isoformat() if not time else start)
    end_time = end_time or (new_end.strftime("%H:%M")
                            if time and old_st and old_et else None)
    return when_fields(start, time, end_date, None if all_day else end_time)


def add_to_calendar(conn, title, when, place=None, who="both", details=None,
                    row=None, social=None, sort_fn=None):
    """Create the event on the shared calendar and its row here. With `row`
    (one from email or typed in), that row becomes the calendar entry, keeping
    its confirmation and details. Returns the row id."""
    import cal
    uid, href, etag = cal.create_event(_collection(conn), title, place=place, **when)
    fields = {"cal_key": uid, "source": "calendar", "cal_href": href, "cal_etag": etag,
              "all_day": 0 if when["start_time"] else 1, "repeats": 0,
              "title": title, "place": place, **when}
    if row:
        db.update_social(conn, row["id"], **fields)
        event_id = row["id"]
    else:
        event_id = db.add_social(conn, who=who if who in db.WHO else "both",
                                 who_by_hand=1, details=details,
                                 source_desc="added from the app", **fields)
        if social is not None:
            db.update_social(conn, event_id, social=1 if social else 0, social_by_hand=1)
        else:
            try:
                _sort(conn, [event_id], sort_fn or sort_entries)
            except Exception:                   # noqa: BLE001 - stays "social"
                pass
    write_notes(conn)
    return event_id


def edit_on_calendar(conn, row, title=None, place=None, when=None):
    """Change a calendar entry's name, place or times, there and here."""
    import cal
    if row["repeats"]:
        raise RuntimeError("That's a repeating event; change it in the Calendar app.")
    if not row["cal_href"]:
        sync_calendar(conn)                     # a row from before hrefs were kept
        row = db.get_social(conn, row["id"])
        if not row or not row["cal_href"]:
            raise RuntimeError("Couldn't find that event on the calendar any more.")
    changes = {}
    if title is not None and title != row["title"]:
        changes["title"] = title
    if place is not None and (place or None) != row["place"]:
        changes["place"] = place
    if when is not None and any(when[k] != row[k] for k in when):
        changes["when"] = when
    if not changes:
        return False
    etag = cal.update_event(row["cal_href"], **changes)
    fields = {k: v for k, v in changes.items() if k != "when"}
    if "place" in fields:
        fields["place"] = fields["place"] or None
    if "when" in changes:
        fields.update(changes["when"], all_day=0 if changes["when"]["start_time"] else 1)
    db.update_social(conn, row["id"], cal_etag=etag, change_note=None, **fields)
    write_notes(conn)
    return True


def delete_from_calendar(conn, row):
    import cal
    if row["repeats"]:
        raise RuntimeError("That's a repeating event; delete it in the Calendar app.")
    if row["cal_href"]:
        cal.delete_event(row["cal_href"], row["cal_etag"])
    db.delete_social(conn, row["id"])
    write_notes(conn)


# ------------------------------------------------ matching email <-> calendar

_STOP = {"the", "and", "for", "with", "at", "of", "a", "an", "to", "in", "on",
         "reservation", "reservations", "dinner", "lunch", "brunch", "tickets",
         "ticket", "event", "order", "your", "party", "vs", "san", "francisco",
         "st", "ca", "usa", "united", "states", "street"}


def _words(*texts):
    out = set()
    for t in texts:
        out.update(w for w in re.findall(r"[a-z0-9']+", (t or "").lower())
                   if len(w) > 2 and w not in _STOP)
    return out


def _same_event(row, fields):
    """Same day, and a word in common (venue, team, act) or within 90 minutes."""
    if not row["start_date"] or row["start_date"] != fields.get("start_date"):
        return False
    if _words(row["title"], row["place"]) & _words(fields.get("title"), fields.get("place")):
        return True
    a, b = row["start_time"], fields.get("start_time")
    if a and b:
        minutes = lambda t: int(t[:2]) * 60 + int(t[3:5])   # noqa: E731
        return abs(minutes(a) - minutes(b)) <= 90 and bool(row["social"])
    return False


EMAIL_KEEP = ("confirmation", "details", "source_ref", "source_desc")


def _absorb_email_row(conn, event_id, fields):
    """A calendar entry just appeared for something first seen in email: keep
    the calendar row (it's what Sam sees) and move the email's details onto
    it."""
    for row in db.list_social(conn, since=fields["start_date"]):
        if row["source"] == "email" and row["id"] != event_id and _same_event(row, fields):
            db.update_social(conn, event_id, **{k: row[k] for k in EMAIL_KEEP if row[k]},
                             status=row["status"])
            db.delete_social(conn, row["id"])
            return


# ------------------------------------------------------------ email

EMAIL_SYSTEM = """You read one email and pull out the social plans in it: \
restaurant reservations, event tickets (games, concerts, shows, movies), and \
invitations (Partiful, Evite, Paperless Post, wedding sites). It is from the \
inbox of Alex, who lives in San Francisco with Sam.

Return an empty list when the email holds no specific plan: marketing, \
"tickets are on sale", recommendations, surveys, receipts for takeout, and \
login codes are all empty. That is a common, correct answer.

For each plan:
- action: "new" for a confirmation, reminder, ticket delivery or transfer, or \
invitation; "change" when the email says it was changed (give it as it is \
NOW); "cancel" when it was cancelled.
- title: short, e.g. "Dinner at Saffron Table", "The Lanterns", "Bears vs Owls", \
"Priya's birthday".
- place: the venue, then its address if given, e.g. "Saffron Table, 88 Pine St".
- start_date YYYY-MM-DD and start_time HH:MM (24-hour, local). end_* only if \
stated. Use null for anything the email does not say; never guess a date.
- confirmation: the reservation / order / confirmation number exactly as shown.
- details: party size, number of tickets, seats or section, e.g. "Party of 4" \
or "2 tickets · Sec 104, Row 12".
- who: "alex" if only Alex is going (e.g. a single ticket), "sam" if the \
email is plainly about Sam's plan alone, otherwise "both".
- invited: true for an invitation not yet accepted, else false."""

EMAIL_SCHEMA = {
    "type": "object",
    "properties": {"plans": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["new", "change", "cancel"]},
            "title": {"type": "string"},
            "who": {"type": "string", "enum": list(db.WHO)},
            "invited": {"type": "boolean"},
            **{k: {"type": ["string", "null"]} for k in
               ("place", "start_date", "start_time", "end_date", "end_time",
                "confirmation", "details")},
        },
        "required": ["action", "title", "who", "invited", "place", "start_date",
                     "start_time", "end_date", "end_time", "confirmation", "details"],
        "additionalProperties": False,
    }}},
    "required": ["plans"],
    "additionalProperties": False,
}


def extract(mail, today):
    text = (f"Today is {today}.\n\nfrom: {mail['from']}\ndate: {mail['date']}\n"
            f"subject: {mail['subject']}\n\n{mail['body']}")
    return _call(EMAIL_SYSTEM, text, EMAIL_SCHEMA).get("plans", [])


def apply(conn, p, source_ref=None, source_desc=None, today=None, sent=None):
    """File one plan from an email. Returns a sentence when it added,
    changed or cancelled something, else None."""
    today = today or datetime.date.today()
    sent = sent or today
    fields = {k: (p.get(k) or None) for k in
              ("title", "place", "start_date", "start_time", "end_date", "end_time",
               "confirmation", "details")}
    if p.get("invited"):
        fields["details"] = "; ".join(filter(None, [fields["details"], "invited, not RSVP'd"]))
    start = _d(fields["start_date"])
    by_conf = db.find_social(conn, fields["confirmation"])
    by_day = [r for r in db.list_social(conn, since=fields["start_date"] or "9999")
              if _same_event(r, fields)] if start else []
    match = (by_conf or by_day or [None])[0]

    if p["action"] == "cancel":
        if match and match["status"] != "cancelled":
            db.update_social(conn, match["id"], status="cancelled",
                             change_note=f"Cancelled {sent:%-d %b} (email)")
            return f"Cancelled: {match['title']}, {travel.when_text(match['start_date'], match['start_time'])}."
        return None

    if match:
        update = {k: fields[k] for k in EMAIL_KEEP[:2] if fields[k] and not match[k]}
        moved = {k: fields[k] for k in ("start_date", "start_time")
                 if fields[k] and fields[k] != match[k]}
        if match["status"] == "cancelled" and p["action"] != "change":
            return None                         # an old confirmation, re-read
        line = None
        if moved and by_conf and p["action"] == "change":
            was = travel.when_text(match["start_date"], match["start_time"])
            now = travel.when_text(fields["start_date"] or match["start_date"],
                                   fields["start_time"] or match["start_time"])
            if match["source"] == "calendar":
                # The calendar is what Sam sees; say so rather than quietly
                # disagreeing with it.
                update["change_note"] = (f"Email {sent:%-d %b} says it's now {now}; "
                                         f"the calendar still says {was}")
            else:
                update.update(moved, change_note=f"Changed {sent:%-d %b}; was {was}")
            update["status"] = "on"
            line = f"Changed: {match['title']} is now {now} (was {was})."
        if update:
            update.setdefault("source_ref", match["source_ref"] or source_ref)
            update.setdefault("source_desc", match["source_desc"] or source_desc)
            db.update_social(conn, match["id"], **update)
        return line

    if not start or start < today:
        return None                             # undated, or already over
    db.add_social(conn, source="email", who=p.get("who") or "both", status="on",
                  source_ref=source_ref, source_desc=source_desc,
                  **{**fields, "end_date": fields["end_date"] or fields["start_date"]})
    return (f"Added {fields['title']}, {travel.when_text(fields['start_date'], fields['start_time'])}"
            " (from email; not on the shared calendar).")


def scan_email(conn, days=2, today=None, extract_fn=None, search_fn=None, read_fn=None):
    import email_scan
    today = today or datetime.date.today()
    extract_fn = extract_fn or extract
    search_fn = search_fn or (lambda d: email_scan.search_subjects(SUBJECT_WORDS, days=d))
    read_fn = read_fn or (lambda mid: email_scan.read(mid, everywhere=True))
    seen = db.social_reviewed(conn)
    news = []
    for m in search_fn(days):
        if m["id"] in seen:
            continue
        if not looks_like_social(m["from"], m["subject"]):
            db.mark_social_reviewed(conn, m["id"], "skipped")
            continue
        full = read_fn(m["id"])
        if not full:
            continue
        plans = extract_fn(full, today.isoformat())
        desc = f"{m['from']}: {m['subject']}"[:200]
        for p in plans:
            line = apply(conn, p, source_ref=m["id"], source_desc=desc, today=today,
                         sent=_d(m.get("date")))
            if line:
                news.append(line)
        db.mark_social_reviewed(conn, m["id"], f"{len(plans)} plan(s)")
        seen.add(m["id"])
    return news


def scan(conn, days=2, today=None, email=True, **fns):
    """Calendar, then email, then the notes file. Returns (news, problems):
    sentences about what email added or changed, and anything that failed.
    A calendar failure doesn't stop the email half, or the other way round."""
    news, problems = [], []
    try:
        sync_calendar(conn, today, fetch_fn=fns.get("fetch_fn"), sort_fn=fns.get("sort_fn"))
    except Exception as exc:                    # noqa: BLE001 - reported
        problems.append(f"calendar: {exc}")
    if email:
        try:
            news = scan_email(conn, days, today, extract_fn=fns.get("extract_fn"),
                              search_fn=fns.get("search_fn"), read_fn=fns.get("read_fn"))
            db.set_kv(conn, "social_scanned_at",
                      datetime.datetime.now().astimezone().isoformat(timespec="minutes"))
        except Exception as exc:                # noqa: BLE001
            problems.append(f"email: {exc}")
    write_notes(conn, today)
    return news, problems


# ------------------------------------------------------------ reading

def upcoming(conn, today=None):
    """(groups, not_social): [(heading, [rows])] for the plans from today on,
    in date order, and the calendar entries sorted as not social."""
    today = today or datetime.date.today()
    rows = db.list_social(conn, since=today.isoformat())
    plans = [r for r in rows if r["social"]]
    monday = today - datetime.timedelta(days=today.weekday())
    groups = {}
    for r in plans:
        d = _d(r["start_date"]) or today
        if d < monday + datetime.timedelta(days=7):
            head = "This week"
        elif d < monday + datetime.timedelta(days=14):
            head = "Next week"
        else:
            head = d.strftime("%B") + ("" if d.year == today.year else f" {d.year}")
        groups.setdefault(head, []).append(r)
    return list(groups.items()), [r for r in rows if not r["social"]]


def _clock(t):
    hour, _, minute = t.partition(":")
    hour = int(hour)
    return f"{hour % 12 or 12}:{minute}{'am' if hour < 12 else 'pm'}"


def when_line(r):
    """'Sat 24 Oct, 6:30pm – 9:30pm', or 'Fri 30 Oct – Sun 1 Nov'."""
    out = travel.when_text(r["start_date"], r["start_time"])
    if r["end_date"] and r["end_date"] != r["start_date"]:
        out += f" – {travel.when_text(r['end_date'])}"
    elif r["end_time"] and r["start_time"] and r["end_time"] != r["start_time"]:
        out += f" – {_clock(r['end_time'])}"
    return out


def cells(r):
    """The Social table's columns: '24 Oct', 'Sat', '6:30pm' (or 'All day',
    or '→ 1 Nov' for something over several days)."""
    d = _d(r["start_date"])
    if not d:
        return {"date": "", "day": "", "time": ""}
    if r["end_date"] and r["end_date"] != r["start_date"]:
        end = _d(r["end_date"])
        time = f"→ {end:%-d}" if end.month == d.month else f"→ {end:%-d %b}"
    else:
        time = _clock(r["start_time"]) if r["start_time"] else "All day"
    return {"date": d.strftime("%-d %b"), "day": d.strftime("%a"), "time": time}


def short_place(place):
    """First line of a calendar location: 'Nightjar\\n12 Mission St...' -> 'Nightjar'."""
    return (place or "").strip().splitlines()[0].strip() if place else ""


def as_text(conn, today=None):
    groups, _ = upcoming(conn, today)
    out = []
    for head, rows in groups:
        out.append(f"## {head}")
        for r in rows:
            bits = [when_line(r), r["title"]]
            if r["place"]:
                bits.append(" ".join(r["place"].split()))
            if r["confirmation"]:
                bits.append(f"confirmation {r['confirmation']}")
            if r["details"]:
                bits.append(r["details"])
            line = f"- [{WHO_LABEL[r['who']]}] " + " · ".join(bits) + f" (#{r['id']})"
            if r["status"] == "cancelled":
                line = "- CANCELLED: " + line[2:]
            if r["change_note"]:
                line += f" ({r['change_note']})"
            out.append(line)
        out.append("")
    return "\n".join(out).strip() or "Nothing social coming up."


def write_notes(conn, today=None):
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    body = (f"# Social plans (Alex and Sam)\n\n"
            f"Generated by the Chief of Staff app ({stamp}) from the shared iCloud "
            f"calendar \"{SHARED_CALENDAR}\" (every 10 minutes), reservation and ticket emails "
            f"(5pm), and anything added by hand. [Both] / [Sam] / [Alex] is whose "
            f"plan it is. Do not edit this file: use the app's Social tab or "
            f"`~/code/life-admin/cos social` / `social-set`, and change the calendar "
            f"itself with `cos cal-add` / `cal-set` / `cal-drop` (`cos cal` lists "
            f"everything on it, not only plans).\n\n{as_text(conn, today)}\n")
    try:
        os.makedirs(os.path.dirname(NOTES_PATH), exist_ok=True)
        with open(NOTES_PATH, "w") as f:
            f.write(body)
    except OSError:
        pass
