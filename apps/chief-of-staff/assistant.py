"""The in-app assistant behind the Tell Claude boxes, Alex's and Sam's.

Sam doesn't use Alex's Telegram bot, and shouldn't: it is a full Claude
session on his Mac with his email, budget, to-dos and 1Password sign-ins. So
her box talks to this instead (2026-10-19), and Alex's does too since he
asked for answers in the box rather than in Telegram: a Claude tool-use loop run inside the
app, whose only tools are the shared calendar, Social and Travel. She sees
"Working on it…", then the answer on the page ("Done: moved Dinner with
Marco to 7:30"); if her request is unclear it asks one question in the same
box, and her reply continues the same conversation (assistant_chats).

Every change is written to the activity log. Sam's are also sent to
Alex on Telegram in one line (his own are not), which he asked for: he should always know what changed on the
shared calendar.

Sam's own bot (~/code/sam-bot, 2026-11-19) reaches the shared calendar
through this same function: it signs in as her and posts to /assistant/ask, so
it has exactly her limits here and Alex gets the same Telegram line.
"""
import datetime
import json
import os

import db
import social
import travel

MODEL = os.environ.get("LIFE_ASSISTANT_MODEL", "claude-opus-5-5")
CHAT_MINUTES = 30            # a box used again after this starts a new chat
MAX_ROUNDS = 12              # tool calls per request, as a backstop
NAMES = {"sam": "Sam", "alex": "Alex"}

SYSTEM = """You are the assistant inside the Chief of Staff app that Alex and \
Sam use for their shared life in San Francisco. You are talking to {name}. \
Today is {today}.

You can read and change three things, and nothing else:
- Their shared iCloud calendar ("Family Calendar"). Changes show on both \
their phones within a minute.
- The Social tab: the plans on that calendar plus reservations from email, each \
marked whose it is (both / sam / alex), and whether it counts as a plan.
- The Travel tab: trips and what's booked for each (flights, places to stay).

How to work:
- Look before you change: list the calendar or trips to find the right entry \
and its id. Use the page context to resolve "this", "that day", "the shower".
- When the request is clear, just do it. When it is genuinely ambiguous (two \
events match, no date given), ask ONE short question instead of guessing.
- Delete only when asked to delete or cancel something. Moving an event keeps \
its length unless told otherwise.
- Repeating events can't be changed here; say to change them on a phone.
- If something is outside what you can do (email, buying, other calendars), \
say so plainly in one sentence.

Reply in one or two short, plain sentences saying exactly what you changed, \
with the day and time ("Done: moved Dinner with Marco and Lena to Sat 24 Oct, \
7:30–9:30pm."), or your one question. No lists, no markdown."""


def _s(kind="string", **kw):
    return {"type": kind, **kw}


_DATE = _s(description="YYYY-MM-DD")
_TIME = _s(description="HH:MM, 24-hour")
_WHO = _s(enum=list(db.WHO), description="whose plan: both, sam or alex")

TOOLS = [
    {"name": "list_calendar",
     "description": "Everything on the shared calendar from a date, with ids, "
                    "whose it is, and whether it is a social plan.",
     "input_schema": {"type": "object", "properties": {
         "start_date": _DATE, "days": _s("integer", description="how many days, max 120")},
         "required": ["start_date", "days"]}},
    {"name": "add_event",
     "description": "Put a new event on the shared calendar. No start_time = all day.",
     "input_schema": {"type": "object", "properties": {
         "title": _s(), "date": _DATE, "start_time": _TIME, "end_time": _TIME,
         "end_date": _s(description="last day, for an all-day event over several days"),
         "place": _s(), "who": _WHO},
         "required": ["title", "date"]}},
    {"name": "change_event",
     "description": "Change an event's name, date, times or place, on the calendar "
                    "itself. Give only what changes; moving keeps its length.",
     "input_schema": {"type": "object", "properties": {
         "id": _s("integer"), "title": _s(), "date": _DATE, "start_time": _TIME,
         "end_time": _TIME, "end_date": _DATE, "all_day": _s("boolean"),
         "place": _s(description="empty string clears it")},
         "required": ["id"]}},
    {"name": "delete_event",
     "description": "Delete an event from the shared calendar (both phones). "
                    "Only when asked to delete or cancel it.",
     "input_schema": {"type": "object", "properties": {"id": _s("integer")},
                      "required": ["id"]}},
    {"name": "mark_plan",
     "description": "App-only notes on an event (not written to the calendar): "
                    "whose it is, whether it counts as a social plan, cancelled "
                    "(kept on the calendar), details like party size.",
     "input_schema": {"type": "object", "properties": {
         "id": _s("integer"), "who": _WHO, "is_plan": _s("boolean"),
         "cancelled": _s("boolean"), "details": _s()},
         "required": ["id"]}},
    {"name": "list_trips",
     "description": "Upcoming trips with ids, each booking with its id, and what's "
                    "not booked yet.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "add_trip",
     "description": "Start a trip with nothing booked yet.",
     "input_schema": {"type": "object", "properties": {
         "name": _s(), "start_date": _DATE, "end_date": _DATE}, "required": ["name"]}},
    {"name": "update_trip",
     "description": "Change a trip: name, dates, notes, or say no flight / no place "
                    "to stay is needed (driving, staying with family).",
     "input_schema": {"type": "object", "properties": {
         "id": _s("integer"), "name": _s(), "start_date": _DATE, "end_date": _DATE,
         "notes": _s(), "no_flight_needed": _s("boolean"),
         "no_stay_needed": _s("boolean")}, "required": ["id"]}},
    {"name": "add_booking",
     "description": "Add something booked outside email to a trip.",
     "input_schema": {"type": "object", "properties": {
         "trip_id": _s("integer"), "kind": _s(enum=list(db.ITEM_KINDS)), "title": _s(),
         "start_date": _DATE, "start_time": _TIME, "end_date": _DATE, "end_time": _TIME,
         "confirmation": _s(), "place": _s(), "details": _s(),
         "direction": _s(enum=["out", "back", "other"],
                         description="flights: out = leaving home, back = returning")},
         "required": ["trip_id", "kind", "title"]}},
    {"name": "set_booking",
     "description": "Mark a trip booking cancelled, or booked again.",
     "input_schema": {"type": "object", "properties": {
         "id": _s("integer"), "cancelled": _s("boolean")}, "required": ["id", "cancelled"]}},
]


# ------------------------------------------------------------------ tools

class ToolError(Exception):
    pass


def _date(value, name="date"):
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except (TypeError, ValueError):
        raise ToolError(f"{name} must be YYYY-MM-DD, got {value!r}")


def _event(conn, event_id):
    row = db.get_social(conn, int(event_id))
    if not row:
        raise ToolError(f"No event #{event_id}; list the calendar for ids.")
    return row


def _say(row):
    return f"{row['title']} ({social.when_line(row)})"


def run_tool(conn, name, args, changes, user="sam"):
    """Do one tool call. Returns text for the model; appends a sentence to
    `changes` for anything that changed."""
    if name == "list_calendar":
        start = _date(args["start_date"], "start_date")
        end = (datetime.date.fromisoformat(start)
               + datetime.timedelta(days=min(int(args.get("days") or 14), 120))).isoformat()
        out = []
        for r in db.list_social(conn, since=start):
            if (r["start_date"] or "") > end:
                break
            whose = social.WHO_LABEL[r["who"]] if r["social"] else "not a plan"
            bits = [f"#{r['id']}", social.when_line(r), r["title"]]
            if r["place"]:
                bits.append(social.short_place(r["place"]))
            flags = [whose] + [f for f, on in (
                ("CANCELLED", r["status"] == "cancelled"),
                ("not on the calendar", r["source"] != "calendar"),
                ("repeating", r["repeats"])) if on]
            out.append(" · ".join(bits) + f" [{', '.join(flags)}]")
        return "\n".join(out) or "Nothing in that window."

    if name == "add_event":
        when = social.when_fields(_date(args["date"]), args.get("start_time"),
                                  _date(args["end_date"], "end_date") if args.get("end_date") else None,
                                  args.get("end_time"))
        event_id = social.add_to_calendar(conn, args["title"].strip(), when,
                                          place=args.get("place") or None,
                                          who=args.get("who") or "both")
        row = db.get_social(conn, event_id)
        changes.append(f"added {_say(row)} to the calendar")
        return f"Added #{event_id}: {_say(row)}."

    if name == "change_event":
        row = _event(conn, args["id"])
        if row["source"] != "calendar":
            raise ToolError("That one isn't on the calendar (it came from email).")
        when = None
        if any(args.get(k) for k in ("date", "start_time", "end_time", "end_date")) or args.get("all_day"):
            when = social.moved_when(row, _date(args["date"]) if args.get("date") else None,
                                     args.get("start_time"),
                                     _date(args["end_date"], "end_date") if args.get("end_date") else None,
                                     args.get("end_time"), bool(args.get("all_day")))
        before = _say(row)
        try:
            changed = social.edit_on_calendar(conn, row, title=args.get("title"),
                                              place=args.get("place"), when=when)
        except RuntimeError as exc:
            raise ToolError(str(exc))
        if not changed:
            return "Nothing to change; it already says that."
        after = db.get_social(conn, row["id"])
        if after["title"] == row["title"]:
            changes.append(f"moved {row['title']} from {social.when_line(row)} "
                           f"to {social.when_line(after)}" if when else
                           f"changed the place for {_say(after)}")
        else:
            changes.append(f"changed {before} to {_say(after)}")
        return f"Now: {_say(after)}."

    if name == "delete_event":
        row = _event(conn, args["id"])
        try:
            if row["source"] == "calendar":
                social.delete_from_calendar(conn, row)
            else:
                db.delete_social(conn, row["id"])
                social.write_notes(conn)
        except RuntimeError as exc:
            raise ToolError(str(exc))
        changes.append(f"deleted {_say(row)}")
        return f"Deleted {_say(row)}."

    if name == "mark_plan":
        row = _event(conn, args["id"])
        fields, said = {}, []
        if args.get("who") in db.WHO:
            fields.update(who=args["who"], who_by_hand=1)
            said.append(f"marked {social.WHO_LABEL[args['who']].lower()}")
        if args.get("is_plan") is not None:
            fields.update(social=1 if args["is_plan"] else 0, social_by_hand=1)
            said.append("counted as a plan" if args["is_plan"] else "taken off Social")
        if args.get("cancelled") is not None:
            fields.update(status="cancelled" if args["cancelled"] else "on",
                          change_note=f"Cancelled {datetime.date.today():%-d %b} "
                                      f"({NAMES[user]})" if args["cancelled"] else None)
            said.append("marked cancelled" if args["cancelled"] else "back on")
        if args.get("details") is not None:
            fields["details"] = args["details"] or None
            said.append("noted details")
        if not fields:
            return "Nothing to change."
        db.update_social(conn, row["id"], **fields)
        social.write_notes(conn)
        changes.append(f"{_say(row)}: {', '.join(said)}")
        return "Done."

    if name == "list_trips":
        return travel.as_text(conn)

    if name == "add_trip":
        start = _date(args["start_date"], "start_date") if args.get("start_date") else None
        end = _date(args["end_date"], "end_date") if args.get("end_date") else start
        trip_id = db.add_trip(conn, args["name"], start_date=start, end_date=end)
        travel.after_change(conn)
        changes.append(f"added a trip: {args['name']} ({travel.date_range(travel._d(start), travel._d(end))})")
        return f"Added trip {trip_id}."

    if name == "update_trip":
        trip = db.get_trip(conn, int(args["id"]))
        if not trip:
            raise ToolError(f"No trip {args['id']}; list trips for ids.")
        fields = {k: args[k] for k in ("name", "notes") if args.get(k)}
        for k in ("start_date", "end_date"):
            if args.get(k):
                fields[k] = _date(args[k], k)
        for flag, col in (("no_flight_needed", "no_flight"), ("no_stay_needed", "no_stay")):
            if args.get(flag) is not None:
                fields[col] = 1 if args[flag] else 0
        db.update_trip(conn, trip["id"], **fields)
        travel.after_change(conn)
        said = ", ".join(f"{k.replace('_', ' ')}: {'yes' if v == 1 else ('no' if v == 0 else v)}"
                         for k, v in fields.items())
        changes.append(f"updated the {trip['name']} trip ({said})")
        return "Done."

    if name == "add_booking":
        trip = db.get_trip(conn, int(args["trip_id"]))
        if not trip:
            raise ToolError(f"No trip {args['trip_id']}; list trips for ids.")
        dates = {k: _date(args[k], k) for k in ("start_date", "end_date") if args.get(k)}
        item_id = db.add_trip_item(
            conn, trip_id=trip["id"], kind=args["kind"], title=args["title"], status="booked",
            direction=args.get("direction") if args["kind"] == "flight" else None,
            start_time=args.get("start_time"), end_time=args.get("end_time"),
            confirmation=args.get("confirmation"), place=args.get("place"),
            details=args.get("details"), source_desc=f"added by {NAMES[user]} in the app",
            **dates)
        travel.after_change(conn)
        changes.append(f"added {args['title']} to the {trip['name']} trip")
        return f"Added booking #{item_id}."

    if name == "set_booking":
        item = db.get_trip_item(conn, int(args["id"]))
        if not item:
            raise ToolError(f"No booking #{args['id']}.")
        cancelled = bool(args["cancelled"])
        db.update_trip_item(conn, item["id"], status="cancelled" if cancelled else "booked",
                            change_note=f"Cancelled {datetime.date.today():%-d %b} "
                                        f"({NAMES[user]})" if cancelled else None)
        travel.after_change(conn)
        changes.append(f"marked {item['title']} {'cancelled' if cancelled else 'booked again'}")
        return "Done."

    raise ToolError(f"Unknown tool {name}.")


# ------------------------------------------------------------------ the loop

def _call(messages, system):
    import anthropic
    return anthropic.Anthropic().beta.messages.create(
        model=MODEL,
        max_tokens=16000,
        system=system,
        tools=TOOLS,
        messages=messages,
        thinking={"type": "adaptive"},
        # Low effort: she is waiting on the page, and these are lookups and
        # small edits, not hard reasoning.
        output_config={"effort": "low"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
    )


def _plain(content):
    """API content blocks -> JSON-safe dicts, kept whole (thinking blocks
    must go back to the API unchanged on the next turn)."""
    return [b.model_dump(exclude_none=True) if hasattr(b, "model_dump") else b
            for b in content]


def ask(conn, user, text, context=None, chat_id=None, call=None, notify=None,
        via="in the app"):
    """One message from the box (or from Sam's bot: via="via her bot").
    Returns {"reply", "chat_id", "changed"}."""
    call = call or _call
    chat = db.get_chat(conn, chat_id, user) if chat_id else None
    if chat:
        age = datetime.datetime.now() - datetime.datetime.fromisoformat(chat["updated_at"][:19])
        if age > datetime.timedelta(minutes=CHAT_MINUTES):
            chat = None
    messages = json.loads(chat["messages"]) if chat else []
    note = f"(On the page: {context})\n\n" if context else ""
    messages.append({"role": "user", "content": note + text})
    system = SYSTEM.format(name=NAMES.get(user, user),
                           today=datetime.date.today().strftime("%A %-d %B %Y"))
    changes, reply = [], None
    for _ in range(MAX_ROUNDS):
        response = call(messages, system)
        messages.append({"role": "assistant", "content": _plain(response.content)})
        if response.stop_reason == "refusal":
            reply = "Sorry, I can't help with that one."
            break
        uses = [b for b in response.content if b.type == "tool_use"]
        if not uses:
            reply = " ".join(b.text for b in response.content if b.type == "text").strip()
            break
        results = []
        for use in uses:
            try:
                out, error = run_tool(conn, use.name, dict(use.input), changes, user), False
            except ToolError as exc:
                out, error = f"Error: {exc}", True
            except Exception as exc:            # noqa: BLE001 - e.g. iCloud refused
                out, error = f"Error: {exc}", True
            results.append({"type": "tool_result", "tool_use_id": use.id,
                            "content": out, **({"is_error": True} if error else {})})
        messages.append({"role": "user", "content": results})
    else:
        reply = "That took more steps than I expected; check the page to see what changed."
    chat_id = db.save_chat(conn, user, json.dumps(messages), chat["id"] if chat else None)
    if changes:
        who = NAMES.get(user, user)
        for line in changes:
            db.write_log(conn, "assistant", f"{who}: {line}")
        if user != "alex":
            try:
                (notify or _telegram)(f"📅 {who} ({via}): " + "; ".join(changes) + ".")
            except Exception:                   # noqa: BLE001 - the change stands
                pass
    return {"reply": reply or "Done.", "chat_id": chat_id, "changed": bool(changes)}


def _telegram(text):
    from cos import telegram_send
    telegram_send(text)


def recent(conn, limit=5):
    """The last few changes made through the assistant, for under the box."""
    return db.log_of(conn, "assistant", limit)
