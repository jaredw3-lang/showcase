"""What git already knows about a project folder, read live on every look.

Stored notes (next step, waiting on) are written by hand or by the bot; these
facts are not, because a stored copy of "last changed" is wrong the moment
anyone commits. Every git call is short and failure-proof: a missing folder or
a non-repo just means less to say, never a broken page.
"""
import datetime
import os
import subprocess


def _git(folder, *args):
    try:
        out = subprocess.run(["git", "-C", folder, *args], capture_output=True,
                             text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() if out.returncode == 0 else None


def git_facts(folder):
    """{'branch', 'last_at' (datetime), 'last_msg', 'unsaved' (files changed
    but not committed), 'missing'} -- or None if there is no folder at all."""
    if not folder:
        return None
    path = os.path.expanduser(folder)
    if not os.path.isdir(path):
        return {"missing": True}
    facts = {"missing": False, "branch": _git(path, "branch", "--show-current")}
    last = _git(path, "log", "-1", "--no-merges", "--format=%cI%x00%s")
    if last:
        stamp, _, msg = last.partition("\x00")
        facts["last_at"] = datetime.datetime.fromisoformat(stamp)
        facts["last_msg"] = msg
    status = _git(path, "status", "--porcelain")
    facts["unsaved"] = len(status.splitlines()) if status else 0
    return facts


def ago(when, now=None):
    """'today', 'yesterday', '5 days ago' -- coarse on purpose."""
    if not when:
        return ""
    if isinstance(when, str):          # a stored timestamp, e.g. created_at
        when = datetime.datetime.fromisoformat(when)
    now = now or datetime.datetime.now(when.tzinfo)
    days = (now.date() - when.date()).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 60:
        return f"{days} days ago"
    return f"{days // 30} months ago"


def summary(row, facts):
    """One line per project, for the Telegram bot."""
    bits = [f"p{row['id']}", row["name"]]
    if row["status"] != "active":
        bits.append(row["status"].upper())
    if facts and facts.get("missing"):
        bits.append(f"folder {row['folder']} not found")
    elif facts:
        if facts.get("last_at"):
            bits.append(f"last change {ago(facts['last_at'])}")
        if facts.get("branch") and facts["branch"] not in ("main", "master"):
            bits.append(f"on branch {facts['branch']}")
        if facts.get("unsaved"):
            bits.append(f"{facts['unsaved']} unsaved file(s)")
    line = " · ".join(bits)
    if row["next_step"]:
        line += f"\n    next: {row['next_step']}"
    if row["waiting_on"]:
        line += f"\n    waiting on: {row['waiting_on']}"
    return line
