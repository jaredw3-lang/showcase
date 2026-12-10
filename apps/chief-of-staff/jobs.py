"""Scheduled work, in one place: the Scheduled page and the bot jobs behind it.

Three kinds of thing run on a schedule on the Mac mini:

1. Bot jobs: instructions the bot carries out at a set time ("every Friday at
   6pm, check for new remodel invoices"). They are templates with agent=1 and
   live in this app so Alex can see, pause and change them. `fire_due` (called
   from `cos notify`, every minute) types each one into the bot's session with
   macmini-bot's `voice --task`, the same way the old repeating reminders did.
2. Recurring to-dos: ordinary templates that put a to-do on his list (recur.py).
3. Background programs: launchd jobs (syncs, backups, the to-do agent, the
   apps themselves). They stay launchd jobs; `background_jobs` only reads their
   plists so the page can show them. Nothing here starts, stops or edits them.
"""
import datetime
import os
import plistlib
import re
import subprocess
from pathlib import Path

import db
import recur

VOICE = Path(os.environ.get("BOT_VOICE", Path.home() / "code" / "macmini-bot" / "bin" / "voice"))
REMINDERS = Path(os.environ.get("BOT_REMINDERS", Path.home() / "ai-memory" / "reminders.json"))
LAUNCH_AGENTS = Path(os.environ.get("LAUNCH_AGENTS", Path.home() / "Library" / "LaunchAgents"))

# Rules that repeat at least weekly skip a missed run (a dinner check the next
# morning is noise). Rarer ones (monthly, quarterly, yearly) still run late,
# once (only the most recent missed one), because missing the quarterly
# expense report is worse than doing it a day late.
_SKIP_IF_MISSED = {"days", "weekly"}
_RETRY_MINUTES = 10


class MaybeSent(Exception):
    """voice timed out: the task may already be in the bot's session."""


def bot_send(text):
    """Type a task into the bot's session; voice exits nonzero if it couldn't."""
    try:
        out = subprocess.run([str(VOICE), "--task", text], capture_output=True, text=True, timeout=90)
    except subprocess.TimeoutExpired as exc:
        raise MaybeSent("voice timed out") from exc
    if out.returncode != 0:
        raise RuntimeError(out.stdout.strip() or out.stderr.strip() or "voice failed")


def valid_time(text):
    """'HH:MM' that is a real time of day, else None."""
    try:
        return datetime.time.fromisoformat(text).strftime("%H:%M") if len(text or "") == 5 else None
    except ValueError:
        return None


def _run_at(template, day):
    hh, mm = (template["run_time"] or "09:00").split(":")
    return datetime.datetime.combine(day, datetime.time(int(hh), int(mm)))


def _next(t, after):
    """recur.next_occurrence, but never before the job's start (anchor_date),
    whatever the rule: "weekly from March" must not run in December."""
    occ = recur.next_occurrence(t, after)
    start = datetime.date.fromisoformat(t["anchor_date"]) if t["anchor_date"] else None
    for _ in range(1000):
        if not occ or not start or occ >= start:
            return occ
        occ = recur.next_occurrence(t, max(occ, start - datetime.timedelta(days=1)))
    return None


def _cursor(t):
    """The day after which to look for the next run. A brand-new job counts
    today only if it was made before today's run time: one made at 9am for
    10am runs today, one made at 9pm for 8:30pm waits until tomorrow."""
    if t["last_due"]:
        return datetime.date.fromisoformat(t["last_due"])
    made = datetime.datetime.fromisoformat(t["created_at"] or db.now())
    if made < _run_at(t, made.date()):
        return made.date() - datetime.timedelta(days=1)
    return made.date()


def _plan(t, now):
    """(occurrence to run now or next, [missed occurrences to skip])."""
    today = now.date()
    occ, skipped = _next(t, _cursor(t)), []
    while occ and occ < today:
        nxt = _next(t, occ)
        if t["rule_kind"] in _SKIP_IF_MISSED or (nxt and nxt <= today):
            skipped.append(occ)
            occ = nxt
        else:
            break          # the latest missed rare run: run it late, once
    return occ, skipped


def next_run(template, now=None):
    """When this bot job will next be started (a datetime, possibly just past
    if it is about to fire this minute), or None."""
    now = now or datetime.datetime.now()
    try:
        occ, _ = _plan(template, now)
    except Exception:                          # noqa: BLE001 - a bad row must not break the page
        return None
    return _run_at(template, occ) if occ else None


def fire_due(conn, now=None, send=bot_send, log=print):
    """Start every bot job whose time has come. Returns the titles started.

    One run per occurrence: last_due records the occurrence that ran, so the
    minutely cron can't start it twice. A failed send leaves last_due alone and
    is retried every 10 minutes. Each job is on its own: one bad row can't stop
    the others, or the rest of cos notify."""
    now = now or datetime.datetime.now()
    started = []
    for t in db.list_templates(conn, active_only=True):
        if not t["agent"] or not t["approved"]:
            continue
        try:
            if _fire_one(conn, t, now, send, log):
                started.append(t["title"])
        except Exception as exc:              # noqa: BLE001
            log(f"bot job #{t['id']} {t['title']!r} broken: {exc}")
    return started


def _fire_one(conn, t, now, send, log):
    occ, skipped = _plan(t, now)
    if skipped:
        db.mark_job_run(conn, t["id"], skipped[-1].isoformat(),
                        f"skipped {len(skipped)} missed run(s) (Mac off or paused)")
    if not occ or _run_at(t, occ) > now:
        return False
    if (t["last_result"] or "").startswith("failed") and t["last_run_at"]:
        last_try = datetime.datetime.fromisoformat(t["last_run_at"])
        if now - last_try < datetime.timedelta(minutes=_RETRY_MINUTES):
            return False
    late = occ < now.date()
    text = (f"[Bot job j{t['id']} \"{t['title']}\", from the Chief of Staff Scheduled tab] "
            f"{t['notes'] or t['title']}")
    try:
        send(text)
        result = f"started (late, was due {occ})" if late else "started"
    except MaybeSent:
        result = "probably started (the bot was slow to confirm)"
    except Exception as exc:              # noqa: BLE001 - retried in 10 minutes
        db.set_job_result(conn, t["id"], f"failed: {exc}"[:300])
        log(f"bot job #{t['id']} {t['title']!r} failed: {exc}")
        return False
    db.mark_job_run(conn, t["id"], occ.isoformat(), result)
    db.write_log(conn, "job", f"Started bot job: {t['title']}")
    return True


def telegram_reminders(path=None):
    """The bot's repeating Telegram reminders (macmini-bot `remind --repeat`),
    shown read-only. One-offs are to-dos here already."""
    import json
    try:
        data = json.loads(Path(path or REMINDERS).read_text())
    except Exception:                         # noqa: BLE001 - missing or mid-write
        return []
    rows = []
    for r in data.get("reminders", []):
        if r.get("repeat"):
            rows.append({"id": r.get("id"), "text": r.get("text", ""),
                         "repeat": r["repeat"], "next": r.get("when", ""),
                         "to_bot": bool(r.get("to_bot"))})
    return sorted(rows, key=lambda r: r["next"])


# ------------------------------------------------------- background programs

# Plain names for the launchd jobs. Anything not listed still shows, by label.
NAMES = {
    "com.todoagent.run": ("To-do agent: works on new to-dos", "routine"),
    "com.macmini-bot.weekly": ("Weekly review", "routine"),
    "com.macmini-bot.nightly": ("Nightly journal and cleanup", "routine"),
    "com.golfcoach.weekly": ("Golf weekly recap email", "routine"),
    "com.budget.sync": ("Budget: sync from Monarch", "routine"),
    "com.budget.backup": ("Budget backup", "routine"),
    "com.recipebook.backup": ("Recipes backup", "routine"),
    "com.workouts.backup": ("Workouts backup", "routine"),
    "com.shop.cleanup": ("Shop cleanup", "routine"),
    "com.lifeadmin.cron": ("Chief of Staff: email scan and upkeep", "routine"),
    "com.lifeadmin.notify": ("Chief of Staff: reminders and bot jobs", "plumbing"),
    "com.macmini-bot.reminders": ("Bot: one-off reminders", "plumbing"),
    "com.claude.telegram": ("Alex's Telegram bot", "always"),
    "com.sambot.telegram": ("Sam's Telegram bot", "always"),
    "com.claude.remote-control": ("Claude Remote Control", "always"),
    "com.lifeadmin.web": ("Chief of Staff app", "always"),
    "com.budget.web": ("Budget app", "always"),
    "com.recipebook.web": ("Recipes app", "always"),
    "com.workouts.web": ("Workouts app", "always"),
    "com.shop.web": ("Shop app", "always"),
    "com.budget.deploy": ("Budget: installs merged updates", "plumbing"),
    "com.recipebook.deploy": ("Recipes: installs merged updates", "plumbing"),
    "com.shop.deploy": ("Shop: installs merged updates", "plumbing"),
    "com.workouts.deploy": ("Workouts: installs merged updates", "plumbing"),
}
_IGNORE = re.compile(r"^com\.(google|apple|user\.rectangle)")
_DOW = ["Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday"]


def _clock(h, m):
    return datetime.time(h, m).strftime("%-I:%M %p").lower().replace(":00", "")


def describe_schedule(plist):
    """launchd's schedule keys, in plain English."""
    if "StartInterval" in plist:
        secs = plist["StartInterval"]
        if secs < 120:
            return f"every {secs} seconds" if secs != 60 else "every minute"
        if secs < 7200:
            return f"every {secs // 60} minutes"
        return f"every {secs // 3600} hours"
    sci = plist.get("StartCalendarInterval")
    if sci:
        items = sci if isinstance(sci, list) else [sci]
        if len(items) > 1 and all(set(i) == {"Hour", "Minute"} for i in items):
            hours = sorted(i["Hour"] for i in items)
            gaps = {b - a for a, b in zip(hours, hours[1:])}
            if len(gaps) == 1:
                return f"every {gaps.pop()} hours"
            return "at " + ", ".join(_clock(i["Hour"], i["Minute"]) for i in items)
        if len(items) > 1:
            return "; ".join(describe_schedule({"StartCalendarInterval": i}) for i in items)
        i = items[0]
        if set(i) == {"Minute"}:
            return "every hour" if i["Minute"] == 0 else f"every hour at :{i['Minute']:02d}"
        when = _clock(i.get("Hour", 0), i.get("Minute", 0))
        if "Weekday" in i:
            return f"{_DOW[i['Weekday'] % 7]}s at {when}"
        if "Day" in i:
            month = f" of month {i['Month']}" if "Month" in i else " of every month"
            return f"day {i['Day']}{month} at {when}"
        return f"daily at {when}"
    if plist.get("KeepAlive"):
        return "always running"
    if plist.get("RunAtLoad"):
        return "starts with the Mac"
    return "on demand"


def _launchctl_status():
    """label -> (pid or None, last exit status) from `launchctl list`."""
    try:
        out = subprocess.run(["launchctl", "list"], capture_output=True, text=True, timeout=10).stdout
    except Exception:                         # noqa: BLE001 - page still renders
        return {}
    status = {}
    for line in out.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) == 3:
            pid, code, label = parts
            status[label] = (None if pid == "-" else int(pid), int(code) if code.lstrip("-").isdigit() else None)
    return status


def _last_ran(plist):
    """Best guess at when it last ran: its log files' modified time."""
    times = []
    for key in ("StandardOutPath", "StandardErrorPath"):
        path = plist.get(key)
        if path and os.path.exists(path):
            times.append(os.path.getmtime(path))
    return datetime.datetime.fromtimestamp(max(times)) if times else None


def background_jobs(folder=None, status=None):
    """Every launchd job in ~/Library/LaunchAgents, grouped for the page."""
    folder = Path(folder or LAUNCH_AGENTS)
    status = _launchctl_status() if status is None else status
    rows = []
    for path in sorted(folder.glob("*.plist")):
        try:
            plist = plistlib.loads(path.read_bytes())
            if not isinstance(plist, dict):
                continue
        except Exception:                     # noqa: BLE001 - skip a broken file
            continue
        label = plist.get("Label", path.stem)
        if _IGNORE.match(label):
            continue
        name, group = NAMES.get(label, (label, "routine"))
        try:
            schedule = describe_schedule(plist)
        except Exception:                     # noqa: BLE001 - odd plist: still list it
            schedule = "see its plist"
        if schedule in ("always running", "starts with the Mac") and group == "routine":
            group = "always"
        loaded = label in status
        pid, code = status.get(label, (None, None))
        if not loaded:
            health = "not loaded"
        elif plist.get("KeepAlive"):
            # A kept-alive app is fine if it is running now; its exit code is
            # from some earlier restart (-15 = told to stop) and means nothing.
            health = "ok" if pid else "not running"
        elif code not in (None, 0):
            health = f"last run failed (code {code})"
        else:
            health = "ok"
        rows.append({"label": label, "name": name, "group": group, "schedule": schedule,
                     "health": health, "ok": health == "ok",
                     # Log times only mean "last ran" for set-time jobs; interval
                     # jobs often write nothing when there is nothing to say.
                     "last_ran": _last_ran(plist) if "StartCalendarInterval" in plist else None})
    return rows
