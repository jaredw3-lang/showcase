"""Push, via ntfy — the same channel TeeBooker already uses.

Run from cron:

    python3 nudge.py brief      # morning: today's agenda
    python3 nudge.py sweep      # midday: escalate what's rotting
    python3 nudge.py evening    # evening: what's still open

The escalation ladder is the point. A flat "you have 6 overdue tasks" every day
becomes wallpaper within a week. So a task's nudge gets LOUDER and more specific
the longer you ignore it, and once you've deferred something three times the app
stops being polite about it and says so by name.

Notifications carry a Done button (an ntfy HTTP action) so the common case —
"oh right, I did that" — never requires opening anything.
"""
import datetime
import json
import os
import sys
import urllib.request

import db
import recur

ROOT = os.path.dirname(os.path.abspath(__file__))

# How overdue a task must be to reach each rung, and how that rung sounds.
LADDER = [
    (0,  "default", "spiral_notepad"),
    (1,  "default", "hourglass_flowing_sand"),
    (3,  "high",    "warning"),
    (7,  "urgent",  "rotating_light"),
]


def _cfg(key, default=None):
    return os.environ.get(key, default)


def enabled():
    return bool(_cfg("NTFY_TOPIC"))


def push(message, title=None, priority="default", tags=None, actions=None, markdown=False):
    """Fire-and-forget to ntfy. Never raises — a failed notification must not
    take down the cron job that was also going to spawn recurring tasks."""
    topic = _cfg("NTFY_TOPIC")
    if not topic:
        print("[nudge] NTFY_TOPIC unset; would have sent:\n" + message)
        return False

    server = _cfg("NTFY_SERVER", "https://ntfy.sh").rstrip("/")
    req = urllib.request.Request(f"{server}/{topic}", data=message.encode("utf-8"),
                                 method="POST")
    if title:
        # ntfy headers are latin-1 only; strip anything that would 500 the send.
        req.add_header("Title", title.encode("ascii", "ignore").decode())
    req.add_header("Priority", priority)
    if tags:
        req.add_header("Tags", ",".join(tags))
    if markdown:
        req.add_header("Markdown", "yes")
    if actions:
        req.add_header("Actions", "; ".join(actions))
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            resp.read()
        return True
    except Exception as exc:                     # noqa: BLE001 - best effort
        print(f"[nudge] push failed: {exc}")
        return False


def _base_url():
    return (_cfg("APP_URL") or "http://localhost:5010").rstrip("/")


def _done_action(task_id):
    """A Done button in the notification itself.

    Needs NUDGE_TOKEN so a shared ntfy topic can't be used to tick off your
    tasks by anyone who guesses the URL."""
    token = _cfg("NUDGE_TOKEN")
    if not token:
        return None
    url = f"{_base_url()}/api/task/{task_id}/done?token={token}"
    return f"http, Done, {url}, method=POST, clear=true"


def _view_action(path="/"):
    return f"view, Open, {_base_url()}{path}, clear=true"


# ------------------------------------------------------------------ wording

def _when(task, today):
    if not task["due_date"]:
        return ""
    due = datetime.date.fromisoformat(task["due_date"])
    days = (due - today).days
    if days == 0:
        return "today"
    if days == 1:
        return "tomorrow"
    if days > 1:
        return f"in {days}d"
    if days == -1:
        return "1 day late"
    return f"{-days} days late"


def _event_line(event):
    if event["all_day"]:
        return f"· {event['title']} (all day)"
    stamp = event["starts_at"]
    time_part = stamp[11:16] if "T" in stamp else ""
    hhmm = _friendly_time(time_part)
    where = f" — {event['location'].splitlines()[0]}" if event["location"] else ""
    return f"· {hhmm}  {event['title']}{where}"


def _friendly_time(hhmm):
    if not hhmm:
        return ""
    hour, _, minute = hhmm.partition(":")
    hour = int(hour)
    suffix = "am" if hour < 12 else "pm"
    display = hour % 12 or 12
    return f"{display}:{minute}{suffix}"


# ------------------------------------------------------------------- briefs

def compose_brief(conn, today=None):
    """The morning message. Returns (title, body) or (None, None) if there is
    genuinely nothing to say — silence on an empty day is a feature."""
    today = today or datetime.date.today()
    iso = today.isoformat()
    tomorrow = (today + datetime.timedelta(days=1)).isoformat()

    events = db.events_between(conn, iso, iso)
    due_today = db.planned_for(conn, iso)
    overdue = db.overdue_tasks(conn)
    # Hard deadlines in the week ahead. Worth saying in the morning, while
    # there is still time to get ahead of them.
    week = (today + datetime.timedelta(days=7)).isoformat()
    deadlines = [t for t in db.planned_between(conn, tomorrow, week) if t["hard"]]
    pending = db.list_suggestions(conn, "pending")

    if not (events or due_today or overdue or deadlines or pending):
        return None, None

    lines = [today.strftime("%A %-d %B")]

    if events:
        lines.append("")
        lines.append("CALENDAR")
        lines += [_event_line(e) for e in events]

    if due_today:
        lines.append("")
        lines.append("TODAY")
        lines += [f"· {t['title']}"
                  + (f"  [{t['area']}]" if t["area"] else "")
                  + ("  (deadline)" if t["hard"] and t["due_date"] == iso else "")
                  + (f"  (you said {t['due_date']})" if t["due_date"] < iso else "")
                  for t in due_today]

    if overdue:
        lines.append("")
        lines.append(f"OVERDUE ({len(overdue)})")
        for t in overdue[:5]:
            flag = "  ← keeps slipping" if t["defer_count"] >= 3 else ""
            lines.append(f"· {t['title']} — {_when(t, today)}{flag}")
        if len(overdue) > 5:
            lines.append(f"· …and {len(overdue) - 5} more")

    if deadlines:
        lines.append("")
        lines.append("DEADLINES THIS WEEK")
        lines += [f"· {t['title']} — due {_when(t, today)}" for t in deadlines[:5]]

    ahead = db.events_between(conn, tomorrow, tomorrow)
    if ahead:
        lines.append("")
        lines.append("TOMORROW")
        lines += [_event_line(e) for e in ahead[:4]]

    if pending:
        lines.append("")
        lines.append(f"{len(pending)} suggestion(s) from email waiting for a yes/no")

    count = len(due_today) + len(overdue)
    title = "Today" if not overdue else f"Today — {len(overdue)} overdue"
    if count == 0:
        title = "Today"
    return title, "\n".join(lines)


def send_brief(conn, today=None):
    title, body = compose_brief(conn, today)
    if not body:
        print("[nudge] nothing to report")
        return False
    overdue = db.overdue_tasks(conn)
    priority = "high" if len(overdue) >= 5 else "default"
    ok = push(body, title=title, priority=priority, tags=["sunrise"],
              actions=[_view_action("/")])
    db.write_log(conn, "brief", f"sent={ok}")
    return ok


def send_evening(conn, today=None):
    """Evening close-out: only speaks if something dated for today is still open.

    Deliberately narrow. The evening ping's job is 'you have two hours to save
    this', not a second full digest."""
    today = today or datetime.date.today()
    iso = today.isoformat()
    still_open = db.planned_for(conn, iso)
    if not still_open:
        done = db.completed_since(conn, iso)
        if done:
            push(f"All clear — {len(done)} done today.", title="Evening",
                 tags=["white_check_mark"])
        return False

    lines = ["Still open for today:"]
    lines += [f"· {t['title']}" for t in still_open[:6]]
    actions = []
    if len(still_open) == 1:
        action = _done_action(still_open[0]["id"])
        if action:
            actions.append(action)
    actions.append(_view_action("/"))
    ok = push("\n".join(lines), title="Before the day's out", priority="high",
              tags=["hourglass"], actions=actions)
    db.write_log(conn, "evening", f"open={len(still_open)} sent={ok}")
    return ok


# --------------------------------------------------------------- escalation

def _rung(days_late, defer_count):
    level = 0
    for index, (threshold, _, _) in enumerate(LADDER):
        if days_late >= threshold:
            level = index
    # Repeatedly pushing something is its own signal, independent of lateness.
    if defer_count >= 3:
        level = max(level, 2)
    if defer_count >= 5:
        level = 3
    return level


def sweep(conn, today=None):
    """Escalate individually. One task, one notification, at most once a day.

    Individual pings on purpose: 'Renew the passport — 11 days late, you've
    pushed this 4 times' is actionable in a way that a count never is."""
    today = today or datetime.date.today()
    sent = 0

    # Both kinds of late. overdue_tasks is a HARD deadline that has passed; the
    # world is waiting. slipped_tasks is a soft day you promised yourself and
    # did not keep. Sweeping only the first would mean anything without a hard
    # deadline could be skipped forever in silence, which is the exact rot this
    # app exists to prevent.
    for task in list(db.overdue_tasks(conn)) + list(db.slipped_tasks(conn)):
        days_late = (today - datetime.date.fromisoformat(task["due_date"])).days
        level = _rung(days_late, task["defer_count"])

        # Rung 0/1 items are already covered by the morning brief; only escalate
        # once something has genuinely started rotting.
        if level < 2:
            continue

        # One escalation per task per day, and only re-ping at the SAME rung
        # every third day — a daily identical alarm is how you learn to swipe.
        if task["last_nudge_at"]:
            last = datetime.date.fromisoformat(task["last_nudge_at"][:10])
            gap = (today - last).days
            if gap == 0 or (level <= task["nudge_level"] and gap < 3):
                continue

        _, priority, tag = LADDER[level]
        body = [f"{task['title']}"]
        if task["hard"]:
            body.append(f"{days_late} days past due"
                        + (f" · {task['area']}" if task["area"] else ""))
        else:
            body.append(f"You said you'd do this {days_late} days ago"
                        + (f" · {task['area']}" if task["area"] else ""))
        if task["defer_count"] >= 3:
            body.append(f"You've pushed this {task['defer_count']} times."
                        + " Either do it, book a time, or drop it.")
        if task["notes"]:
            body.append("")
            body.append(task["notes"][:200])

        actions = []
        action = _done_action(task["id"])
        if action:
            actions.append(action)
        actions.append(_view_action(f"/task/{task['id']}"))

        if push("\n".join(body), title="Still not done", priority=priority,
                tags=[tag], actions=actions):
            db.mark_nudged(conn, task["id"], level)
            sent += 1

    if sent:
        db.write_log(conn, "sweep", f"escalated {sent}")
    return sent


# ----------------------------------------------------------------- upcoming

def event_reminders(conn, hours=26):
    """Ping once for an event starting within the window that has a time.

    Guards against duplicate pings by recording each event's composite uid in
    kv — cheap, and survives restarts."""
    now = datetime.datetime.now()
    horizon = now + datetime.timedelta(hours=hours)
    already = set(json.loads(db.get_kv(conn, "reminded_uids", "[]")))
    fresh, sent = [], 0

    start = now.date().isoformat()
    end = horizon.date().isoformat()
    for event in db.events_between(conn, start, end):
        if event["all_day"]:
            continue
        try:
            when = datetime.datetime.fromisoformat(event["starts_at"])
        except ValueError:
            continue
        if not (now < when <= horizon):
            continue
        fresh.append(event["uid"])
        if event["uid"] in already:
            continue
        hours_out = (when - now).total_seconds() / 3600
        lead = "tomorrow" if hours_out > 12 else f"in {round(hours_out)}h"
        where = f"\n{event['location'].splitlines()[0]}" if event["location"] else ""
        if push(f"{_friendly_time(event['starts_at'][11:16])} {lead}{where}",
                title=event["title"], tags=["calendar"]):
            sent += 1

    # Keep only what's still upcoming, so the guard list can't grow forever.
    db.set_kv(conn, "reminded_uids", json.dumps(sorted(set(fresh) | (already & set(fresh)))))
    return sent


# ---------------------------------------------------------------------- CLI

def main():
    from dotenv import load_dotenv
    load_dotenv(os.path.join(ROOT, ".env"))

    command = sys.argv[1] if len(sys.argv) > 1 else "brief"
    conn = db.init()

    # Every scheduled run first materialises anything recurring that's now due,
    # so a template can never be missed just because you didn't open the app.
    spawned = recur.spawn_due(conn)
    if spawned:
        print(f"[recur] created {len(spawned)}: " +
              ", ".join(f"{t['title']} ({d})" for t, d in spawned))

    if command == "brief":
        _sync_calendar_quietly(conn)
        send_brief(conn)
    elif command == "sweep":
        sweep(conn)
        event_reminders(conn)
    elif command == "reminders":
        # Between the set pieces: keep the calendar mirror fresh and ping
        # imminent events, but never escalate — that's what the sweep is for.
        _sync_calendar_quietly(conn)
        event_reminders(conn)
    elif command == "evening":
        send_evening(conn)
    elif command == "calendar":
        _sync_calendar_quietly(conn, loud=True)
    elif command == "test":
        push("If you're reading this, notifications work.",
             title="Life admin", tags=["wave"], actions=[_view_action("/")])
    else:
        print(__doc__)
        return 1
    return 0


def _sync_calendar_quietly(conn, loud=False):
    """Calendar problems must never suppress the brief — a stale mirror still
    beats no message at all."""
    try:
        import cal
        events = cal.sync(conn)
        if loud:
            print(f"[cal] {len(events)} events")
    except Exception as exc:                     # noqa: BLE001
        print(f"[cal] sync skipped: {exc}")


if __name__ == "__main__":
    sys.exit(main())
