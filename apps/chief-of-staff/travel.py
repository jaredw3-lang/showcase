"""Trips and what's booked for them, for the Travel tab, `cos trips`, and the
notes file the Telegram bot reads (~/ai-memory/travel.md).

Filled in by itself: every evening at 5pm (cron.sh) `scan()` reads the day's
booking-looking emails, has a model pull out each flight, stay, rental car or
train, and files it under a trip. A trip is grouped by dates: a booking within
two days of an existing trip joins it, anything else starts a new trip named
after where it goes. A change or cancellation is matched by confirmation
number and updates the booking in place, with a note saying what moved.

This is the one place an email WRITES to the app without asking, which the
to-do side never allows (README, "Nothing external ever writes to your list").
The reason that rule exists is that a wrong tick-off silently hides work you
still owe. Nothing like that can happen here: a travel entry is a record of a
booking, not an obligation, every one links to the email it came from, and a
wrong one is visible on the tab and one tap from deleted. The opposite
failure, Alex typing in every flight and hotel himself, is the thing he asked
not to have to do (2026-10-19).

The checklist per trip (flight there, somewhere to stay each night, flight
home) is what answers "has the hotel been booked?". A gap says so in amber;
"no flight needed" / "no hotel needed" on the trip silences it for a drive or
a stay with family.

Two stages keep the model bill small. IMAP finds messages whose subject has a
booking word ("confirmation", "itinerary", ...); `looks_like_travel` then keeps
only those from or about an airline, hotel, rental or similar, and drops
restaurants, rides and golf, which have their own homes. Only the survivors are
read in full and sent to the model, one email per call, and every email read is
remembered in travel_reviews so it is never read twice.
"""
import datetime
import json
import os
import re
import urllib.parse

import db

NOTES_PATH = os.environ.get("TRAVEL_NOTES", os.path.expanduser("~/ai-memory/travel.md"))
MODEL = os.environ.get("LIFE_TRAVEL_MODEL", "claude-opus-5-5")
HOME_AIRPORTS = ("SFO", "OAK", "SJC")
# A booking this close to a trip's dates belongs to it: the hotel that starts
# the day after you land, the flight home the morning after checkout.
JOIN_DAYS = 2

# Subject words IMAP searches for. Broad on purpose; looks_like_travel narrows.
SUBJECT_WORDS = ["confirm", "itinerary", "reservation", "booking", "booked",
                 "receipt", "ticket", "trip", "cancel", "change", "check-in",
                 "check in", "your stay", "welcome to"]

TRAVEL_CONTEXT = re.compile(
    r"airline|airways|\bair\b|flight|united\.com|\baa\.com|american airlines|delta|"
    r"alaska|southwest|jetblue|lufthansa|hawaiian|frontier|spirit|british|"
    r"air france|klm|virgin|qantas|hotel|\binn\b|resort|lodge|motel|airbnb|vrbo|"
    r"escapia|booking\.com|expedia|hotels\.com|priceline|kayak|chase ?travel|"
    r"amex ?travel|marriott|hilton|hyatt|ihg|westin|sheraton|four seasons|"
    r"auberge|mews\.li|rental|sixt|hertz|avis|enterprise|national car|budget|"
    r"amtrak|\btrain\b|rail|cruise|\bstay\b|itinerary|e-?ticket",
    re.I)
# Bookings that live elsewhere (golf: the Golf tab) or aren't travel at all.
NOT_TRAVEL = re.compile(
    r"opentable|resy\.com|exploretock|tock\b|uber|lyft|waymo|doordash|"
    r"calendar-notification@google|teetimeinfo|foreupsoftware|prophetservices|"
    r"whoosh\.io|golf|noteefy|grfeedback|survey|review|enjoy your stay|"
    r"how was your|% off|\bsale\b|save up to|deals?\b|win a|newsletter",
    re.I)
BOOKING_WORD = re.compile(
    r"confirm|itinerary|reservation|booking|booked|receipt|e-?ticket|cancel|"
    r"change|check.?in|your stay|your trip|trip (?:id|details|confirmation)|"
    r"welcome to", re.I)


def looks_like_travel(sender, subject):
    text = f"{sender} {subject}"
    return (bool(BOOKING_WORD.search(subject or "")) and bool(TRAVEL_CONTEXT.search(text))
            and not NOT_TRAVEL.search(text))


# ------------------------------------------------------------------ model

SYSTEM = """You read one email and pull out the travel bookings in it, for \
Alex, who lives in the San Francisco Bay Area (home airports SFO, OAK, SJC).

Travel bookings are: flights, hotels / Airbnb / vacation rentals, rental cars, \
trains, and other transport or lodging for a trip. NOT restaurants, golf tee \
times, Uber/Lyft rides, airport parking, event tickets, loyalty or marketing \
mail, surveys, or "how was your stay".

Return an empty list when the email holds no booking. That is a common, \
correct answer: offers, newsletters and points statements contain no booking.

For each booking:
- action: "new" for a confirmation, receipt, reminder or check-in email that \
shows a booking as it stands; "change" when the email says the booking was \
changed (give the details as they are NOW); "cancel" when it was cancelled.
- kind: flight | stay | car | train | other.
- A flight: ONE entry per direction of travel, covering all its connections. \
A round trip is two entries. start = first departure, end = final arrival. \
place = the route, e.g. "SFO → ORD → ORD". city = the final destination city. \
details = flight numbers, seats and cabin, e.g. "UA 1234, UA 567 · seat 21C". \
title like "United SFO → ORD".
- direction (flights): "out" when leaving the Bay Area, "back" when returning \
to it, "other" for a flight between two places away. Not a flight: "none".
- A stay: start = check-in, end = check-out. title = the property name. \
place = the street address if given. city = its city. details = room type, \
nights, price if given.
- A car: start = pick-up, end = drop-off, place = pick-up location.
- Dates YYYY-MM-DD; times HH:MM, 24-hour, local to where it happens. Use null \
for anything the email does not say. Never guess a date or a confirmation \
number.
- confirmation: the booking reference / confirmation code exactly as shown.
- provider: the airline, hotel, or company (e.g. "United", "Airbnb")."""

_NULLABLE = {"type": ["string", "null"]}
SCHEMA = {
    "type": "object",
    "properties": {"bookings": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["new", "change", "cancel"]},
            "kind": {"type": "string", "enum": list(db.ITEM_KINDS)},
            "direction": {"type": "string", "enum": ["out", "back", "other", "none"]},
            "title": {"type": "string"},
            **{k: _NULLABLE for k in ("provider", "confirmation", "start_date",
                                      "start_time", "end_date", "end_time",
                                      "place", "city", "details")},
        },
        "required": ["action", "kind", "direction", "title", "provider",
                     "confirmation", "start_date", "start_time", "end_date",
                     "end_time", "place", "city", "details"],
        "additionalProperties": False,
    }}},
    "required": ["bookings"],
    "additionalProperties": False,
}


def extract(mail, today):
    """One email {from, subject, date, body} -> list of booking dicts."""
    import anthropic
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY not set; the travel scan is off.")
    text = (f"Today is {today}.\n\nfrom: {mail['from']}\ndate: {mail['date']}\n"
            f"subject: {mail['subject']}\n\n{mail['body']}")
    response = anthropic.Anthropic().beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        # Low effort: this is reading dates and codes off one email, not
        # reasoning. Fallbacks re-run a refused request on another model.
        output_config={"effort": "low",
                       "format": {"type": "json_schema", "schema": SCHEMA}},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=SYSTEM,
        messages=[{"role": "user", "content": text}],
    )
    if response.stop_reason == "refusal":
        return []
    out = next((b.text for b in response.content if b.type == "text"), "")
    return json.loads(out).get("bookings", []) if out else []


# ------------------------------------------------------------------ filing

def _d(iso):
    try:
        return datetime.date.fromisoformat((iso or "")[:10])
    except ValueError:
        return None


def _span(item):
    start = _d(item.get("start_date")) or _d(item.get("end_date"))
    end = _d(item.get("end_date")) or start
    return start, max(start, end) if start and end else end


def _pick_trip(conn, start, end, today):
    """The upcoming trip whose dates are within JOIN_DAYS of [start, end]."""
    best, gap = None, None
    pad = datetime.timedelta(days=JOIN_DAYS)
    for t in db.list_trips(conn):
        ts, te = _d(t["start_date"]), _d(t["end_date"]) or _d(t["start_date"])
        if not ts or te < today:
            continue
        if ts - pad <= end and start <= te + pad:
            distance = abs((ts - start).days)
            if gap is None or distance < gap:
                best, gap = t, distance
    return best


def _trip_name(b):
    if b["kind"] == "flight" and b.get("direction") == "back":
        route = (b.get("place") or "").split("→")[0].strip()
        return f"Trip ({route} → home)" if route else "Trip"
    return b.get("city") or b.get("title") or "Trip"


def _stretch(conn, trip, start, end):
    """Widen a trip's dates to cover a booking filed under it."""
    ts, te = _d(trip["start_date"]), _d(trip["end_date"])
    new_s = min(filter(None, [ts, start]))
    new_e = max(filter(None, [te, end]))
    if (new_s, new_e) != (ts, te):
        db.update_trip(conn, trip["id"], start_date=new_s.isoformat(),
                       end_date=new_e.isoformat())


def _refit(conn, trip_id):
    """After a booking moves or is cancelled, set the trip's dates to what is
    still booked. Adding only ever widens (_stretch), so a trip typed in by
    hand keeps its dates until something under it actually changes; this is
    what stops New York still reading "to 13 Dec" after the flights moved to
    the 2nd-6th."""
    spans = [_span(dict(i)) for i in db.trip_items(conn, trip_id)
             if i["status"] != "cancelled"]
    spans = [(s, e) for s, e in spans if s]
    if spans:
        db.update_trip(conn, trip_id, start_date=min(s for s, _ in spans).isoformat(),
                       end_date=max(e for _, e in spans).isoformat())


def when_text(date, time=None):
    """'2026-10-22', '15:10' -> 'Thu 22 Oct, 3:10pm'."""
    d = _d(date)
    if not d:
        return ""
    out = d.strftime("%a %-d %b")
    if time:
        hour, _, minute = time.partition(":")
        hour = int(hour)
        out += f", {hour % 12 or 12}:{minute}{'am' if hour < 12 else 'pm'}"
    return out


MOVES = ("start_date", "start_time", "end_date", "end_time", "place")


def apply(conn, b, source_ref=None, source_desc=None, today=None, sent=None):
    """File one extracted booking. Returns a sentence for Telegram when it
    added, changed or cancelled something, else None (a repeat of a booking
    already on file, or one in the past). `sent` is the email's date, for the
    "Changed 5 Oct" note; a first run reads months-old mail."""
    today = today or datetime.date.today()
    sent = sent or today
    kind = b["kind"]
    direction = b.get("direction") if kind == "flight" else None
    if direction == "none":
        direction = None
    fields = {k: (b.get(k) or None) for k in
              ("title", "provider", "confirmation", "start_date", "start_time",
               "end_date", "end_time", "place", "city", "details")}
    same_conf = db.find_trip_items(conn, b.get("confirmation"))
    match = next((i for i in same_conf if i["kind"] == kind
                  and (kind != "flight" or i["direction"] == direction)), None)

    if b["action"] == "cancel":
        targets = [match] if match else [i for i in same_conf if i["kind"] == kind]
        live = [i for i in targets if i and i["status"] != "cancelled"]
        for i in live:
            db.update_trip_item(conn, i["id"], status="cancelled",
                                change_note=f"Cancelled {sent:%-d %b}")
        if live:
            _refit(conn, live[0]["trip_id"])
            trip = db.get_trip(conn, live[0]["trip_id"])
            return f"Cancelled: {live[0]['title']} ({trip['name'] if trip else 'trip'})."
        return None

    if match:
        changed = {k: fields[k] for k in MOVES
                   if fields[k] and fields[k] != match[k]}
        update = {k: v for k, v in fields.items() if v and v != match[k]}
        if match["status"] == "cancelled" and b["action"] != "change":
            return None                     # an old confirmation, re-read
        if not update:
            return None
        if changed:
            was = when_text(match["start_date"], match["start_time"]) or match["place"]
            update["change_note"] = f"Changed {sent:%-d %b}; was {was}"
            update["status"] = "booked"
        update["source_ref"] = source_ref or match["source_ref"]
        db.update_trip_item(conn, match["id"], **update)
        if not changed:
            return None                     # filled in a detail; nothing moved
        _refit(conn, match["trip_id"])
        now = when_text(update.get("start_date") or match["start_date"],
                        update.get("start_time") or match["start_time"])
        return (f"Changed: {fields['title'] or match['title']} is now {now} "
                f"(was {was}).")

    start, end = _span(fields)
    if not start or end < today:
        return None                         # undated, or already over
    sibling = next((i for i in same_conf if i["status"] != "cancelled"), None)
    trip = db.get_trip(conn, sibling["trip_id"]) if sibling else None
    trip = trip or _pick_trip(conn, start, end, today)
    if trip:
        _stretch(conn, trip, start, end)
        trip_id, trip_name, new_trip = trip["id"], trip["name"], False
    else:
        trip_name = _trip_name({**b, **fields})
        trip_id = db.add_trip(conn, trip_name, start_date=start.isoformat(),
                              end_date=end.isoformat())
        new_trip = True
    db.add_trip_item(conn, trip_id=trip_id, kind=kind, direction=direction,
                     status="booked", source_ref=source_ref,
                     source_desc=source_desc, **fields)
    when = when_text(fields["start_date"], fields["start_time"])
    return (f"Added {fields['title']}, {when}, to "
            + (f"a new trip: {trip_name}." if new_trip else f"{trip_name}."))


def scan(conn, days=2, today=None, extract_fn=None, search_fn=None, read_fn=None):
    """Read booking-looking mail from the last `days` and file what's in it.
    Returns the list of sentences for what changed."""
    import email_scan
    today = today or datetime.date.today()
    extract_fn = extract_fn or extract
    search_fn = search_fn or (lambda d: email_scan.search_subjects(SUBJECT_WORDS, days=d))
    read_fn = read_fn or (lambda mid: email_scan.read(mid, everywhere=True))
    seen = db.travel_reviewed(conn)
    news = []
    for m in search_fn(days):
        if m["id"] in seen:
            continue
        if not looks_like_travel(m["from"], m["subject"]):
            db.mark_travel_reviewed(conn, m["id"], "skipped")
            continue
        full = read_fn(m["id"])
        if not full:
            continue
        bookings = extract_fn(full, today.isoformat())
        desc = f"{m['from']}: {m['subject']}"[:200]
        for b in bookings:
            line = apply(conn, b, source_ref=m["id"], source_desc=desc, today=today,
                         sent=_d(m.get("date")))
            if line:
                news.append(line)
        db.mark_travel_reviewed(conn, m["id"], f"{len(bookings)} booking(s)")
        seen.add(m["id"])
    db.set_kv(conn, "travel_scanned_at",
              datetime.datetime.now().astimezone().isoformat(timespec="minutes"))
    after_change(conn, today)
    return news


# ------------------------------------------------------------------ reading

def _nights(start, end):
    d = start
    while d < end:
        yield d
        d += datetime.timedelta(days=1)


def _clashing(stays):
    """The stays that share a night with another stay."""
    out = []
    for a in stays:
        for b in stays:
            if a is b:
                continue
            a0, a1, b0, b1 = (_d(a["start_date"]), _d(a["end_date"]),
                              _d(b["start_date"]), _d(b["end_date"]))
            if a0 and a1 and b0 and b1 and a0 < b1 and b0 < a1:
                out.append(a)
                break
    return out


def _double_booked(stays):
    """Two places booked for the same night, which is usually a switch where
    the first booking was never cancelled. A hotel switch where the old
    booking was never cancelled is the usual cause."""
    by_night = {}
    for s in stays:
        ss, se = _d(s["start_date"]), _d(s["end_date"])
        if ss and se:
            for n in _nights(ss, se):
                by_night.setdefault(n, []).append(s["title"])
    clash = sorted(n for n, names in by_night.items() if len(names) > 1)
    if not clash:
        return None
    names = " and ".join(dict.fromkeys(by_night[clash[0]]))
    nights = ", ".join(n.strftime("%a %-d %b") for n in clash[:3])
    return f"{names} are both booked for {nights}. Cancel one?"


def view(conn, trip, today=None):
    """One trip with its bookings and the checklist that says what's missing.

    checklist: [(label, ok, text)] where ok is True (booked), False (missing),
    or None (not needed). Cancelled bookings are listed but never count."""
    today = today or datetime.date.today()
    items = db.trip_items(conn, trip["id"])
    live = [i for i in items if i["status"] != "cancelled"]
    start, end = _d(trip["start_date"]), _d(trip["end_date"]) or _d(trip["start_date"])
    checklist = []

    def flight_line(label, direction):
        got = [i for i in live if i["kind"] == "flight" and i["direction"] == direction]
        if got:
            checklist.append((label, True, "; ".join(flight_text(i) for i in got)))
        elif trip["no_flight"]:
            checklist.append((label, None, "not needed"))
        else:
            checklist.append((label, False, "not booked yet"))

    flight_line("Flight there", "out")
    stays = [i for i in live if i["kind"] == "stay"]
    if trip["no_stay"]:
        checklist.append(("Place to stay", None, "not needed"))
    elif start and end and end > start:
        covered = set()
        for s in stays:
            ss, se = _d(s["start_date"]), _d(s["end_date"])
            if ss and se:
                covered.update(_nights(ss, se))
        missing = [n for n in _nights(start, end) if n not in covered]
        if not stays:
            checklist.append(("Place to stay", False, "not booked yet"))
        elif missing:
            nights = ", ".join(n.strftime("%a %-d %b") for n in missing[:4])
            more = f" and {len(missing) - 4} more" if len(missing) > 4 else ""
            checklist.append(("Place to stay", False,
                              f"nothing booked for the night of {nights}{more}"))
        else:
            checklist.append(("Place to stay", True, " + ".join(s["title"] for s in stays)))
    elif stays:
        checklist.append(("Place to stay", True, " + ".join(s["title"] for s in stays)))
    elif any(i["kind"] == "flight" for i in live):
        # Only the flight there is known so far, so the trip looks one day
        # long; nobody flies somewhere without needing a bed.
        checklist.append(("Place to stay", False, "not booked yet"))
    flight_line("Flight home", "back")
    double = _double_booked(stays)
    if double:
        checklist.append(("Double-booked", False, double))

    days_away = (start - today).days if start else None
    return {"trip": trip, "bookings": items, "checklist": checklist,
            "clashing": _clashing(stays) if double else [],
            "start": start, "end": end, "days_away": days_away,
            "past": bool(end and end < today),
            "missing": [c for c in checklist if c[1] is False]}


def trips(conn, today=None):
    """(upcoming, past) lists of view()s. Upcoming soonest first."""
    today = today or datetime.date.today()
    views = [view(conn, t, today) for t in db.list_trips(conn)]
    upcoming = [v for v in views if not v["past"]]
    past = sorted((v for v in views if v["past"]), key=lambda v: v["start"], reverse=True)
    return upcoming, past


def gmail_link(message_id):
    if not message_id:
        return None
    mid = message_id.strip().strip("<>")
    return "https://mail.google.com/mail/u/0/#search/" + urllib.parse.quote(f"rfc822msgid:{mid}")


def date_range(start, end):
    if not start:
        return "dates unknown"
    if not end or end == start:
        return start.strftime("%a %-d %b %Y")
    if start.year != end.year:
        return f"{start:%a %-d %b %Y} – {end:%a %-d %b %Y}"
    return f"{start:%a %-d %b} – {end:%a %-d %b %Y}"


def item_line(i):
    bits = [i["title"]]
    when = when_text(i["start_date"], i["start_time"])
    if i["kind"] == "flight" and when:
        bits.append(flight_text(i))
    elif when:
        until = when_text(i["end_date"], i["end_time"])
        bits.append(f"{when} → {until}" if until and until != when else when)
    if i["place"] and i["place"] not in i["title"]:
        bits.append(i["place"])
    if i["confirmation"]:
        bits.append(f"confirmation {i['confirmation']}")
    if i["details"]:
        bits.append(i["details"])
    line = " · ".join(bits)
    if i["status"] == "cancelled":
        line = f"CANCELLED: {line}"
    if i["change_note"]:
        line += f" ({i['change_note']})"
    return line


def as_text(conn, today=None, include_past=False):
    """Plain text for `cos trips` and the notes file."""
    upcoming, past = trips(conn, today)
    out = []
    for v in upcoming + (past[:5] if include_past else []):
        t = v["trip"]
        out.append(f"## {t['name']} · {date_range(v['start'], v['end'])} (trip {t['id']})")
        for label, ok, text in v["checklist"]:
            mark = "✅" if ok else ("—" if ok is None else "⚠️")
            out.append(f"- {mark} {label}: {text}")
        for i in v["bookings"]:
            out.append(f"- {i['kind']}: {item_line(i)}")
        if t["notes"]:
            out.append(f"- notes: {t['notes']}")
        out.append("")
    return "\n".join(out).strip() or "No upcoming trips on file."


def write_notes(conn, today=None):
    """~/ai-memory/travel.md, so the Telegram bot (and any agent) can answer
    "when's my flight" without searching email. Rewritten whole after every
    change; never edited by hand."""
    stamp = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")
    body = (f"# Upcoming travel\n\n"
            f"Generated by the Chief of Staff app ({stamp}) from booking emails "
            f"and anything added by hand. Do not edit this file: change trips in "
            f"the app's Travel tab or with `~/code/life-admin/cos trips` / "
            f"`trip-add` / `trip-set` / `trip-item-add`. Checked against email "
            f"every evening at 5pm.\n\n{as_text(conn, today)}\n")
    try:
        os.makedirs(os.path.dirname(NOTES_PATH), exist_ok=True)
        with open(NOTES_PATH, "w") as f:
            f.write(body)
    except OSError:
        pass                                # the app works without the file


def heads_up(conn, today=None, within=7):
    """Sentences for trips starting within `within` days that still have a gap.
    Sent with the evening scan so a missing hotel is noticed in time."""
    upcoming, _ = trips(conn, today)
    out = []
    for v in upcoming:
        if v["days_away"] is None or not 0 <= v["days_away"] <= within or not v["missing"]:
            continue
        gaps = "; ".join(f"{label.lower()}: {text}" for label, _, text in v["missing"])
        when = "today" if v["days_away"] == 0 else (
            "tomorrow" if v["days_away"] == 1 else f"in {v['days_away']} days")
        out.append(f"{v['trip']['name']} starts {when}, and {gaps}.")
    return out


# ------------------------------------------------------------------ flights
#
# Alex, 2026-10-26: the Travel page "needs to show exact flight details.
# Airline, takeoff time, arrival time. Both legs", the same in his app and
# Sam's (one set of templates, so it is), and every upcoming flight on the
# shared calendar with those details.

# Times on a ticket are local to each airport, so a flight's calendar event
# needs both ends' time zones: SFO 8:26am -> ORD 4:06pm is 4h40m, not 7h40m.
# An airport missing here is treated as Pacific; add it when one shows up.
_ZONES = {
    "America/Los_Angeles": "SFO OAK SJC LAX BUR LGB SNA ONT SAN PSP SMF SBA MRY FAT "
                           "STS RNO SEA PDX GEG LAS",
    "America/Phoenix": "PHX TUS",
    "America/Denver": "DEN SLC ABQ BOI BZN JAC ASE EGE HDN MTJ",
    "America/Chicago": "ORD MDW DFW DAL IAH HOU AUS SAT MSP STL MCI MSY BNA MEM MKE "
                       "OMA OKC TUL",
    "America/New_York": "JFK LGA EWR BOS DCA IAD BWI PHL PIT CLT ATL MIA FLL TPA "
                        "MCO RDU CLE CMH CVG IND ORD BDL PVD BUF ALB SYR RIC ORF "
                        "SAV CHS PBI RSW BTV PWM MHT",
    "Pacific/Honolulu": "HNL OGG KOA LIH",
    "America/Anchorage": "ANC",
    "America/Toronto": "YYZ YOW YUL",
    "America/Vancouver": "YVR",
    "America/Mexico_City": "MEX",
    "America/Cancun": "CUN",
    "Europe/London": "LHR LGW",
    "Europe/Paris": "CDG",
    "Europe/Amsterdam": "AMS",
    "Europe/Berlin": "FRA MUC BER",
    "Europe/Rome": "FCO",
    "Europe/Madrid": "MAD BCN",
    "Europe/Dublin": "DUB",
    "Asia/Tokyo": "NRT HND",
}
AIRPORT_TZ = {code: tz for tz, codes in _ZONES.items() for code in codes.split()}
DEFAULT_TZ = "America/Los_Angeles"

FLIGHT_NUMBER = re.compile(r"\b([A-Z]{2}|[A-Z]\d|\d[A-Z]) ?(\d{1,4})\b")
AIRPORT = re.compile(r"\b[A-Z]{3}\b")


def clock(time):
    """'15:10' -> '3:10pm'."""
    if not time:
        return ""
    hour, _, minute = time.partition(":")
    hour = int(hour)
    return f"{hour % 12 or 12}:{minute}{'am' if hour < 12 else 'pm'}"


def flight(i):
    """The parts of a flight row worth showing: airline, flight numbers,
    from / to airports, takeoff and landing (local times), and the day."""
    airports = AIRPORT.findall(i["place"] or "") or AIRPORT.findall(i["title"] or "")
    numbers = [f"{a} {n}" for a, n in FLIGHT_NUMBER.findall(i["details"] or "")]
    airline = i["provider"] or (i["title"] or "").split(" ")[0]
    lands_later = (i["end_date"] and i["start_date"] and i["end_date"] != i["start_date"])
    return {
        "airline": airline, "numbers": list(dict.fromkeys(numbers)),
        "from": airports[0] if airports else "", "to": airports[-1] if len(airports) > 1 else "",
        "via": airports[1:-1],
        "day": _d(i["start_date"]).strftime("%a %-d %b") if _d(i["start_date"]) else "",
        "departs": clock(i["start_time"]), "arrives": clock(i["end_time"]),
        "arrives_day": _d(i["end_date"]).strftime("%a %-d %b") if lands_later else "",
    }


def flight_text(i, with_day=True):
    """'Fri 30 Oct · United UA 335 · SFO 8:26am → ORD 4:06pm'."""
    f = flight(i)
    who = " ".join(filter(None, [f["airline"], ", ".join(f["numbers"])]))
    leave = " ".join(filter(None, [f["from"], f["departs"]]))
    land = " ".join(filter(None, [f["to"], f["arrives"]]))
    if f["arrives_day"] and land:
        land += f" ({f['arrives_day']})"
    route = f"{leave} → {land}" if land else leave
    if f["via"]:
        route += f", via {', '.join(f['via'])}"
    return " · ".join(filter(None, [f["day"] if with_day else "", who, route]))


# ------------------------------------------------- flights on the calendar
#
# Every upcoming flight is an event on the shared calendar, so it's on both
# phones. The event's UID is trip-item-<id>@life-admin: the booking row is
# all the bookkeeping there is, and an event whose booking is gone is found
# by its UID and removed. What was last written is kept in kv
# (flight_cal:<id>), so a flight is only rewritten when it actually changes,
# and one deleted on a phone stays deleted until the flight itself changes.

FLIGHT_UID = re.compile(r"^trip-item-(\d+)@life-admin$")


def flight_uid(item_id):
    return f"trip-item-{item_id}@life-admin"


def flight_event(i):
    """The calendar event for a flight row: title, place, notes, when."""
    f = flight(i)
    title = f"✈️ {flight_text(i, with_day=False)}"
    notes = [f"{i['title']}. Times are local to each airport."]
    if i["confirmation"]:
        notes.append(f"Confirmation {i['confirmation']}")
    if i["details"]:
        notes.append(i["details"])
    notes.append("Added by the Chief of Staff app from the booking email; "
                 "it changes here when the flight does.")
    when = {"start_date": i["start_date"], "start_time": i["start_time"],
            "end_date": i["end_date"] or i["start_date"], "end_time": i["end_time"]}
    if i["start_time"]:
        when["start_tz"] = AIRPORT_TZ.get(f["from"], DEFAULT_TZ)
        when["end_tz"] = AIRPORT_TZ.get(f["to"] or f["from"], DEFAULT_TZ)
    if not i["start_time"] or not i["end_time"]:
        when["end_time"] = None
    return {"title": title, "place": f"{f['from']} airport" if f["from"] else None,
            "notes": "\n".join(notes), "when": when}


def _row_times(when):
    """The event's times as the Social/Calendar mirror stores them: local to
    the Mac (cal._parse_dt turns UTC into local), so the next read of the
    calendar finds the row already right and doesn't call it "moved"."""
    import cal
    import zoneinfo
    if not when["start_time"]:
        return {"start_date": when["start_date"], "start_time": None,
                "end_date": when["end_date"], "end_time": None, "all_day": 1}
    here = zoneinfo.ZoneInfo(cal.LOCAL_TZ)
    start = cal._aware(when["start_date"], when["start_time"], when.get("start_tz")).astimezone(here)
    if when["end_time"]:
        end = cal._aware(when["end_date"], when["end_time"], when.get("end_tz")).astimezone(here)
        if end <= start:
            end += datetime.timedelta(days=1)
    else:
        end = start + datetime.timedelta(hours=1)
    return {"start_date": start.date().isoformat(), "start_time": start.strftime("%H:%M"),
            "end_date": end.date().isoformat(), "end_time": end.strftime("%H:%M"),
            "all_day": 0}


def _all_flights(conn):
    return conn.execute("SELECT * FROM trip_items WHERE kind = 'flight'").fetchall()


def sync_calendar(conn, today=None, cal_mod=None, collection=None):
    """Put upcoming flights on the shared calendar, update ones that changed,
    and take off cancelled or deleted ones. Returns sentences for the log.
    Past flights are left alone either way."""
    import social
    if cal_mod is None:
        if not os.environ.get("ICLOUD_APP_PASSWORD"):
            return []
        import cal as cal_mod
    today = (today or datetime.date.today()).isoformat()
    rows = {r["cal_key"]: r for r in db.list_social(conn, since=today)
            if FLIGHT_UID.match(r["cal_key"] or "")}
    url = None
    done = []
    for i in _all_flights(conn):
        uid = flight_uid(i["id"])
        row = rows.pop(uid, None)
        key = f"flight_cal:{i['id']}"
        if (i["end_date"] or i["start_date"] or "") < today:
            continue                # flown: the calendar keeps it as it was
        if i["status"] == "cancelled":
            if row:
                cal_mod.delete_event(row["cal_href"])
                db.delete_social(conn, row["id"])
                done.append(f"took {i['title']} off the calendar")
            db.set_kv(conn, key, "")
            continue
        ev = flight_event(i)
        sig = json.dumps(ev, sort_keys=True, ensure_ascii=False)
        last = db.get_kv(conn, key)
        if row and sig == last:
            continue
        if not row and last and sig == last:
            continue                # deleted on a phone; stays deleted
        fields = {"title": ev["title"], "place": ev["place"], **_row_times(ev["when"])}
        if row:
            etag = cal_mod.update_event(row["cal_href"], title=ev["title"],
                                        place=ev["place"] or "", when=ev["when"],
                                        notes=ev["notes"])
            db.update_social(conn, row["id"], cal_etag=etag, **fields)
            done.append(f"updated {i['title']} on the calendar")
        else:
            url = url or collection or social._collection(conn)
            try:
                _, href, etag = cal_mod.create_event(url, ev["title"], place=ev["place"],
                                                     notes=ev["notes"], uid=uid, **ev["when"])
            except cal_mod.CalendarConflict:
                # Already there (written, then the row was lost): rewrite it.
                href = url.rstrip("/") + f"/{uid}.ics"
                etag = cal_mod.update_event(href, title=ev["title"], place=ev["place"] or "",
                                            when=ev["when"], notes=ev["notes"])
            db.add_social(conn, cal_key=uid, source="calendar", cal_href=href,
                          cal_etag=etag, repeats=0, who="both", who_by_hand=1,
                          social=0, social_by_hand=1, confirmation=i["confirmation"],
                          source_desc="a flight, from Travel", **fields)
            done.append(f"put {i['title']} on the calendar")
        db.set_kv(conn, key, sig)
    for row in rows.values():       # its booking was deleted
        cal_mod.delete_event(row["cal_href"])
        db.delete_social(conn, row["id"])
        done.append(f"took {row['title']} off the calendar (booking removed)")
    return done


def after_change(conn, today=None):
    """Everything that follows a change to trips: the notes file, and the
    flights on the shared calendar. A calendar that can't be reached is
    logged, never raised: the change itself is already saved, and the next
    change (or the 5pm scan) tries the calendar again."""
    write_notes(conn, today)
    try:
        for line in sync_calendar(conn, today):
            db.write_log(conn, "travel", line)
    except Exception as exc:                    # noqa: BLE001 - logged, retried
        db.write_log(conn, "travel", f"couldn't update flights on the calendar: {exc}")
