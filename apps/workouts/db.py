"""SQLite storage. One file, `data/workouts.db`, no ORM.

THE PROGRAM IS A LIVING DOCUMENT — same idea as Recipe Book' recipes. The
workouts/blocks/exercises tables always hold the CURRENT best version of the
program. Every change to it is a row in `changes`, which records the slot as it
was before (`applied_before`) so the history reads like a list of amendments
and any one of them can be reverted.

A session freezes its own `snapshot` of the workout when it starts, so a set
logged against "Bulgarian split squat" in June still reads correctly after the
slot becomes "ATG split squat" in September.

Sets are matched across sessions by exercise NAME (case-insensitive), not slot
id: "last time" for the goblet squat is the goblet squat, whichever slot it sat
in, and a swapped-out exercise's history doesn't leak onto its replacement.
"""
import datetime
import json
import os
import re
import sqlite3

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("WORKOUTS_DB") or os.path.join(ROOT, "data", "workouts.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS workouts (
    id INTEGER PRIMARY KEY,
    code TEXT UNIQUE NOT NULL,          -- 'A', 'B', 'AM', 'PM'
    name TEXT NOT NULL,
    lede TEXT DEFAULT '',
    rotation INTEGER DEFAULT 0,         -- 1 = part of the A/B alternation
    position INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS blocks (
    id INTEGER PRIMARY KEY,
    workout_id INTEGER NOT NULL REFERENCES workouts(id),
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    meta TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS exercises (
    id INTEGER PRIMARY KEY,
    block_id INTEGER NOT NULL REFERENCES blocks(id),
    position INTEGER NOT NULL,
    name TEXT NOT NULL,
    dose TEXT DEFAULT '',               -- as written: '3 × 8–10 ea'
    note TEXT DEFAULT '',
    tag TEXT DEFAULT '',                -- '' | 'prev' | 'atg'
    pill TEXT DEFAULT '',               -- 'neck' | 'hip' | 'knee' | 'ATG'
    track TEXT DEFAULT 'none',          -- 'load' (weight+reps) | 'time' | 'none'
    active INTEGER DEFAULT 1
);
CREATE TABLE IF NOT EXISTS sessions (
    id INTEGER PRIMARY KEY,
    workout_id INTEGER NOT NULL REFERENCES workouts(id),
    started_at TEXT NOT NULL,
    finished_at TEXT,
    snapshot TEXT NOT NULL,             -- JSON: the workout as it stood at start
    feel INTEGER,                       -- 1..5
    notes TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS sets (
    id INTEGER PRIMARY KEY,
    session_id INTEGER NOT NULL REFERENCES sessions(id),
    exercise_id INTEGER,
    exercise_name TEXT NOT NULL,
    set_no INTEGER NOT NULL,
    weight REAL,                        -- lb per dumbbell; NULL = bodyweight
    reps INTEGER,
    seconds INTEGER,
    note TEXT DEFAULT '',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS sets_name ON sets(lower(exercise_name));
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    session_id INTEGER,                 -- NULL = the general coach thread
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS changes (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    session_id INTEGER,
    source TEXT DEFAULT 'manual',       -- 'coach' | 'manual' | 'seed'
    text TEXT NOT NULL,                 -- the why, in plain words
    status TEXT DEFAULT 'suggested',    -- 'suggested' | 'confirmed' | 'dismissed' | 'reverted'
    payload TEXT,                       -- JSON op, see apply_change
    applied_at TEXT,
    applied_before TEXT                 -- JSON: the slot before the change
);
CREATE TABLE IF NOT EXISTS learnings (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    learned_on TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT DEFAULT '',               -- one bullet per line
    tie TEXT DEFAULT '',                -- how it's wired into the program
    status TEXT DEFAULT 'confirmed',    -- 'suggested' | 'confirmed' | 'dismissed'
    session_id INTEGER
);
CREATE TABLE IF NOT EXISTS imports (
    id INTEGER PRIMARY KEY,
    created_at TEXT NOT NULL,
    source TEXT DEFAULT '',
    result TEXT NOT NULL,               -- JSON from importer.extract, held for review
    saved_at TEXT
);
CREATE TABLE IF NOT EXISTS pages (
    slug TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    position INTEGER DEFAULT 0,
    body TEXT DEFAULT '',               -- light markdown, see md.py
    updated_at TEXT
);
"""


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def connect(path=None):
    path = path or DB_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    return conn


def _d(row):
    return dict(row) if row is not None else None


# ---------------------------------------------------------------- dose parsing

_DOSE = re.compile(r"(\d+)\s*[×x]\s*(\d+)(?:\s*[–-]\s*(\d+))?")


def parse_dose(dose):
    """'3 × 8–10 ea' -> (3, 8, 10). '2–3 × 8' -> (3, 8, 8). None if unreadable.

    Used for how many set rows to draw and for the "top of the range last time,
    go heavier" nudge. Anything else about a dose stays as written."""
    if not dose:
        return None
    m = re.search(r"(\d+)\s*[–-]\s*(\d+)\s*[×x]\s*(\d+)(?:\s*[–-]\s*(\d+))?", dose)
    if m:
        hi = int(m.group(4) or m.group(3))
        return int(m.group(2)), int(m.group(3)), hi
    m = _DOSE.search(dose)
    if not m:
        return None
    lo = int(m.group(2))
    return int(m.group(1)), lo, int(m.group(3) or lo)


# ---------------------------------------------------------------- program

def list_workouts(conn):
    return [_d(r) for r in conn.execute("SELECT * FROM workouts ORDER BY position")]


def get_workout(conn, workout_id=None, code=None):
    if code is not None:
        row = conn.execute("SELECT * FROM workouts WHERE code = ?", (code,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM workouts WHERE id = ?", (workout_id,)).fetchone()
    return _d(row)


def workout_tree(conn, workout_id):
    """The workout with its blocks and active exercises nested, ready to render
    or to freeze into a session snapshot."""
    w = get_workout(conn, workout_id)
    if not w:
        return None
    w["blocks"] = []
    for b in conn.execute("SELECT * FROM blocks WHERE workout_id = ? ORDER BY position",
                          (workout_id,)):
        b = dict(b)
        b["exercises"] = []
        for e in conn.execute("SELECT * FROM exercises WHERE block_id = ? AND active = 1 "
                              "ORDER BY position", (b["id"],)):
            e = dict(e)
            e["plan"] = parse_dose(e["dose"])
            b["exercises"].append(e)
        w["blocks"].append(b)
    return w


def get_exercise(conn, exercise_id):
    return _d(conn.execute("SELECT * FROM exercises WHERE id = ?", (exercise_id,)).fetchone())


def get_block(conn, block_id):
    return _d(conn.execute("SELECT * FROM blocks WHERE id = ?", (block_id,)).fetchone())


def next_rotation_workout(conn):
    """A/B alternation: whichever rotation workout wasn't done last."""
    rot = [w for w in list_workouts(conn) if w["rotation"]]
    if not rot:
        return None
    last = conn.execute(
        "SELECT s.workout_id FROM sessions s JOIN workouts w ON w.id = s.workout_id "
        "WHERE w.rotation = 1 AND s.finished_at IS NOT NULL "
        "ORDER BY s.started_at DESC LIMIT 1").fetchone()
    if not last:
        return rot[0]
    ids = [w["id"] for w in rot]
    i = ids.index(last["workout_id"]) if last["workout_id"] in ids else -1
    return rot[(i + 1) % len(rot)]


# ---------------------------------------------------------------- changes

EDITABLE = ("name", "dose", "note", "track", "tag", "pill")


def add_change(conn, text, payload, status="suggested", source="manual", session_id=None):
    """Record a proposed change. Returns its id, or the id of an identical
    pending one — the coach will happily suggest the same swap twice."""
    blob = json.dumps(payload, sort_keys=True)
    dup = conn.execute("SELECT id FROM changes WHERE payload = ? AND status = 'suggested'",
                       (blob,)).fetchone()
    if dup:
        return dup["id"]
    cur = conn.execute(
        "INSERT INTO changes (created_at, session_id, source, text, status, payload) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (now(), session_id, source, text.strip(), status, blob))
    return cur.lastrowid


def get_change(conn, change_id):
    c = _d(conn.execute("SELECT * FROM changes WHERE id = ?", (change_id,)).fetchone())
    if c:
        c["payload"] = json.loads(c["payload"] or "{}")
        c["applied_before"] = json.loads(c["applied_before"]) if c["applied_before"] else None
    return c


def list_changes(conn, status=None, session_id=None):
    q, args = "SELECT id FROM changes WHERE 1=1", []
    if status:
        q += " AND status = ?"
        args.append(status)
    if session_id is not None:
        q += " AND session_id = ?"
        args.append(session_id)
    q += " ORDER BY created_at DESC, id DESC"
    return [get_change(conn, r["id"]) for r in conn.execute(q, args)]


def describe_change(conn, c):
    """One line saying what a change does to the program, for review screens."""
    p = c["payload"]
    op = p.get("op")
    if op in ("edit", "remove"):
        ex = get_exercise(conn, p.get("exercise_id"))
        before = (c["applied_before"] or {}).get("name") or (ex or {}).get("name") or "?"
        if op == "remove":
            return f"Remove {before}"
        bits = []
        if p.get("name") and p["name"] != before:
            bits.append(f"{before} → {p['name']}")
        else:
            bits.append(before)
        if p.get("dose"):
            bits.append(p["dose"])
        return " · ".join(bits)
    if op == "add":
        b = get_block(conn, p.get("block_id"))
        return f"Add {p.get('name')} ({p.get('dose', '')}) to {(b or {}).get('name', '?')}"
    return ""


def apply_change(conn, change_id):
    """Apply a confirmed change to the program. Returns True if the program changed.

    Ops:
      {"op": "edit",   "exercise_id": N, <any of EDITABLE>}   swap or retune a slot
      {"op": "add",    "block_id": N, "after_exercise_id": N|null, name, dose, note, track}
      {"op": "remove", "exercise_id": N}
    """
    c = get_change(conn, change_id)
    if not c or c["applied_at"]:
        return False
    p = c["payload"]
    op = p.get("op")
    before = None

    if op == "edit":
        ex = get_exercise(conn, p.get("exercise_id"))
        if not ex:
            return False
        fields = {k: p[k] for k in EDITABLE if k in p and p[k] not in (None, "")}
        if not fields:
            return False
        before = {k: ex[k] for k in fields}
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE exercises SET {sets} WHERE id = ?",
                     (*fields.values(), ex["id"]))
    elif op == "remove":
        ex = get_exercise(conn, p.get("exercise_id"))
        if not ex:
            return False
        before = {"active": 1, "name": ex["name"]}
        conn.execute("UPDATE exercises SET active = 0 WHERE id = ?", (ex["id"],))
    elif op == "add":
        b = get_block(conn, p.get("block_id"))
        if not b or not p.get("name"):
            return False
        after = get_exercise(conn, p.get("after_exercise_id")) if p.get("after_exercise_id") else None
        if after and after["block_id"] == b["id"]:
            pos = after["position"] + 1
        else:
            pos = (conn.execute("SELECT COALESCE(MAX(position), -1) + 1 AS n FROM exercises "
                                "WHERE block_id = ?", (b["id"],)).fetchone()["n"])
        conn.execute("UPDATE exercises SET position = position + 1 "
                     "WHERE block_id = ? AND position >= ?", (b["id"], pos))
        cur = conn.execute(
            "INSERT INTO exercises (block_id, position, name, dose, note, tag, pill, track) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (b["id"], pos, p["name"], p.get("dose", ""), p.get("note", ""),
             p.get("tag", ""), p.get("pill", ""), p.get("track") or "load"))
        before = {"added_exercise_id": cur.lastrowid}
    else:
        return False

    conn.execute("UPDATE changes SET status = 'confirmed', applied_at = ?, applied_before = ? "
                 "WHERE id = ?", (now(), json.dumps(before), change_id))
    return True


def revert_change(conn, change_id):
    c = get_change(conn, change_id)
    if not c or not c["applied_at"] or not c["applied_before"]:
        return False
    p, before = c["payload"], c["applied_before"]
    if p["op"] == "add":
        conn.execute("UPDATE exercises SET active = 0 WHERE id = ?",
                     (before["added_exercise_id"],))
    else:
        fields = {k: v for k, v in before.items() if k in EDITABLE or k == "active"}
        sets = ", ".join(f"{k} = ?" for k in fields)
        conn.execute(f"UPDATE exercises SET {sets} WHERE id = ?",
                     (*fields.values(), p["exercise_id"]))
    conn.execute("UPDATE changes SET status = 'reverted' WHERE id = ?", (change_id,))
    return True


def sync_program(conn):
    """Apply anything confirmed-but-unapplied.

    Recipe Book learned this the hard way: with several paths that can confirm
    a change, each one has to remember to apply it, and when one forgets the
    failure is invisible. Converging on every view means none of them has to."""
    for r in conn.execute("SELECT id FROM changes WHERE status = 'confirmed' "
                          "AND applied_at IS NULL").fetchall():
        apply_change(conn, r["id"])


# ---------------------------------------------------------------- sessions

def start_session(conn, workout_id):
    tree = workout_tree(conn, workout_id)
    cur = conn.execute("INSERT INTO sessions (workout_id, started_at, snapshot) VALUES (?, ?, ?)",
                       (workout_id, now(), json.dumps(tree)))
    return cur.lastrowid


def get_session(conn, session_id):
    s = _d(conn.execute(
        "SELECT s.*, w.code, w.name AS workout_name FROM sessions s "
        "JOIN workouts w ON w.id = s.workout_id WHERE s.id = ?", (session_id,)).fetchone())
    if s:
        s["snapshot"] = json.loads(s["snapshot"])
    return s


def open_session(conn):
    """The unfinished session, if any — the home screen resumes it."""
    row = conn.execute("SELECT id FROM sessions WHERE finished_at IS NULL "
                       "ORDER BY started_at DESC LIMIT 1").fetchone()
    return get_session(conn, row["id"]) if row else None


def list_sessions(conn, limit=50, finished_only=False):
    q = ("SELECT s.id, s.started_at, s.finished_at, s.feel, s.notes, w.code, w.name AS workout_name, "
         "(SELECT COUNT(*) FROM sets WHERE session_id = s.id) AS n_sets "
         "FROM sessions s JOIN workouts w ON w.id = s.workout_id ")
    if finished_only:
        q += "WHERE s.finished_at IS NOT NULL "
    q += "ORDER BY s.started_at DESC LIMIT ?"
    return [_d(r) for r in conn.execute(q, (limit,))]


def finish_session(conn, session_id, feel=None, notes=""):
    conn.execute("UPDATE sessions SET finished_at = COALESCE(finished_at, ?), feel = ?, notes = ? "
                 "WHERE id = ?", (now(), feel, notes, session_id))


def delete_session(conn, session_id):
    conn.execute("DELETE FROM sets WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM messages WHERE session_id = ?", (session_id,))
    conn.execute("DELETE FROM sessions WHERE id = ?", (session_id,))


def session_sets(conn, session_id):
    return [_d(r) for r in conn.execute(
        "SELECT * FROM sets WHERE session_id = ? ORDER BY id", (session_id,))]


def log_set(conn, session_id, exercise_name, weight=None, reps=None, seconds=None,
            note="", exercise_id=None, set_no=None):
    if set_no is None:
        set_no = conn.execute(
            "SELECT COUNT(*) AS n FROM sets WHERE session_id = ? AND lower(exercise_name) = lower(?)",
            (session_id, exercise_name)).fetchone()["n"] + 1
    cur = conn.execute(
        "INSERT INTO sets (session_id, exercise_id, exercise_name, set_no, weight, reps, seconds, "
        "note, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (session_id, exercise_id, exercise_name, set_no, weight, reps, seconds, note, now()))
    return cur.lastrowid


def update_set(conn, set_id, weight=None, reps=None, seconds=None):
    conn.execute("UPDATE sets SET weight = ?, reps = ?, seconds = ? WHERE id = ?",
                 (weight, reps, seconds, set_id))


def delete_set(conn, set_id):
    conn.execute("DELETE FROM sets WHERE id = ?", (set_id,))


def get_set(conn, set_id):
    return _d(conn.execute("SELECT * FROM sets WHERE id = ?", (set_id,)).fetchone())


def last_sets(conn, exercise_name, before_session_id=None):
    """The sets from the most recent OTHER session that did this exercise."""
    q = ("SELECT session_id FROM sets WHERE lower(exercise_name) = lower(?) ")
    args = [exercise_name]
    if before_session_id:
        q += "AND session_id != ? "
        args.append(before_session_id)
    q += "ORDER BY created_at DESC LIMIT 1"
    row = conn.execute(q, args).fetchone()
    if not row:
        return []
    return [_d(r) for r in conn.execute(
        "SELECT s.*, x.started_at FROM sets s JOIN sessions x ON x.id = s.session_id "
        "WHERE s.session_id = ? AND lower(s.exercise_name) = lower(?) ORDER BY s.set_no",
        (row["session_id"], exercise_name))]


def exercise_history(conn, exercise_name, limit=12):
    """Per-session summaries, newest first: [{started_at, sets:[...]}]."""
    rows = conn.execute(
        "SELECT s.*, x.started_at FROM sets s JOIN sessions x ON x.id = s.session_id "
        "WHERE lower(s.exercise_name) = lower(?) ORDER BY x.started_at DESC, s.set_no",
        (exercise_name,)).fetchall()
    out, by = [], {}
    for r in rows:
        r = dict(r)
        if r["session_id"] not in by:
            if len(out) >= limit:
                break
            by[r["session_id"]] = {"session_id": r["session_id"], "started_at": r["started_at"], "sets": []}
            out.append(by[r["session_id"]])
        by[r["session_id"]]["sets"].append(r)
    return out


def logged_exercise_names(conn):
    return [r["n"] for r in conn.execute(
        "SELECT exercise_name AS n, MAX(created_at) AS t FROM sets "
        "GROUP BY lower(exercise_name) ORDER BY t DESC")]


# ---------------------------------------------------------------- messages

def add_message(conn, session_id, role, content):
    conn.execute("INSERT INTO messages (session_id, role, content, created_at) VALUES (?, ?, ?, ?)",
                 (session_id, role, content, now()))


def list_messages(conn, session_id):
    if session_id is None:
        rows = conn.execute("SELECT * FROM messages WHERE session_id IS NULL ORDER BY id")
    else:
        rows = conn.execute("SELECT * FROM messages WHERE session_id = ? ORDER BY id", (session_id,))
    return [_d(r) for r in rows]


def clear_coach_thread(conn):
    conn.execute("DELETE FROM messages WHERE session_id IS NULL")


# ---------------------------------------------------------------- learnings & pages

def add_learning(conn, title, body="", tie="", status="confirmed", learned_on=None, session_id=None):
    dup = conn.execute("SELECT id FROM learnings WHERE lower(title) = lower(?) AND status != 'dismissed'",
                       (title.strip(),)).fetchone()
    if dup:
        if status == "confirmed":
            conn.execute("UPDATE learnings SET status = 'confirmed' WHERE id = ?", (dup["id"],))
        return dup["id"]
    cur = conn.execute(
        "INSERT INTO learnings (created_at, learned_on, title, body, tie, status, session_id) "
        "VALUES (?, ?, ?, ?, ?, ?, ?)",
        (now(), learned_on or datetime.date.today().isoformat(), title.strip(), body.strip(),
         tie.strip(), status, session_id))
    return cur.lastrowid


def list_learnings(conn, status="confirmed"):
    return [_d(r) for r in conn.execute(
        "SELECT * FROM learnings WHERE status = ? ORDER BY learned_on DESC, id DESC", (status,))]


def set_learning_status(conn, learning_id, status):
    conn.execute("UPDATE learnings SET status = ? WHERE id = ?", (status, learning_id))


def update_learning(conn, learning_id, title, body, tie):
    conn.execute("UPDATE learnings SET title = ?, body = ?, tie = ? WHERE id = ?",
                 (title, body, tie, learning_id))


def list_pages(conn):
    return [_d(r) for r in conn.execute("SELECT * FROM pages ORDER BY position")]


def get_page(conn, slug):
    return _d(conn.execute("SELECT * FROM pages WHERE slug = ?", (slug,)).fetchone())


def save_page(conn, slug, title, body, position=None):
    if get_page(conn, slug):
        conn.execute("UPDATE pages SET title = ?, body = ?, updated_at = ? WHERE slug = ?",
                     (title, body, now(), slug))
    else:
        conn.execute("INSERT INTO pages (slug, title, position, body, updated_at) VALUES (?, ?, ?, ?, ?)",
                     (slug, title, position or 0, body, now()))


def pending_counts(conn):
    ch = conn.execute("SELECT COUNT(*) AS n FROM changes WHERE status = 'suggested'").fetchone()["n"]
    le = conn.execute("SELECT COUNT(*) AS n FROM learnings WHERE status = 'suggested'").fetchone()["n"]
    return {"changes": ch, "learnings": le, "total": ch + le}
