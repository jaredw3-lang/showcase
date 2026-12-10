"""The "Work on this" button: one Claude Code session per project, on this Mac.

Each session runs in tmux (session `work-p<id>`) inside the project's folder,
with Remote Control on, so it appears by the project's name in the Claude app
on Alex's phone, where he can watch it, answer it and redirect it. Its first
message is built from the project card. When it finishes or gets stuck, it
updates the card (`cos project-set`) and tells him on Telegram (`cos tell`).

It runs inside the same tmux server as the Telegram bot on purpose: that
server has Full Disk Access, so the session doesn't stall on macOS file
popups while nobody is watching.
"""
import datetime
import os
import shlex
import subprocess

ROOT = os.path.dirname(os.path.abspath(__file__))
COS = os.path.join(ROOT, "cos")
WORK_DIR = os.path.join(ROOT, "data", "work")
# Every session STARTS here, the folder that holds all of Alex's projects and
# that he has already told Claude Code to trust, and is told to work in the
# project's own folder. Starting in the project folder itself opens with a
# "do you trust this folder?" question first (each git repo counts as its own
# project), with nobody at the Mac to answer it, so the session just sits
# there. Found on the first real run, 2026-10-11. The Telegram bot works the
# same way: it starts in ~/code and cds into a repo.
START_FOLDER = os.path.expanduser("~/code")
# A finished session stays open this long, in case Alex wants to reply to it
# in the Claude app, then closes itself (sweep(), run hourly by cron.sh).
CLOSE_AFTER = datetime.timedelta(hours=12)


def tmux_name(project):
    return f"work-p{project['id']}"


def _tmux(*args):
    return subprocess.run(["tmux", *args], capture_output=True, text=True, timeout=10)


def report_file(project_id):
    return os.path.join(WORK_DIR, f"p{project_id}.reported")


def mark_reported(project_id):
    """Called by `cos project-set`: the session has written its report-back.
    Only the file's time matters; it is compared with the session's start."""
    os.makedirs(WORK_DIR, exist_ok=True)
    with open(report_file(project_id), "w"):
        pass


def _reported_at(project):
    try:
        return datetime.datetime.fromtimestamp(os.path.getmtime(report_file(project["id"])))
    except OSError:
        return None


def _started_at(project):
    out = _tmux("display-message", "-p", "-t", tmux_name(project), "#{session_created}")
    try:
        return datetime.datetime.fromtimestamp(int(out.stdout.strip()))
    except ValueError:
        return None


def status(project):
    """None if no session; else 'busy' (working), 'done' (idle, and has
    reported back with nothing waiting on Alex) or 'waiting' (idle with a
    question, a blocker on the card, or no report yet).

    Busy/idle is read from the screen, the same way the Telegram bot's runner
    does. An idle screen alone can't tell "finished" from "asking you
    something", which made every finished session show "needs you" until Alex
    closed it by hand (2026-10-13). The report-back tells them apart: every
    session is told to run `cos project-set` when it finishes or gets stuck,
    with --waiting set only if it is stuck."""
    try:
        if _tmux("has-session", "-t", tmux_name(project)).returncode != 0:
            return None
        screen = _tmux("capture-pane", "-p", "-t", tmux_name(project)).stdout
        if "esc to interrupt" in screen:
            return "busy"
        started, reported = _started_at(project), _reported_at(project)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if reported and started and reported >= started and not project["waiting_on"]:
        return "done"
    return "waiting"


def sweep(projects, now=None):
    """Close finished sessions that have sat CLOSE_AFTER since reporting back.
    Returns the names of the projects closed."""
    now = now or datetime.datetime.now()
    closed = []
    for project in projects:
        if status(project) == "done" and now - _reported_at(project) >= CLOSE_AFTER:
            stop(project)
            closed.append(project["name"])
    return closed


def build_prompt(project, note=None):
    lines = [
        f"You're working on Alex's project “{project['name']}”, started from the "
        "“Work on this” button in his Chief of Staff app. He is probably not "
        "at the Mac; he can follow and reply to this session in the Claude app.",
        "",
    ]
    if project["about"]:
        lines.append(f"What it is: {project['about']}")
    if project["folder"]:
        lines.append(f"Folder: {project['folder']}")
    lines.append(f"Next step on the card: {project['next_step'] or '(none written)'}")
    if project["waiting_on"]:
        lines.append(f"Waiting on: {project['waiting_on']}")
    if note:
        lines += ["", f"Alex's note for this session (takes priority): {note}"]
    if project["status"] == "idea":
        # An idea has no folder and no code yet, so "do the next step in the
        # folder" means nothing. Tell it to build the first version instead,
        # and to put the new folder on the card so the project page can show it.
        lines += [
            "",
            "This is a new idea from his Ideas list: nothing has been built yet "
            "(pressing the button has moved it to Active). Turn it into a first "
            "working version. If what he wants is unclear enough that you'd be "
            "guessing at something important, ask him here first (and put the "
            f"question on the card: {COS} project-set p{project['id']} --waiting "
            "\"<the question>\"). If it's code, "
            "make a new folder under ~/code, git init it, create a private GitHub "
            "repo, and write a README and AGENTS.md. Then put the folder and a "
            f"one-line description on the card: {COS} project-set p{project['id']} "
            "--folder ~/code/<name> --about \"<one line>\". "
            "If the idea isn't a coding project, do whatever fits it.",
        ]
    lines += [
        "",
        f"Work in {project['folder'] or 'whichever folder the task needs'} "
        "(you were started in ~/code). "
        "Do the next step (or the note). Read the repo's AGENTS.md / CLAUDE.md / "
        "README first. Follow the standing rules in ~/ai-memory/AGENTS.md: branch, "
        "test, open a PR, merge it yourself, deploy. If something only Alex can "
        "do blocks you (a password, a purchase, a decision), stop and ask rather "
        "than guess.",
        "",
        "When you finish, or get blocked, always do both of these (again each "
        "time you stop after Alex replies; the app reads the card to tell "
        "finished from needs-you):",
        f"1. {COS} project-set p{project['id']} --next \"<where it stands now>\" "
        "--waiting \"<what's blocking it, or empty>\"",
        f"2. {COS} tell \"<{project['name']}: two or three plain sentences: what "
        "you did and what's next>\"",
    ]
    return "\n".join(lines)


def start(project, note=None):
    """Open the session. Returns an error message, or None on success."""
    if status(project):
        return "A session for this project is already open."
    if project["folder"] and not os.path.isdir(os.path.expanduser(project["folder"])):
        return f"Folder {project['folder']} doesn't exist."
    os.makedirs(WORK_DIR, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    prompt_file = os.path.join(WORK_DIR, f"p{project['id']}-{stamp}.txt")
    with open(prompt_file, "w") as f:
        f.write(build_prompt(project, note))
    # The prompt goes through a file, not the command line, so no quoting in
    # the card's text can break the command tmux runs.
    command = (f"claude --permission-mode auto "
               f"--remote-control {shlex.quote(project['name'])} "
               f"\"$(cat {shlex.quote(prompt_file)})\"")
    result = _tmux("new-session", "-d", "-s", tmux_name(project), "-x", "200",
                   "-y", "50", "-c", START_FOLDER, command)
    if result.returncode != 0:
        return f"Couldn't start it: {result.stderr.strip() or 'tmux failed'}"
    return None


def stop(project):
    _tmux("kill-session", "-t", tmux_name(project))
