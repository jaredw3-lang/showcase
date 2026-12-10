"""Multi-user config + per-user file paths.

Users are defined in a gitignored `users.json` at the repo root:

  {
    "alex": {"password": "...", "arccos": true,  "label": "Alex"},
    "chase": {"password": "...", "arccos": false, "label": "Chase"}
  }

Login is HTTP Basic auth: the *username* selects the user, the password validates.
Each user gets their own tips under profile/users/<name>/{fixes,learned}.md, so
nobody's fixes mix with anybody else's. Only "arccos" users have an Arccos profile
feeding the caddie; the rest run on general coaching + their own tips.
"""
import datetime
import os
import json
import re

ROOT = os.path.dirname(os.path.dirname(__file__))
USERS_PATH = os.environ.get("GOLF_USERS") or os.path.join(ROOT, "users.json")
TIPS_ROOT = os.path.join(os.environ.get("GOLF_PROFILE") or os.path.join(ROOT, "profile"), "users")


def load_users():
    """name(lowercased) -> {password, arccos, label}. Falls back to a single
    'alex' user from the old CADDIE_PASSWORD env var if users.json is absent."""
    if os.path.exists(USERS_PATH):
        raw = json.load(open(USERS_PATH))
        return {k.lower(): v for k, v in raw.items()}
    pw = os.environ.get("CADDIE_PASSWORD")
    if pw:
        return {"alex": {"password": pw, "arccos": True, "label": "Alex"}}
    return {}


def label(user, users=None):
    users = users or load_users()
    return (users.get(user, {}) or {}).get("label") or user.capitalize()


def fixes_path(user):
    return os.path.join(TIPS_ROOT, user, "fixes.md")


def learned_path(user):
    return os.path.join(TIPS_ROOT, user, "learned.md")


def ensure_dir(user):
    os.makedirs(os.path.join(TIPS_ROOT, user), exist_ok=True)


# ---------------------------------------------------------------- tip storage
#
# Two files per user, both fed to their caddie:
#   fixes.md    — "my tips": THEY write these, from the tips page. Gospel.
#   learned.md  — the caddie appends these itself, via its remember_fix tool.
#
# Both are plain markdown so they stay hand-editable, and both are parsed back
# out here so the tips page can list, delete, and promote individual entries.
# Keep the formats and these parsers together — they are the only place that
# knows the line shapes.

FIXES_HEADER = (
    "# My swing fixes\n\n"
    "Your personal misses and the swing thought that fixes each **for you**.\n"
    "The caddie reads this every round. Add/edit from the My Tips page on your phone.\n\n"
)
LEARNED_HEADER = "# Learned fixes (auto-saved by the caddie when a cue works)\n\n"

TIP_RE = re.compile(r"^- \*\*(.+?)\*\*\s+—\s+(.+?)\s*$")
# Trailing _(...)_ metadata is optional: the oldest learned lines were written
# before it existed, and they must survive a rewrite untouched.
LEARNED_RE = re.compile(r"^- \*\*(.+?)\*\*\s*->\s*(.+?)\s*(?:_\((.*?)\)_)?\s*$")
CONFIRMED_RE = re.compile(r"confirmed (\d+)×")
LEARNED_DATE_RE = re.compile(r"learned (\d{4}-\d{2}-\d{2})")


def _lines(path):
    return open(path).read().splitlines() if os.path.exists(path) else []


def load_tips(user):
    """[{situation, cue}] from fixes.md, in file order."""
    out = []
    for line in _lines(fixes_path(user)):
        m = TIP_RE.match(line)
        if m:
            out.append({"situation": m.group(1).strip(), "cue": m.group(2).strip()})
    return out


def write_tips(user, tips):
    ensure_dir(user)
    body = FIXES_HEADER + "".join(f"- **{t['situation']}** — {t['cue']}\n" for t in tips)
    with open(fixes_path(user), "w") as fh:
        fh.write(body)


def append_tip(user, situation, cue):
    tips = load_tips(user)
    tips.append({"situation": (situation or "").strip() or "General", "cue": cue.strip()})
    write_tips(user, tips)
    return tips


def load_learned(user):
    """[{situation, cue, date, count}] from learned.md, in file order.

    `count` is how many separate times the caddie has heard this cue confirmed;
    it drives auto-promotion (see caddie.save_learned)."""
    out = []
    for line in _lines(learned_path(user)):
        m = LEARNED_RE.match(line.strip())
        if not m:
            continue
        meta = m.group(3) or ""
        cm, dm = CONFIRMED_RE.search(meta), LEARNED_DATE_RE.search(meta)
        out.append({
            "situation": m.group(1).strip(),
            "cue": m.group(2).strip(),
            "date": dm.group(1) if dm else None,
            "count": int(cm.group(1)) if cm else 1,
        })
    return out


def _learned_line(e):
    bits = []
    if e.get("date"):
        bits.append(f"learned {e['date']}")
    if (e.get("count") or 1) > 1:
        bits.append(f"confirmed {e['count']}×")
    meta = f"  _({' · '.join(bits)})_" if bits else ""
    return f"- **{e['situation']}** -> {e['cue']}{meta}\n"


def write_learned(user, entries):
    """Rewrites learned.md, preserving whatever header line the file already has
    (it was hand-consolidated once, and that note is worth keeping)."""
    path = learned_path(user)
    header = LEARNED_HEADER
    existing = _lines(path)
    if existing and existing[0].startswith("#"):
        header = existing[0] + "\n\n"
    ensure_dir(user)
    with open(path, "w") as fh:
        fh.write(header + "".join(_learned_line(e) for e in entries))


def today():
    return str(datetime.date.today())
