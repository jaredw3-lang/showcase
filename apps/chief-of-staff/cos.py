"""The Chief of Staff list from the command line -- what the Telegram bot on the
Mac mini (@Alex_macmini_bot, ~/code/macmini-bot) runs to read and change it.

    ./cos list [open|today|week|overdue|undated|stale|done] [--area money]
    ./cos find water bill
    ./cos show 12
    ./cos add "pay the water bill by friday #money"   (same parser as the add box)
    ./cos done 12 | reopen 12 | drop 12
    ./cos defer 12 friday       (moves the date; counts the push)
    ./cos snooze 12 "next week"
    ./cos edit 12 --title "..." --date friday --area money --notes "..."
                                (--due friday = a hard deadline; --hard / --soft flip it)
    ./cos inbox                 (email suggestions waiting for a yes/no)
    ./cos accept 4 | dismiss 4
    ./cos scan [--days 2]       (email scan now)
    ./cos events [--days 7]     (calendar)
    ./cos trips [--past]        (upcoming travel: what's booked, what's missing)
    ./cos travel-scan [--days 2] [--notify]
                                (read booking emails into Travel; 5pm daily from cron.sh)
    ./cos trip-add "Chicago" "oct 22" "oct 25"
    ./cos trip-set 3 --name "..." --start ... --end ... --no-flight --no-stay --notes "..."
    ./cos trip-item-add 3 stay "Lakeview Hotel" --start "oct 22" --end "oct 25" --conf 123
                                (also --start-time --end-time --place --details --direction out|back)
    ./cos trip-item-drop 17 | trip-drop 3
    ./cos social                (plans with friends: [Both] / [Sam] / [Alex])
    ./cos social-scan [--notify] [--no-email]
                                (shared calendar hourly; + reservation/ticket emails at 5pm)
    ./cos social-add "nov 6" Dinner at Juniper --time 19:30 --place "..." --who both
    ./cos social-set 12 --who sam | --hide | --show | --cancel | --on | --details "..."
    ./cos social-drop 12        (email / hand entries; calendar ones: cal-drop)
    ./cos social-push 12        (put an email / hand entry on the shared calendar)
    ./cos cal [--date friday] [--days 14]   (everything on the shared calendar, by day)
    ./cos cal-add "nov 6" Dinner at Juniper --time 19:30 [--end-time 21:30] --place "..." --who both
    ./cos cal-add "dec 18" Tahoe --all-day --end "dec 21"
    ./cos cal-set 12 --date saturday --time 19:00 --title "..." --place "..." --who sam
    ./cos cal-drop 12           (deletes it from the shared calendar: both phones)
    ./cos projects              (everything he's building, with live git state)
    ./cos remind "2026-10-13 19:00" "put wet wipes in backpack"
                                (a to-do at that time; Telegram pings then)
    ./cos project-add "Name" --folder ~/code/x --about "..." --next "..."
    ./cos project-add "Name" --status idea --about "..."   (a new idea: nothing built yet;
                                listed under Ideas, and Work on this builds it)
    ./cos project-set <name|p3> --next "..." --waiting "..." --status paused
    ./cos work-sweep            (hourly: close "Work on this" sessions finished 12h ago)
    ./cos tell "Budget: done X, next Y"   (a work session reporting back on Telegram)
    ./cos notify                (launchd, every minute: due reminders + new suggestions to Telegram)

It calls the same db.py and capture.py as the web app, so a task added here is
parsed, deduplicated and logged exactly like one typed into the add box. It
replaces the old droplet Telegram agent (agent/), retired 2026-10-11 when the
app moved to the Mac mini: one bot, not two polling Telegram.
"""
import argparse
import datetime
import json
import os
import sys
import urllib.parse
import urllib.request

ROOT = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, ROOT)

from dotenv import load_dotenv  # noqa: E402

load_dotenv(os.path.join(ROOT, ".env"))

import capture  # noqa: E402
import db  # noqa: E402
import projects  # noqa: E402
import work  # noqa: E402

TELEGRAM_ENV = os.path.expanduser("~/.claude/channels/telegram/.env")


def _today():
    return datetime.date.today()


def task_line(row):
    """One date, with a hard deadline said as DUE, as the app does. And pushes
    are always shown -- hiding them would undo the one thing this list is for."""
    bits = [f"#{row['id']}", row["title"]]
    if row["due_date"]:
        bits.append(("DUE " if row["hard"] else "")
                    + row["due_date"]
                    + (f" {row['due_time']}" if row["due_time"] else ""))
    else:
        bits.append("no date")
    if row["area"]:
        bits.append(f"[{row['area']}]")
    if row["defer_count"]:
        bits.append(f"pushed {row['defer_count']}x")
    if row["parent_id"]:
        bits.append(f"step of #{row['parent_id']}")
    if row["status"] != "open":
        bits.append(row["status"].upper())
    return " · ".join(bits)


def _task_or_exit(conn, task_id):
    row = db.get_task(conn, task_id)
    if not row:
        sys.exit(f"No task #{task_id}.")
    return row


def _date_or_exit(text):
    parsed = capture.parse_date(text, today=_today())
    if not parsed:
        sys.exit(f"Couldn't read a date out of “{text}”. Nothing changed.")
    return parsed


# ------------------------------------------------------------------ reading

def cmd_list(conn, a):
    today = _today().isoformat()
    scope = a.scope
    if scope == "overdue":
        rows = db.overdue_tasks(conn)
    elif scope == "today":
        rows = list(db.overdue_tasks(conn)) + list(db.planned_for(conn, today))
    elif scope == "week":
        end = (_today() + datetime.timedelta(days=7)).isoformat()
        rows = db.planned_between(conn, today, end)
    elif scope == "undated":
        rows = db.unscheduled(conn)
    elif scope == "stale":
        rows = db.stale_tasks(conn)
    elif scope == "done":
        rows = db.completed_since(conn, (_today() - datetime.timedelta(days=14)).isoformat())
    else:
        rows = db.list_tasks(conn, status="open", area=a.area, include_parents=True)
    if a.area:
        rows = [r for r in rows if r["area"] == a.area]
    seen, out = set(), []
    for r in rows:                         # "today" can list an overdue task twice
        if r["id"] not in seen:
            seen.add(r["id"])
            out.append(task_line(r))
    print("\n".join(out) if out else f"Nothing for “{scope}”.")


def cmd_find(conn, a):
    words = " ".join(a.words).lower()
    rows = [r for r in db.list_tasks(conn, status="open", include_snoozed=True,
                                     include_parents=True)
            if words in r["title"].lower() or words in (r["notes"] or "").lower()]
    print("\n".join(task_line(r) for r in rows) if rows else f"No open task mentions “{words}”.")


def cmd_show(conn, a):
    row = _task_or_exit(conn, a.id)
    print(task_line(row))
    if row["notes"]:
        print("notes:", row["notes"])
    if row["snoozed_until"]:
        print("snoozed until", row["snoozed_until"])
    for step in db.children(conn, a.id):
        print("  step:", task_line(step))


# ------------------------------------------------------------------ changing

def cmd_remind(conn, a):
    """An exact time from the bot ("2026-10-13 19:00"): a to-do with that day
    and time, which `cos notify` pings at. Also what macmini-bot's `remind add`
    forwards to, so a reminder can't end up somewhere the app can't see."""
    try:
        when = datetime.datetime.strptime(a.when.strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        sys.exit('When must look like "2026-10-13 19:00".')
    title = capture.strip_remind_me(" ".join(a.text)).strip()
    title = title[:1].upper() + title[1:]
    day, at = when.strftime("%Y-%m-%d"), when.strftime("%H:%M")
    task_id, note, created = capture.commit_fields(
        conn, title, source="telegram", due_date=day, due_time=at)
    if task_id and not created:               # already listed: give it this time
        db.update_task(conn, task_id, due_date=day, due_time=at)
        note += f" Set it to {day} {at}."
    if not task_id:
        sys.exit(note)
    db.write_log(conn, "telegram", f"reminder #{task_id} {title} at {day} {at}")
    print(note, f"— on the list for {capture.pretty_date(day)} at {at}; "
          "pings on Telegram then.")


def cmd_add(conn, a):
    results = capture.commit_many(conn, " ".join(a.text), source="telegram", today=_today())
    if not results:
        sys.exit("Nothing to add.")
    db.write_log(conn, "telegram", "; ".join(cap.title for _, cap, _ in results))
    for task_id, cap, note in results:
        print(note)
        if cap.due_date and cap.due_time and not cap.duplicate_of:
            print(f"  pings on Telegram at {cap.due_time} that day.")
        for guess in cap.guessed:
            print("  guessed:", guess)
        if cap.unresolved and not cap.due_date:
            print("  couldn't read a day from:", ", ".join(cap.unresolved))
        if cap.project_hint:
            print(f"  {cap.project_hint}. Ask Alex for the first actual step "
                  f"(add it with --step-of {task_id}).")


def cmd_add_step(conn, a):
    _task_or_exit(conn, a.parent)
    task_id, cap, note = capture.commit(conn, " ".join(a.text), source="telegram",
                                        today=_today(), parent_id=a.parent)
    print(note)


def _simple(action, verb):
    def run(conn, a):
        row = _task_or_exit(conn, a.id)
        action(conn, a.id)
        db.write_log(conn, "telegram", f"{verb} #{a.id} {row['title']}")
        print(f"{verb.capitalize()} #{a.id} “{row['title']}”.")
    return run


def cmd_defer(conn, a):
    row = _task_or_exit(conn, a.id)
    new = _date_or_exit(" ".join(a.when))
    db.defer_task(conn, a.id, new)
    pushes = db.get_task(conn, a.id)["defer_count"]
    db.write_log(conn, "telegram", f"deferred #{a.id} to {new}")
    print(f"Moved #{a.id} “{row['title']}” to {capture.pretty_date(new)}. "
          f"That's push number {pushes}."
          + (" It's still a hard deadline." if row["hard"] else ""))
    if pushes >= 3:
        print("Worth asking whether he's actually going to do it.")


def cmd_snooze(conn, a):
    row = _task_or_exit(conn, a.id)
    until = _date_or_exit(" ".join(a.when))
    db.snooze_task(conn, a.id, until)
    db.write_log(conn, "telegram", f"snoozed #{a.id} until {until}")
    print(f"Snoozed #{a.id} “{row['title']}” until {capture.pretty_date(until)}.")


def cmd_edit(conn, a):
    _task_or_exit(conn, a.id)
    fields = {}
    if a.title:
        fields["title"] = a.title
    if a.notes is not None:
        fields["notes"] = a.notes
    if a.area is not None:
        fields["area"] = a.area or None
    # --due is --date plus --hard: "due friday" means a deadline, as in the
    # add box. --do is the old name for a soft date, kept so nothing that
    # learned it breaks.
    date = next((d for d in (a.date, a.due, a.do) if d is not None), None)
    if date is not None:
        fields["due_date"] = _date_or_exit(date) if date else None
    if a.due or a.hard:
        fields["hard"] = True
    elif a.do or a.soft:
        fields["hard"] = False
    if a.time is not None:
        fields["due_time"] = a.time or None
    if not fields:
        sys.exit("Nothing to change.")
    db.update_task(conn, a.id, **fields)
    db.write_log(conn, "telegram", f"edited #{a.id}: {', '.join(fields)}")
    print("Now:", task_line(db.get_task(conn, a.id)))


# ------------------------------------------------------------------ inbox

def sugg_line(row):
    head = ("Looks done: " if row["kind"] == "done" else "Add? ") + row["title"]
    bits = [f"s{row['id']}", head]
    if row["due_date"] and row["kind"] != "done":
        bits.append(f"due {row['due_date']}")
    if row["source_desc"]:
        bits.append(row["source_desc"])
    return " · ".join(bits)


def cmd_inbox(conn, a):
    rows = db.list_suggestions(conn, "pending")
    print("\n".join(sugg_line(r) for r in rows) if rows else "No email suggestions waiting.")


def cmd_accept(conn, a):
    sugg = db.get_suggestion(conn, a.id)
    if not sugg or sugg["status"] != "pending":
        sys.exit(f"No pending suggestion s{a.id}.")
    task_id = db.accept_suggestion(conn, a.id)
    task = db.get_task(conn, task_id) if task_id else None
    if sugg["kind"] == "done":
        print(f"Ticked off “{task['title']}”." if task else "That task is no longer there.")
    else:
        print("Added:", task_line(task))
        twin = capture.duplicate_elsewhere(conn, task_id)
        if twin:
            print(f"Heads up: #{twin['id']} “{twin['title']}” looks like the same thing.")


def cmd_dismiss(conn, a):
    if not db.get_suggestion(conn, a.id):
        sys.exit(f"No suggestion s{a.id}.")
    db.dismiss_suggestion(conn, a.id)
    print(f"Dismissed s{a.id}.")


def cmd_scan(conn, a):
    import email_scan
    written = email_scan.scan(conn, days=a.days)
    print(f"Scanned mail: {len(written)} new suggestion(s)." if written
          else "Scanned mail: nothing needed attention.")


def cmd_mail_search(conn, a):
    # All Mail, not just the inbox: the reason this command exists is to find
    # what the Claude Gmail connector can't (see email_scan.search).
    import email_scan
    words = " ".join(a.words)
    found = email_scan.search(words, days=a.days, deep=a.body, everywhere=True)
    if not found:
        print(f"No mail in the last {a.days} days with “{words}” in the "
              f"subject or sender{' or body' if a.body else ''}.")
        return
    for m in found:
        print(f"{m['date']}  {m['from']}\n  {m['subject']}\n  id: {m['id']}")


def cmd_mail_read(conn, a):
    import email_scan
    m = email_scan.read(a.id, everywhere=True)
    if not m:
        print(f"No message with id {a.id}.")
        return
    print(f"From: {m['from']}\nTo: {m['to']}\nDate: {m['date']}\n"
          f"Subject: {m['subject']}\n\n{m['body']}")
    if m["truncated"]:
        print("\n[truncated]")


def cmd_trips(conn, a):
    import travel
    print(travel.as_text(conn, include_past=a.past))


def cmd_travel_scan(conn, a, send=None):
    """The evening run: file the day's booking emails, then tell him what
    changed and which trip in the next week still has a gap."""
    import travel
    news = travel.scan(conn, days=a.days)
    warn = travel.heads_up(conn)
    for line in news:
        print(line)
        db.write_log(conn, "travel", line)
    for line in warn:
        print(line)
    if not news:
        print("Travel: no new or changed bookings.")
    if a.notify and (news or warn):
        (send or telegram_send)("✈️ Travel\n" + "\n".join(news + warn))
        journal("Travel scan: " + " ".join(news + warn))


def _trip_or_exit(conn, trip_id):
    trip = db.get_trip(conn, trip_id)
    if not trip:
        sys.exit(f"No trip {trip_id}. `cos trips` lists them.")
    return trip


def _iso_or_none(text):
    return _date_or_exit(text) if text else None


def cmd_trip_add(conn, a):
    import travel
    trip_id = db.add_trip(conn, a.name, start_date=_iso_or_none(a.start),
                          end_date=_iso_or_none(a.end) or _iso_or_none(a.start))
    travel.after_change(conn)
    print(f"Added trip {trip_id}: {a.name}.")


def cmd_trip_set(conn, a):
    import travel
    _trip_or_exit(conn, a.id)
    fields = {"name": a.name, "start_date": _iso_or_none(a.start),
              "end_date": _iso_or_none(a.end), "notes": a.notes}
    for flag in ("no_flight", "no_stay"):
        if getattr(a, flag) is not None:
            fields[flag] = getattr(a, flag)
    db.update_trip(conn, a.id, **{k: v for k, v in fields.items() if v is not None})
    travel.after_change(conn)
    print(f"Updated trip {a.id}.")


def cmd_trip_item_add(conn, a):
    import travel
    _trip_or_exit(conn, a.trip)
    if a.kind not in db.ITEM_KINDS:
        sys.exit(f"kind must be one of {', '.join(db.ITEM_KINDS)}.")
    item_id = db.add_trip_item(
        conn, trip_id=a.trip, kind=a.kind, title=" ".join(a.title), status="booked",
        direction=a.direction if a.kind == "flight" else None,
        confirmation=a.conf, start_date=_iso_or_none(a.start), start_time=a.start_time,
        end_date=_iso_or_none(a.end), end_time=a.end_time, place=a.place,
        details=a.details, source_desc="added by hand")
    travel.after_change(conn)
    print(f"Added {a.kind} #{item_id} to trip {a.trip}.")


def cmd_trip_item_drop(conn, a):
    import travel
    if not db.get_trip_item(conn, a.id):
        sys.exit(f"No booking #{a.id}.")
    db.delete_trip_item(conn, a.id)
    travel.after_change(conn)
    print(f"Removed booking #{a.id}.")


def cmd_trip_drop(conn, a):
    import travel
    trip = _trip_or_exit(conn, a.id)
    db.delete_trip(conn, a.id)
    travel.after_change(conn)
    print(f"Removed trip {a.id} ({trip['name']}) and its bookings.")


def cmd_social(conn, a):
    import social
    print(social.as_text(conn))


def cmd_social_scan(conn, a, send=None):
    """Hourly (calendar only, --no-email) and at 5pm (calendar + email,
    --notify). Only what email added or changed is worth a message: calendar
    entries were put there by Alex or Sam, who already know."""
    import social
    news, problems = social.scan(conn, days=a.days, email=not a.no_email)
    for line in news:
        print(line)
        db.write_log(conn, "social", line)
    for line in problems:
        print(f"Social: {line}")
        db.write_log(conn, "social", f"failed: {line}")
    if not news and not a.no_email:
        print("Social: nothing new from email.")
    if a.notify and news:
        (send or telegram_send)("🎉 Social\n" + "\n".join(news))
        journal("Social scan: " + " ".join(news))


def _social_or_exit(conn, event_id):
    row = db.get_social(conn, event_id)
    if not row:
        sys.exit(f"No social event #{event_id}. `cos social` lists them.")
    return row


def cmd_social_add(conn, a):
    import social
    start = _date_or_exit(a.date)
    event_id = db.add_social(conn, source="hand", title=" ".join(a.title),
                             start_date=start, start_time=a.time,
                             end_date=_iso_or_none(a.end) or start, end_time=a.end_time,
                             place=a.place, who=a.who, who_by_hand=1,
                             details=a.details, source_desc="added by hand")
    social.write_notes(conn)
    print(f"Added #{event_id} to Social. (Not on the shared calendar: nothing "
          "writes to it yet.)")


def cmd_social_set(conn, a):
    import social
    row = _social_or_exit(conn, a.id)
    fields = {}
    if a.who:
        fields.update(who=a.who, who_by_hand=1)
    if a.hide or a.show:
        fields.update(social=0 if a.hide else 1, social_by_hand=1)
    if a.cancel or a.on:
        fields.update(status="cancelled" if a.cancel else "on",
                      change_note=f"Cancelled {_today():%-d %b} (marked by hand)"
                      if a.cancel else None)
    if a.details is not None:
        fields["details"] = a.details or None
    db.update_social(conn, a.id, **fields)
    if a.title or a.date or a.time or a.place is not None:
        a.end = a.end_time = None
        a.all_day = False
        _edit_event(conn, row, a)
    social.write_notes(conn)
    print(f"Updated #{a.id}.")


def _edit_event(conn, row, a):
    """Name / date / time / place: on the shared calendar for a calendar
    entry (it shows on both phones), locally for the rest."""
    import social
    when = None
    if a.date or a.time or a.end or a.end_time or a.all_day:
        when = social.moved_when(row, _iso_or_none(a.date), a.time, _iso_or_none(a.end),
                                 a.end_time, a.all_day)
    if row["source"] != "calendar":
        db.update_social(conn, row["id"], **{k: v for k, v in
                                             {"title": a.title, "place": a.place}.items()
                                             if v is not None}, **(when or {}))
        return
    try:
        social.edit_on_calendar(conn, row, title=a.title, place=a.place, when=when)
    except Exception as exc:                    # noqa: BLE001 - said, nothing changed
        sys.exit(f"Couldn't change it on the calendar: {exc}")
    print("Changed on the shared calendar.")


def cmd_social_drop(conn, a):
    import social
    row = _social_or_exit(conn, a.id)
    if row["source"] == "calendar":
        sys.exit("That one is on the shared calendar. To delete it there (and from "
                 f"Sam's phone): cos cal-drop {a.id}. To just stop it counting as "
                 f"social: cos social-set {a.id} --hide")
    db.delete_social(conn, a.id)
    social.write_notes(conn)
    print(f"Removed #{a.id} ({row['title']}).")


def cmd_social_push(conn, a):
    import social
    row = _social_or_exit(conn, a.id)
    if row["source"] == "calendar":
        sys.exit(f"#{a.id} is already on the shared calendar.")
    when = social.when_fields(row["start_date"], row["start_time"], row["end_date"],
                              row["end_time"])
    social.add_to_calendar(conn, row["title"], when, place=row["place"], row=row)
    print(f"Put #{a.id} ({row['title']}) on the shared calendar.")


def cmd_cal(conn, a):
    """Everything on the shared calendar (not only social plans), by day."""
    import social
    problem = social.sync_if_stale(conn, minutes=2)
    if problem:
        print(problem)
    start = _date_or_exit(a.date) if a.date else _today().isoformat()
    end = (datetime.date.fromisoformat(start) + datetime.timedelta(days=a.days)).isoformat()
    day = None
    for r in db.list_social(conn, since=start):
        if (r["start_date"] or "") > end:
            break
        if r["start_date"] != day:
            day = r["start_date"]
            print(f"\n{datetime.date.fromisoformat(day):%a %-d %b}")
        who = social.WHO_LABEL[r["who"]] if r["social"] else "other"
        where = f" · {social.short_place(r['place'])}" if r["place"] else ""
        off = "" if r["source"] == "calendar" else "  (not on the calendar)"
        rep = "  (repeating: edit on a phone)" if r["repeats"] else ""
        print(f"  #{r['id']} {social.when_line(r)} · {r['title']}{where} [{who}]{off}{rep}")
    if day is None:
        print("Nothing on the shared calendar in that window.")


def cmd_cal_add(conn, a):
    import social
    start = _date_or_exit(a.date)
    when = social.when_fields(start, None if a.all_day else a.time,
                              _iso_or_none(a.end) or start, a.end_time)
    try:
        event_id = social.add_to_calendar(conn, " ".join(a.title), when, place=a.place,
                                          who=a.who)
    except Exception as exc:                    # noqa: BLE001
        sys.exit(f"Couldn't add it to the calendar: {exc}")
    print(f"Added #{event_id} to the shared calendar: {social.when_line(db.get_social(conn, event_id))}.")


def cmd_cal_set(conn, a):
    import social
    row = _social_or_exit(conn, a.id)
    if a.who:
        db.update_social(conn, a.id, who=a.who, who_by_hand=1)
    _edit_event(conn, row, a)
    social.write_notes(conn)
    row = db.get_social(conn, a.id)
    print(f"#{a.id} is now: {social.when_line(row)} · {row['title']}")


def cmd_cal_drop(conn, a):
    import social
    row = _social_or_exit(conn, a.id)
    try:
        if row["source"] == "calendar":
            social.delete_from_calendar(conn, row)
        else:
            db.delete_social(conn, a.id)
            social.write_notes(conn)
    except Exception as exc:                    # noqa: BLE001
        sys.exit(f"Couldn't delete it: {exc}")
    print(f"Deleted #{a.id} ({row['title']})"
          + (" from the shared calendar." if row["source"] == "calendar" else "."))


def cmd_events(conn, a):
    start = _today().isoformat()
    end = (_today() + datetime.timedelta(days=a.days)).isoformat()
    rows = db.events_between(conn, start, end)
    for r in rows:
        when = f"{r['starts_at'][:10]} (all day)" if r["all_day"] else r["starts_at"]
        print(" · ".join(x for x in (when, r["title"] or "(untitled)",
                                     r["location"] and f"@ {r['location']}") if x))
    if not rows:
        print("Nothing on the calendar in that window (synced at "
              f"{db.get_kv(conn, 'calendar_synced_at') or 'never'}).")


# ------------------------------------------------------------------ projects

def _project_fields(a):
    fields = {}
    for arg, col in (("folder", "folder"), ("about", "about"), ("next", "next_step"),
                     ("waiting", "waiting_on"), ("status", "status"), ("rename", "name")):
        value = getattr(a, arg, None)
        if value is not None:
            fields[col] = value.strip() or None    # "" clears a field
    return fields


def cmd_projects(conn, a):
    rows = [r for r in db.list_projects(conn) if a.all or r["status"] != "done"]
    print("\n".join(projects.summary(r, projects.git_facts(r["folder"])) for r in rows)
          if rows else "No projects yet.")


def cmd_project_add(conn, a):
    if db.find_project(conn, a.name) and \
            db.find_project(conn, a.name)["name"].lower() == a.name.lower():
        sys.exit(f"There's already a project called “{a.name}”.")
    if a.status and a.status not in db.PROJECT_STATUSES:
        sys.exit(f"Status must be one of {', '.join(db.PROJECT_STATUSES)}.")
    project_id = db.add_project(conn, a.name, **_project_fields(a))
    db.write_log(conn, "project", f"added p{project_id} {a.name}")
    row = db.get_project(conn, project_id)
    print("Added:", projects.summary(row, projects.git_facts(row["folder"])))


def cmd_project_set(conn, a):
    row = db.find_project(conn, " ".join(a.which))
    if not row:
        sys.exit(f"No single project matches “{' '.join(a.which)}”. Try `cos projects`.")
    fields = _project_fields(a)
    if fields.get("status") and fields["status"] not in db.PROJECT_STATUSES:
        sys.exit(f"Status must be one of {', '.join(db.PROJECT_STATUSES)}.")
    if not fields:
        sys.exit("Nothing to change.")
    db.update_project(conn, row["id"], **fields)
    db.write_log(conn, "project", f"p{row['id']} {row['name']}: {', '.join(fields)}")
    work.mark_reported(row["id"])
    row = db.get_project(conn, row["id"])
    print("Now:", projects.summary(row, projects.git_facts(row["folder"])))


def cmd_work_sweep(conn, a):
    for name in work.sweep(db.list_projects(conn)):
        db.write_log(conn, "work", f"closed the finished session on {name}")
        print("Closed:", name)


# ------------------------------------------------------------------ notify

def telegram_send(text):
    """Message the owner from the Telegram bot. The token and the owner's user id
    (TELEGRAM_CHAT_ID: the one sender the bot accepts) come from the plugin's .env."""
    env = {}
    with open(TELEGRAM_ENV) as f:
        for line in f:
            if "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"')
    token = env.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID") or env.get("TELEGRAM_CHAT_ID")
    if not token or not chat_id:
        raise RuntimeError("no TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID in " + TELEGRAM_ENV)
    body = urllib.parse.urlencode({"chat_id": chat_id, "text": text}).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                                body, timeout=20) as resp:
        if not json.load(resp).get("ok"):
            raise RuntimeError("Telegram refused the message")


def journal(line):
    now = datetime.datetime.now()
    path = os.path.expanduser(f"~/ai-memory/journal/{now:%Y-%m-%d}.md")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "a") as f:
        f.write(f"- {now:%H:%M} {line}\n")


def cmd_notify(conn, a, send=telegram_send, now=None, bot=None):
    """What the droplet bridge used to do on its poll, now on launchd's minute.

    Reminders he set go out regardless of the hour (his choice, not the app's
    initiative). Email suggestions respect quiet hours and trickle, three at a
    time, and each is marked only after its send succeeds so an outage delays
    rather than eats it."""
    now = now or datetime.datetime.now()
    if getattr(a, "calendar", False):
        # The shared calendar, re-read every 10 minutes so a change Sam
        # makes on her phone reaches the tabs and the bot's notes soon. Only
        # with --calendar (the launchd job passes it; tests don't).
        import social
        problem = social.sync_if_stale(conn, minutes=10)
        if problem:
            print(problem, file=sys.stderr)
    for row in db.due_reminders(conn, now.strftime("%Y-%m-%d %H:%M")):
        try:
            send(f"⏰ {row['text']}")
        except Exception as exc:              # noqa: BLE001 - retried next minute
            print(f"reminder #{row['id']} failed: {exc}", file=sys.stderr)
            continue
        db.mark_reminder_sent(conn, row["id"])
        journal(f"Chief of Staff reminder sent: {row['text']}")
    # A to-do with a time pings at that time: "remind me to X at 7pm" is one
    # to-do, on the list AND on his phone at 7, not a separate reminder.
    for row in db.due_timed_tasks(conn, now.strftime("%Y-%m-%d %H:%M")):
        try:
            send(f"⏰ {row['title']}  (to-do #{row['id']}; say \"done\" when it is)")
        except Exception as exc:              # noqa: BLE001 - retried next minute
            print(f"to-do #{row['id']} ping failed: {exc}", file=sys.stderr)
            continue
        db.mark_task_pinged(conn, row["id"])
        journal(f"Chief of Staff to-do ping sent: #{row['id']} {row['title']}")
    # Bot jobs (Scheduled page) start at their own time, quiet hours or not:
    # they are work for the bot, which decides itself whether to message him.
    if bot is not False:
        import jobs
        for title in jobs.fire_due(conn, now=now, **({"send": bot} if bot else {}),
                                   log=lambda m: print(m, file=sys.stderr)):
            journal(f"Started bot job: {title}")
    if not 7 <= now.hour < 21:
        return
    for row in db.unnotified_suggestions(conn)[:3]:
        done = row["kind"] == "done"
        lines = [("✅ Looks done: " if done else "📥 From your email: ") + row["title"]]
        if row["due_date"] and not done:
            lines.append(f"due {row['due_date']}")
        if row["source_desc"]:
            lines.append(row["source_desc"])
        if row["rationale"]:
            lines.append(f"\n\"{row['rationale']}\"")
        lines.append(f"\n{'Tick it off' if done else 'Add it to your list'}? "
                     f"Reply yes or no (s{row['id']}).")
        try:
            send("\n".join(lines))
        except Exception as exc:              # noqa: BLE001
            print(f"suggestion s{row['id']} failed: {exc}", file=sys.stderr)
            continue
        db.mark_suggestion_notified(conn, row["id"])
        journal(f"Asked Alex about email suggestion s{row['id']} "
                f"({'looks done' if done else 'add'}): {row['title']}")


def cmd_tell(conn, a, send=None):
    """How a "Work on this" session reports back: one Telegram message, also
    journaled and logged, so the report survives even if he misses the ping."""
    text = " ".join(a.text).strip()
    if not text:
        sys.exit("Nothing to say.")
    (send or telegram_send)(f"🛠 {text}")
    journal(f"Work session reported: {text}")
    db.write_log(conn, "work", text)
    print("Sent.")


# ------------------------------------------------------------------ main

# ------------------------------------------------------------- bot jobs

_WEEKDAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _job_line(t):
    import jobs
    import recur
    nxt = jobs.next_run(t) if t["active"] else None
    when = f"{recur.describe(t)} at {t['run_time'] or '09:00'}"
    state = ("  [waiting for Alex's Approve on the Scheduled tab]" if not t["approved"]
             else "" if t["active"] else "  [paused]")
    last = f"  last: {t['last_run_at'][:16].replace('T', ' ')} {t['last_result']}" if t["last_run_at"] else ""
    nxt_s = f"  next: {nxt:%a %b %-d %H:%M}" if nxt else ""
    return f"j{t['id']}  {t['title']}  ({when}){state}{nxt_s}{last}"


def cmd_jobs(conn, a):
    """Bot jobs: work the bot does on a schedule (the Scheduled page)."""
    rows = [t for t in db.list_templates(conn) if t["agent"]]
    if not rows:
        print("No bot jobs.")
    for t in rows:
        print(_job_line(t))
        if a.full:
            print(f"     task: {t['notes']}")


def _job_rule(a):
    """--every daily|weekly|monthly|quarterly|yearly (+ --weekday/--day/--start)
    -> add_template keyword arguments."""
    start = a.start or db.today()
    datetime.date.fromisoformat(start)                 # fail early on a bad date
    if a.every == "daily":
        return {"rule_kind": "days", "rule_n": 1, "anchor_date": start}
    if a.every == "weekly":
        day = (a.weekday or "")[:3].lower()
        if day not in _WEEKDAYS:
            raise SystemExit("weekly needs --weekday mon|tue|wed|thu|fri|sat|sun")
        return {"rule_kind": "weekly", "rule_dow": _WEEKDAYS.index(day), "anchor_date": start}
    if a.every in ("monthly", "quarterly"):
        return {"rule_kind": "monthly", "rule_n": 3 if a.every == "quarterly" else 1,
                "rule_day": a.day or int(start[8:10]), "anchor_date": start}
    if a.every == "yearly":
        return {"rule_kind": "yearly", "rule_month": int(start[5:7]),
                "rule_day": a.day or int(start[8:10]), "anchor_date": start}
    raise SystemExit(f"unknown --every {a.every}")


def cmd_job_add(conn, a):
    rule = _job_rule(a)
    title = " ".join(a.title)
    tid = db.add_template(conn, title, rule.pop("rule_kind"), notes=a.task, area="bot",
                          agent=True, run_time=_clock(a.at), approved=False, **rule)
    print(_job_line(db.get_template(conn, tid)))
    print("It won't run until Alex taps Approve on the Scheduled tab. Tell him.")


def cmd_job_set(conn, a):
    tid = int(str(a.id).lstrip("j"))
    t = db.get_template(conn, tid)
    if not t or not t["agent"]:
        raise SystemExit(f"no bot job j{tid}")
    if a.drop:
        db.delete_template(conn, tid)
        print(f"Dropped bot job j{tid}: {t['title']}")
        return
    if a.pause or a.resume:
        db.set_template_active(conn, tid, bool(a.resume))
    for col, val in (("title", a.title), ("notes", a.task),
                     ("run_time", _clock(a.at) if a.at else None)):
        if val:
            conn.execute(f"UPDATE templates SET {col} = ? WHERE id = ?", (val, tid))
    if a.task or a.title:
        # New words need Alex's OK again, or an injected agent could rewrite
        # an approved job's instructions.
        conn.execute("UPDATE templates SET approved = 0 WHERE id = ?", (tid,))
        print("Changed: it won't run again until Alex taps Approve on the Scheduled tab.")
    conn.commit()
    print(_job_line(db.get_template(conn, tid)))


def build_parser():
    p = argparse.ArgumentParser(prog="cos", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)

    def add(name, fn, *args):
        sp = sub.add_parser(name)
        for arg, kw in args:
            sp.add_argument(*arg, **kw)
        sp.set_defaults(fn=fn)
        return sp

    task_id = (("id",), {"type": int})
    add("list", cmd_list, (("scope",), {"nargs": "?", "default": "open", "choices":
        ["open", "today", "week", "overdue", "undated", "stale", "done"]}),
        (("--area",), {}))
    add("find", cmd_find, (("words",), {"nargs": "+"}))
    add("show", cmd_show, task_id)
    add("add", cmd_add, (("text",), {"nargs": "+"}))
    add("remind", cmd_remind, (("when",), {}), (("text",), {"nargs": "+"}))
    add("add-step", cmd_add_step, (("parent",), {"type": int}), (("text",), {"nargs": "+"}))
    add("done", _simple(db.complete_task, "completed"), task_id)
    add("reopen", _simple(db.reopen_task, "reopened"), task_id)
    add("drop", _simple(db.drop_task, "dropped"), task_id)
    add("defer", cmd_defer, task_id, (("when",), {"nargs": "+"}))
    add("snooze", cmd_snooze, task_id, (("when",), {"nargs": "+"}))
    add("edit", cmd_edit, task_id, (("--title",), {}), (("--notes",), {}),
        (("--area",), {}), (("--date",), {}), (("--due",), {}), (("--do",), {}),
        (("--hard",), {"action": "store_true"}), (("--soft",), {"action": "store_true"}),
        (("--time",), {}))
    add("inbox", cmd_inbox)
    sugg_id = (("id",), {"type": lambda s: int(s.lstrip("s"))})
    add("accept", cmd_accept, sugg_id)
    add("dismiss", cmd_dismiss, sugg_id)
    add("scan", cmd_scan, (("--days",), {"type": int, "default": 2}))
    add("mail-search", cmd_mail_search, (("words",), {"nargs": "+"}),
        (("--days",), {"type": int, "default": 365}),
        (("--body",), {"action": "store_true"}))
    add("mail-read", cmd_mail_read, (("id",), {}))
    add("trips", cmd_trips, (("--past",), {"action": "store_true"}))
    add("travel-scan", cmd_travel_scan, (("--days",), {"type": int, "default": 2}),
        (("--notify",), {"action": "store_true"}))
    add("trip-add", cmd_trip_add, (("name",), {}), (("start",), {"nargs": "?"}),
        (("end",), {"nargs": "?"}))
    add("trip-set", cmd_trip_set, task_id, (("--name",), {}), (("--start",), {}),
        (("--end",), {}), (("--notes",), {}),
        (("--no-flight",), {"dest": "no_flight", "action": "store_const", "const": 1}),
        (("--needs-flight",), {"dest": "no_flight", "action": "store_const", "const": 0}),
        (("--no-stay",), {"dest": "no_stay", "action": "store_const", "const": 1}),
        (("--needs-stay",), {"dest": "no_stay", "action": "store_const", "const": 0}))
    add("trip-item-add", cmd_trip_item_add, (("trip",), {"type": int}), (("kind",), {}),
        (("title",), {"nargs": "+"}), (("--start",), {}), (("--end",), {}),
        (("--start-time",), {"dest": "start_time"}), (("--end-time",), {"dest": "end_time"}),
        (("--conf",), {}), (("--place",), {}), (("--details",), {}),
        (("--direction",), {"choices": ["out", "back", "other"]}))
    add("trip-item-drop", cmd_trip_item_drop, task_id)
    add("trip-drop", cmd_trip_drop, task_id)
    add("social", cmd_social)
    add("social-scan", cmd_social_scan, (("--days",), {"type": int, "default": 2}),
        (("--notify",), {"action": "store_true"}),
        (("--no-email",), {"dest": "no_email", "action": "store_true"}))
    add("social-add", cmd_social_add, (("date",), {}), (("title",), {"nargs": "+"}),
        (("--time",), {}), (("--end",), {}), (("--end-time",), {"dest": "end_time"}),
        (("--place",), {}), (("--details",), {}),
        (("--who",), {"choices": db.WHO, "default": "both"}))
    add("social-set", cmd_social_set, task_id, (("--who",), {"choices": db.WHO}),
        (("--hide",), {"action": "store_true"}), (("--show",), {"action": "store_true"}),
        (("--cancel",), {"action": "store_true"}), (("--on",), {"action": "store_true"}),
        (("--title",), {}), (("--date",), {}), (("--time",), {}), (("--place",), {}),
        (("--details",), {}))
    add("social-drop", cmd_social_drop, task_id)
    add("social-push", cmd_social_push, task_id)
    add("cal", cmd_cal, (("--date",), {}), (("--days",), {"type": int, "default": 14}))
    add("cal-add", cmd_cal_add, (("date",), {}), (("title",), {"nargs": "+"}),
        (("--time",), {}), (("--end-time",), {"dest": "end_time"}), (("--end",), {}),
        (("--all-day",), {"dest": "all_day", "action": "store_true"}),
        (("--place",), {}), (("--who",), {"choices": db.WHO, "default": "both"}))
    add("cal-set", cmd_cal_set, task_id, (("--title",), {}), (("--date",), {}),
        (("--time",), {}), (("--end-time",), {"dest": "end_time"}), (("--end",), {}),
        (("--all-day",), {"dest": "all_day", "action": "store_true"}),
        (("--place",), {}), (("--who",), {"choices": db.WHO}))
    add("cal-drop", cmd_cal_drop, task_id)
    add("events", cmd_events, (("--days",), {"type": int, "default": 7}))
    add("projects", cmd_projects, (("--all",), {"action": "store_true"}))
    pfields = [(("--folder",), {}), (("--about",), {}), (("--next",), {}),
               (("--waiting",), {}), (("--status",), {})]
    add("project-add", cmd_project_add, (("name",), {}), *pfields)
    add("project-set", cmd_project_set, (("which",), {"nargs": "+"}), *pfields,
        (("--rename",), {}))
    add("work-sweep", cmd_work_sweep)
    add("tell", cmd_tell, (("text",), {"nargs": "+"}))
    add("notify", cmd_notify, (("--calendar",), {"action": "store_true"}))
    add("jobs", cmd_jobs, (("--full",), {"action": "store_true"}))
    add("job-add", cmd_job_add, (("title",), {"nargs": "+"}), (("--task",), {"required": True}),
        (("--every",), {"required": True,
                        "choices": ["daily", "weekly", "monthly", "quarterly", "yearly"]}),
        (("--at",), {"default": "09:00"}), (("--weekday",), {}),
        (("--day",), {"type": int}), (("--start",), {}))
    add("job-set", cmd_job_set, (("id",), {}), (("--pause",), {"action": "store_true"}),
        (("--resume",), {"action": "store_true"}), (("--drop",), {"action": "store_true"}),
        (("--at",), {}), (("--task",), {}), (("--title",), {}))
    return p


def _clock(text):
    """'9:38', '9:38pm', '7pm', '1500', '21:30' -> 'HH:MM'. Times go into ISO
    strings (2026-12-06T09:38), which need two-digit hours, so '9:38' used to
    crash. The am/pm math is capture._clock's, shared with the to-do box."""
    import re
    import capture
    t = text.strip().lower().replace(".", "")
    m = (re.fullmatch(r"(\d{1,2})(?::(\d{2}))?(?::\d{2})?\s*([ap])m?", t)
         or re.fullmatch(r"(\d{1,2}):(\d{2})(?::\d{2})?()", t)
         or re.fullmatch(r"(\d{2})(\d{2})()", t))
    hit = m and capture._clock(int(m[1]), int(m[2] or 0), m[3] and m[3] + "m")
    if not hit or (m[3] and not 1 <= int(m[1]) <= 12):
        sys.exit(f"Couldn't read the time '{text}'. Use 9:30, 9:30pm or 21:30.")
    return hit


def main(argv=None):
    args = build_parser().parse_args(argv)
    for name in ("time", "start_time", "end_time"):    # every clock-time option
        if getattr(args, name, None):
            setattr(args, name, _clock(getattr(args, name)))
    conn = db.init()
    try:
        args.fn(conn, args)
        conn.commit()
    finally:
        conn.close()


if __name__ == "__main__":
    main()
