#!/usr/bin/env python3
"""To-do Agent: a Claude session that actually tries the things on Alex's list.

Once a day (launchd, 5pm) `doer.py run` reads the open to-dos in the Chief
of Staff app, asks a quick, cheap Claude call which of them an agent could make
real progress on, and opens a Claude Code session for each one it picks, the
same way the app's "Work on this" button does for projects: tmux session
`todo-t<id>`, Remote Control on, so it shows up in the Claude app on Alex's
phone as "To-do: <title>".

    ./doer.py run              the daily pass (triage new to-dos, start sessions)
    ./doer.py run --dry-run    triage and say what it would start, start nothing
    ./doer.py try 25           start a session for to-do #25 now, no triage
    ./doer.py status           what it has looked at, and which sessions are open
    ./doer.py note 25 "text"   append a dated agent note to a to-do (sessions use this)
    ./doer.py stop 25          close that to-do's session

The list is read straight from the app's SQLite file, read-only. Every write
goes through `cos`, so it is logged like any other change.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shlex
import sqlite3
import subprocess
import sys

ROOT = os.path.dirname(os.path.abspath(__file__))
COS = os.path.expanduser(os.environ.get("COS", "~/code/chief-of-staff/cos"))
LIFE_DB = os.path.expanduser(os.environ.get("LIFE_DB", "~/code/chief-of-staff/data/life.db"))
STATE_PATH = os.environ.get("DOER_STATE", os.path.join(ROOT, "data", "state.json"))
PROMPT_DIR = os.path.join(ROOT, "data", "prompts")
# Alex's standing preferences about what to work on, in plain English. Read
# fresh on every triage and session, so editing the file is enough.
RULES_PATH = os.path.join(ROOT, "rules.md")
# Sessions start in ~/code, which Claude Code already trusts. Starting anywhere
# else opens with "Do you trust this folder?" and nobody is there to answer
# (learned by the Chief of Staff's work.py, 2026-10-11).
START_FOLDER = os.path.expanduser("~/code")

# Caps, so a long list can't turn into a pile of sessions burning quota.
MAX_NEW_PER_RUN = 2
MAX_OPEN_SESSIONS = 3
# A session nobody has touched for this long is closed by the next daily run.
STALE_HOURS = 48
NOTE_MARK = "🤖"


# ------------------------------------------------------------------ the list

def open_tasks(db_path=None):
    """Open, unsnoozed, top-level to-dos, each with its steps (child tasks)."""
    today = datetime.date.today().isoformat()
    conn = sqlite3.connect(f"file:{db_path or LIFE_DB}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    rows = [dict(r) for r in conn.execute(
        "SELECT id, title, notes, area, due_date, hard, due_time, parent_id, "
        "snoozed_until, defer_count FROM tasks WHERE status = 'open' ORDER BY id")]
    conn.close()
    steps = {}
    for r in rows:
        if r["parent_id"]:
            steps.setdefault(r["parent_id"], []).append(r["title"])
    tasks = []
    for r in rows:
        if r["parent_id"]:
            continue
        if r["snoozed_until"] and r["snoozed_until"] > today:
            continue
        r["steps"] = steps.get(r["id"], [])
        tasks.append(r)
    return tasks


def fingerprint(task):
    """What makes a to-do 'the same thing' for re-triage. Title only: notes are
    where the agent writes, and a pushed date is not a new job."""
    return hashlib.sha1(task["title"].strip().lower().encode()).hexdigest()[:12]


def describe(task):
    lines = [f"To-do #{task['id']}: {task['title']}"]
    if task["due_date"]:
        kind = "hard deadline" if task["hard"] else "soft date (when he meant to do it)"
        when = task["due_date"] + (f" {task['due_time']}" if task["due_time"] else "")
        lines.append(f"Date: {when} ({kind})")
    if task["area"]:
        lines.append(f"Area: {task['area']}")
    if task["defer_count"]:
        lines.append(f"Pushed back {task['defer_count']} time(s) already")
    if task["steps"]:
        lines.append("Open steps: " + "; ".join(task["steps"]))
    if task["notes"]:
        lines.append(f"Notes:\n{task['notes']}")
    return "\n".join(lines)


# ------------------------------------------------------------------ state

def load_state():
    try:
        with open(STATE_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {"tasks": {}}


def save_state(state):
    os.makedirs(os.path.dirname(STATE_PATH), exist_ok=True)
    tmp = STATE_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(state, f, indent=2, sort_keys=True)
    os.replace(tmp, STATE_PATH)


# ------------------------------------------------------------------ triage

def load_rules():
    try:
        with open(RULES_PATH) as f:
            return f.read().strip()
    except OSError:
        return ""


TRIAGE_PROMPT = """You decide whether an AI agent should try to work on one item from a person's to-do list.

The agent runs on the person's Mac and can: search and read their Gmail, use their
Chrome browser (where they're signed in to Amazon and other sites), use saved logins
from 1Password, look things up on the web, read and write files, and draft emails and
messages. It must ask the person before sending, buying, booking, paying, approving,
signing, submitting or cancelling anything, so "prepare it and ask" is a fine outcome.
It cannot be somewhere in person, make phone calls, or click macOS permission or
admin-password prompts.

Say "attempt" if the agent could make real progress: finish it, or do the legwork so
the person only has to say yes (find the email, gather the facts, draft the reply,
fill in the form, compare the options). Say "skip" if it's something only the person
can physically do, or there's nothing useful to prepare.

The person's own rules about what to work on. They override everything above:
{rules}

{task}

Reply with only JSON, no other text:
{{"verdict": "attempt" or "skip", "reason": "<one short sentence>", "plan": "<one or two sentences: what the agent would do; empty if skip>"}}"""


def parse_verdict(text):
    match = re.search(r"\{.*\}", text or "", re.S)
    if not match:
        raise ValueError(f"no JSON in triage reply: {text!r}")
    data = json.loads(match.group(0))
    if data.get("verdict") not in ("attempt", "skip"):
        raise ValueError(f"bad verdict: {data!r}")
    return {"verdict": data["verdict"], "reason": str(data.get("reason", "")),
            "plan": str(data.get("plan", ""))}


def triage(task, ask=None):
    prompt = TRIAGE_PROMPT.format(task=describe(task), rules=load_rules() or "(none)")
    if ask:
        return parse_verdict(ask(prompt))
    result = subprocess.run(["claude", "-p", "--model", "haiku", prompt],
                            capture_output=True, text=True, timeout=180, cwd=START_FOLDER)
    if result.returncode != 0:
        raise RuntimeError(f"claude -p failed: {result.stderr.strip()[:300]}")
    return parse_verdict(result.stdout)


# ------------------------------------------------------------------ sessions

SIGNIN = os.path.expanduser("~/code/assistant/bin/signin")
BOT_MCP = os.path.expanduser("~/code/assistant/bot-mcp.json")


def tmux_name(task_id):
    return f"todo-t{task_id}"


def _tmux(*args):
    return subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=10)


def session_status(task_id):
    """None if no session; 'busy' while working; 'waiting' when idle/asking."""
    try:
        if _tmux("has-session", "-t", tmux_name(task_id)).returncode != 0:
            return None
        screen = _tmux("capture-pane", "-p", "-t", tmux_name(task_id)).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    return "busy" if "esc to interrupt" in screen else "waiting"


def open_sessions():
    try:
        out = _tmux("list-sessions", "-F", "#{session_name}").stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    return [int(n[len("todo-t"):]) for n in out.split()
            if n.startswith("todo-t") and n[len("todo-t"):].isdigit()]


def session_label(task):
    title = task["title"] if len(task["title"]) <= 40 else task["title"][:39] + "…"
    return f"To-do: {title}"


def build_prompt(task, plan=""):
    doer = os.path.join(ROOT, "doer.py")
    tid = task["id"]
    lines = [
        "You're Alex's to-do agent. This item is on his Chief of Staff to-do list, and your "
        "job is to actually get it done, or get it as close to done as you safely can, so "
        "all he has to do is say yes. He is probably not at the Mac; he can follow and "
        "reply to this session in the Claude app.",
        "",
        describe(task),
    ]
    if plan:
        lines += ["", f"First idea for how to tackle it: {plan}"]
    rules = load_rules()
    if rules:
        lines += ["", f"Alex's standing rules for this agent ({RULES_PATH}); follow them:",
                  rules]
    lines += [
        "",
        "Before you start, read ~/ai-memory/AGENTS.md (standing rules, and the map of what's "
        "where) and ~/ai-memory/me.md (his preferences, including how he writes emails). Open "
        "the other files in ~/ai-memory only if the task needs them (household/shopping.md "
        "before any shopping).",
        "",
        "How to work:",
        "- Email: search with `~/code/chief-of-staff/cos mail-search <words>` (add --body to "
        "search the text) and read with `cos mail-read '<id>'`. Be thorough: look back months "
        "and search for related messages before concluding.",
        "- Browser: Alex's own Chrome via Claude in Chrome (sites he is already signed in to), "
        "or Bot Chrome for sign-ins.",
        "- Sign-ins: open the sign-in page in Bot Chrome (your mcp__botchrome__* browser "
        "tools) and run `~/code/assistant/bin/signin <url>`; it types the login "
        "from the \"Chief of Staff\" 1Password vault. Never ask him to type a password or to "
        "sign in himself.",
        "- Paying with a card (only after his yes): check out in Bot Chrome up to the card "
        "form, then run `~/code/assistant/bin/paycard <checkout url> --card \"<vault card "
        "title>\"`; it types the card from the vault (`paycard --list` shows titles and last "
        "4). Never read or type a card number yourself; it never clicks pay, you do.",
        "- Do the legwork yourself: find, read, compare, summarize, draft, fill in.",
        "- ASK FIRST, and wait for his yes in this session, before anything that goes out or "
        "is hard to undo: sending an email or message, buying, booking, paying, approving, "
        "signing, submitting a form, cancelling, deleting. Show exactly what you'd send or "
        "do. For purchases show item, total, card and address.",
        "- If it needs a decision or something only he can do, stop and ask instead of "
        "guessing.",
        "- When your work finishes the to-do (e.g. he said yes and you sent or booked it), "
        "mark it done yourself with `cos done <id>` and say so; never tell him to go tick it "
        "off. Never drop it or change its date; that's his call.",
        "",
        "When you finish, or get stuck, or need his yes, do both:",
        f"1. {doer} note {tid} \"<what you did, what you found, what's left>\"  "
        "(adds a dated note to the to-do so it's there when he opens it)",
        f"2. ~/code/chief-of-staff/cos tell \"To-do #{tid} ({task['title'][:50]}): <two or three "
        "plain sentences: what you did and what you need from him>\"",
        "Then leave this session open so he can reply here.",
    ]
    return "\n".join(lines)


def start_session(task, plan=""):
    """Open the session. Returns an error message, or None on success."""
    if session_status(task["id"]):
        return "already has an open session"
    os.makedirs(PROMPT_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    prompt_file = os.path.join(PROMPT_DIR, f"t{task['id']}-{stamp}.txt")
    with open(prompt_file, "w") as f:
        f.write(build_prompt(task, plan))
    # Through a file, so nothing in the to-do's text can break the command line.
    # Bot Chrome tools (mcp__botchrome__*), so sessions can work on sites they
    # sign in to with assistant/bin/signin. Alex OK'd this 2026-10-13.
    subprocess.run([SIGNIN, "--start"], capture_output=True, timeout=60)
    command = (f"claude --mcp-config {shlex.quote(BOT_MCP)} --permission-mode auto --chrome "
               f"--remote-control {shlex.quote(session_label(task))} "
               f"\"$(cat {shlex.quote(prompt_file)})\"")
    result = _tmux("new-session", "-d", "-s", tmux_name(task["id"]), "-x", "200",
                   "-y", "50", "-c", START_FOLDER, command)
    if result.returncode != 0:
        return result.stderr.strip() or "tmux failed"
    return None


def stop_session(task_id):
    _tmux("kill-session", "-t", tmux_name(task_id))


# ------------------------------------------------------------------ commands

def now_iso():
    return datetime.datetime.now().isoformat(timespec="seconds")


def close_stale(state, open_ids, now=None):
    """Close sessions that are idle and older than STALE_HOURS. Returns ids."""
    now = now or datetime.datetime.now()
    closed = []
    for tid in open_ids:
        started = state["tasks"].get(str(tid), {}).get("started_at")
        if not started:
            continue
        age = now - datetime.datetime.fromisoformat(started)
        if age > datetime.timedelta(hours=STALE_HOURS) and session_status(tid) == "waiting":
            stop_session(tid)
            closed.append(tid)
    return closed


def plan_run(tasks, state, open_ids):
    """Which to-dos need triage this run: never looked at, or retitled since,
    and without a session already open."""
    todo = []
    for t in tasks:
        seen = state["tasks"].get(str(t["id"]))
        if t["id"] in open_ids:
            continue
        if seen and seen.get("fingerprint") == fingerprint(t):
            continue
        todo.append(t)
    return todo


def cmd_run(args, ask=None, start=None, tell=None):
    start = start or start_session
    tell = tell or cos_tell
    state = load_state()
    open_ids = open_sessions()
    closed = [] if args.dry_run else close_stale(state, open_ids)
    open_ids = [i for i in open_ids if i not in closed]
    candidates = plan_run(open_tasks(args.db), state, open_ids)
    room = min(MAX_NEW_PER_RUN, MAX_OPEN_SESSIONS - len(open_ids))
    started, skipped, deferred = [], [], []
    for t in candidates:
        if len(started) >= room:
            # No room left today. Not triaged and not recorded, so the next
            # run looks at it; asking Claude about it now would be wasted.
            deferred.append(t)
            continue
        try:
            v = triage(t, ask)
        except Exception as e:  # one bad reply shouldn't stop the run
            print(f"#{t['id']} triage failed: {e}")
            continue
        entry = {"title": t["title"], "fingerprint": fingerprint(t),
                 "triaged_at": now_iso(), **v}
        if v["verdict"] == "skip":
            skipped.append((t, v))
            print(f"#{t['id']} skip: {v['reason']}")
        elif args.dry_run:
            started.append((t, v))
            print(f"#{t['id']} would attempt: {v['plan']}")
        else:
            err = start(t, v["plan"])
            if err:
                print(f"#{t['id']} couldn't start: {err}")
                continue
            entry["started_at"] = now_iso()
            started.append((t, v))
            print(f"#{t['id']} started session {tmux_name(t['id'])}: {v['plan']}")
        if not args.dry_run:
            state["tasks"][str(t["id"])] = entry
    if not args.dry_run:
        save_state(state)
        if started:
            names = "; ".join(f"#{t['id']} {t['title']}" for t, _ in started)
            tell(f"To-do agent: working on {names}. Each one is a session in the "
                 "Claude app named \"To-do: …\"; I'll ask there before sending or "
                 "buying anything.")
    if deferred:
        print("Left for the next run (no room): " + ", ".join(f"#{t['id']}" for t in deferred))
    if not candidates:
        print("Nothing new on the list.")


def cmd_try(args, start=None):
    start = start or start_session
    task = next((t for t in open_tasks(args.db) if t["id"] == args.id), None)
    if not task:
        sys.exit(f"No open, unsnoozed to-do #{args.id}.")
    err = start(task, "")
    if err:
        sys.exit(f"Couldn't start: {err}")
    state = load_state()
    state["tasks"][str(task["id"])] = {
        "title": task["title"], "fingerprint": fingerprint(task), "verdict": "attempt",
        "reason": "asked for by hand", "plan": "", "triaged_at": now_iso(),
        "started_at": now_iso()}
    save_state(state)
    print(f"Started {tmux_name(task['id'])} ({session_label(task)}).")


def cmd_status(args):
    state = load_state()
    open_ids = open_sessions()
    for tid, e in sorted(state["tasks"].items(), key=lambda kv: int(kv[0])):
        live = session_status(int(tid)) if int(tid) in open_ids else None
        tag = f" [session {live}]" if live else ""
        print(f"#{tid} {e['verdict']}{tag} · {e['title']}\n    {e['reason']}")
    if not state["tasks"]:
        print("Hasn't looked at anything yet.")


def append_note(old, text, today=None):
    today = today or datetime.date.today().isoformat()
    line = f"{NOTE_MARK} {today}: {text.strip()}"
    return f"{old.rstrip()}\n\n{line}" if old and old.strip() else line


def cmd_note(args):
    conn = sqlite3.connect(f"file:{args.db or LIFE_DB}?mode=ro", uri=True)
    row = conn.execute("SELECT notes FROM tasks WHERE id = ?", (args.id,)).fetchone()
    conn.close()
    if not row:
        sys.exit(f"No to-do #{args.id}.")
    notes = append_note(row[0], " ".join(args.text))
    subprocess.run([COS, "edit", str(args.id), "--notes", notes], check=True)


def cos_tell(text):
    subprocess.run([COS, "tell", text], check=False)


def main(argv=None):
    p = argparse.ArgumentParser(prog="doer", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--db", help="Chief of Staff database (default: the live one)")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--dry-run", action="store_true")
    r.set_defaults(fn=cmd_run)
    t = sub.add_parser("try")
    t.add_argument("id", type=int)
    t.set_defaults(fn=cmd_try)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    n = sub.add_parser("note")
    n.add_argument("id", type=int)
    n.add_argument("text", nargs="+")
    n.set_defaults(fn=cmd_note)
    s = sub.add_parser("stop")
    s.add_argument("id", type=int)
    s.set_defaults(fn=lambda a: stop_session(a.id))
    args = p.parse_args(argv)
    args.fn(args)


if __name__ == "__main__":
    main()
