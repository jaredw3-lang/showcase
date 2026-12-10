"""Schema and every query. Nothing else touches SQLite directly.

Five kinds of thing live here and they are deliberately NOT the same table:

  tasks        — something you decided to do. Only you create these.

                 One date, `due_date`, and a `hard` flag. A soft date is the
                 day you mean to do it: miss it and the task rolls forward onto
                 today, marked "you said Tuesday". A hard date is a real
                 deadline -- the bill, the form, the renewal: miss it and the
                 task goes red under Overdue. There used to be two columns, a
                 deadline and a separate "I'll do it" day; Alex found two
                 dates per task confusing (2026-10-12), and the only thing the
                 second date bought -- telling a bill from a plan -- is what
                 the flag keeps. `do_date` still exists on old databases and
                 is no longer read.
  templates    — recurring obligations that spawn tasks on a schedule.
  cal_events   — a read-only mirror of your iCloud calendar. Never edited here.
  suggestions  — things a machine THINKS about your list, from email. Two
                 kinds: kind='task' proposes new work, kind='done' proposes
                 ticking something off. BOTH are inert until you accept one.
                 A scan can never put work on your list, and it can never take
                 work off it either.

                 The second direction is if anything the more dangerous one. A
                 wrong suggestion is noise you can see and dismiss; a wrong
                 tick-off would hide something you still owe, and you would
                 never find out it happened. So it asks.
  email_reviews — every email the scanner has already judged, including the
                  ordinary messages that produced no suggestion. This is what
                  keeps a later scan from paying to reread the same mail.
  reminders    — "tell me this at 4pm". A one-shot ping at a wall-clock time,
                 NOT a to-do. Kept separate because a task is work you owe and
                 carries defer counts and escalation; a reminder is a single
                 nudge that is over the moment it fires.

That last split is the whole trust model of the app. If Gmail parsing put tasks
straight on the list, one bad read of a marketing email poisons the thing you're
supposed to look at every morning, and you'd stop looking.
"""
import datetime
import os
import sqlite3

ROOT = os.path.dirname(os.path.abspath(__file__))
LIVE_DB_PATH = os.path.join(ROOT, "data", "life.db")
DB_PATH = os.environ.get("LIFE_DB") or LIVE_DB_PATH


def remove_scratch_db():
    """Delete the database file, for tests. Refuses to touch the live list:
    a test once deleted data/life.db because db was imported before its
    LIFE_DB override (2026-10-11)."""
    if os.path.realpath(DB_PATH) == os.path.realpath(LIVE_DB_PATH):
        raise RuntimeError("refusing to delete the live database " + DB_PATH)
    if os.path.exists(DB_PATH):
        os.remove(DB_PATH)

AREAS = ["Home", "Money", "Health", "Family", "Work", "Golf", "Admin"]

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id            INTEGER PRIMARY KEY,
    title         TEXT NOT NULL,
    notes         TEXT,
    area          TEXT,
    due_date      TEXT,              -- THE date: 'YYYY-MM-DD'. NULL = no date.
    hard          INTEGER NOT NULL DEFAULT 0,     -- 1 = a real deadline; see above
    due_time      TEXT,              -- 'HH:MM' local, optional
    status        TEXT NOT NULL DEFAULT 'open',   -- open | done | dropped
    priority      INTEGER NOT NULL DEFAULT 0,     -- 1 = today's must-do
    est_minutes   INTEGER,
    created_at    TEXT NOT NULL,
    done_at       TEXT,
    snoozed_until TEXT,              -- hidden from the list until this date
    defer_count   INTEGER NOT NULL DEFAULT 0,     -- how often you've pushed it
    last_nudge_at TEXT,
    nudge_level   INTEGER NOT NULL DEFAULT 0,     -- escalation rung
    template_id   INTEGER,           -- set if spawned by a recurring template
    source        TEXT DEFAULT 'manual',   -- manual | template | email | agent | shortcut
    source_ref    TEXT,
    parent_id     INTEGER            -- a step of a bigger thing; see below
);
CREATE INDEX IF NOT EXISTS idx_tasks_open ON tasks(status, due_date);

CREATE TABLE IF NOT EXISTS templates (
    id            INTEGER PRIMARY KEY,
    title         TEXT NOT NULL,
    notes         TEXT,
    area          TEXT,
    rule_kind     TEXT NOT NULL,     -- days | weekly | monthly | yearly
    rule_n        INTEGER,           -- days: every N days
    rule_dow      INTEGER,           -- weekly: 0=Mon .. 6=Sun
    rule_day      INTEGER,           -- monthly/yearly: day of month
    rule_month    INTEGER,           -- yearly: 1-12
    lead_days     INTEGER NOT NULL DEFAULT 0,     -- surface it N days early
    active        INTEGER NOT NULL DEFAULT 1,
    anchor_date   TEXT,              -- 'days' rules count from here
    last_due      TEXT,              -- most recent due date already spawned
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS cal_events (
    uid        TEXT PRIMARY KEY,
    calendar   TEXT,
    title      TEXT,
    starts_at  TEXT,                 -- ISO local, or 'YYYY-MM-DD' when all-day
    ends_at    TEXT,
    all_day    INTEGER NOT NULL DEFAULT 0,
    location   TEXT,
    synced_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_events_start ON cal_events(starts_at);

CREATE TABLE IF NOT EXISTS suggestions (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL DEFAULT 'task',      -- task | done
    title       TEXT NOT NULL,
    notes       TEXT,
    area        TEXT,
    due_date    TEXT,
    source      TEXT NOT NULL,       -- email
    source_ref  TEXT,                -- message id, so we never re-suggest it
    source_desc TEXT,                -- "from Chase, Aug 7" — provenance you can judge
    rationale   TEXT,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending | accepted | dismissed
    task_id     INTEGER,           -- kind='task': the task CREATED on accept
    completes_task_id INTEGER,     -- kind='done': the open task it says is finished
    created_at  TEXT NOT NULL,
    decided_at  TEXT,
    notified_at TEXT                   -- when he was asked about it, so once only
);
CREATE INDEX IF NOT EXISTS idx_sugg_ref ON suggestions(source_ref);

CREATE TABLE IF NOT EXISTS email_reviews (
    source_ref  TEXT PRIMARY KEY,      -- Gmail Message-ID
    reviewed_at TEXT NOT NULL,
    outcome     TEXT NOT NULL          -- triage_rejected | model_rejected | suggested
);

CREATE TABLE IF NOT EXISTS kv (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS log (
    id     INTEGER PRIMARY KEY,
    at     TEXT NOT NULL,
    kind   TEXT NOT NULL,
    detail TEXT
);

CREATE TABLE IF NOT EXISTS reminders (
    id         INTEGER PRIMARY KEY,
    text       TEXT NOT NULL,
    remind_at  TEXT NOT NULL,        -- 'YYYY-MM-DD HH:MM', LOCAL wall clock
    task_id    INTEGER,              -- optional link to the task it's about
    created_at TEXT NOT NULL,
    sent_at    TEXT                  -- NULL until delivered; set once, never resent
);
CREATE INDEX IF NOT EXISTS idx_reminders_due ON reminders(sent_at, remind_at);

CREATE TABLE IF NOT EXISTS booking_jobs (
    id          INTEGER PRIMARY KEY,
    kind        TEXT NOT NULL DEFAULT 'spothero',
    book_date   TEXT NOT NULL,       -- 'YYYY-MM-DD'
    start_time  TEXT NOT NULL,       -- 'HH:MM:SS' local
    end_time    TEXT NOT NULL,
    status      TEXT NOT NULL DEFAULT 'pending',  -- pending|claimed|done|failed
    paid_with   TEXT,                -- 'credit' | 'united card'
    charged     REAL,                -- what actually hit the card
    note        TEXT,
    created_at  TEXT NOT NULL,
    claimed_at  TEXT,
    finished_at TEXT,
    notified_at TEXT                 -- when he was told, so he is told once
);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON booking_jobs(status, id);

-- The things Alex is building with Claude (and anything else bigger than a
-- task). Hand-kept fields only: what git already knows (last change, branch,
-- unsaved work) is read live from `folder` by projects.py, never stored, so it
-- cannot go stale.
CREATE TABLE IF NOT EXISTS projects (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL UNIQUE,
    folder     TEXT,                 -- e.g. ~/code/teebooker; NULL if not code
    status     TEXT NOT NULL DEFAULT 'active',   -- idea|active|paused|done
    about      TEXT,                 -- one line: what it is
    next_step  TEXT,                 -- where it was left / what's next
    waiting_on TEXT,                 -- what's blocking it, if anything
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Travel (2026-10-19). A trip is a stretch of days away; its items are what is
-- actually booked for it. Unlike tasks, the nightly email scan WRITES these
-- directly (travel.py says why that is safe here and not for tasks).
CREATE TABLE IF NOT EXISTS trips (
    id         INTEGER PRIMARY KEY,
    name       TEXT NOT NULL,        -- usually the destination city
    start_date TEXT,
    end_date   TEXT,
    no_flight  INTEGER NOT NULL DEFAULT 0,   -- 1: driving, no flight to book
    no_stay    INTEGER NOT NULL DEFAULT 0,   -- 1: staying with someone / day trip
    notes      TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS trip_items (
    id           INTEGER PRIMARY KEY,
    trip_id      INTEGER NOT NULL,
    kind         TEXT NOT NULL,      -- flight|stay|car|train|other
    direction    TEXT,               -- flights: out|back|other
    status       TEXT NOT NULL DEFAULT 'booked',   -- booked|cancelled
    title        TEXT NOT NULL,      -- "United SFO → ORD", "Lakeview Hotel"
    provider     TEXT,
    confirmation TEXT,
    start_date   TEXT,               -- departure / check-in / pick-up
    start_time   TEXT,
    end_date     TEXT,               -- arrival / check-out / drop-off
    end_time     TEXT,
    place        TEXT,               -- route for flights, address for stays
    city         TEXT,
    details      TEXT,               -- flight numbers, seats, room, price
    source_ref   TEXT,               -- Message-ID of the email it came from
    source_desc  TEXT,
    change_note  TEXT,               -- "Changed 19 Oct: was 3:10pm"
    created_at   TEXT NOT NULL,
    updated_at   TEXT NOT NULL
);

-- Every email the travel scan has already read, so the nightly run never pays
-- to read the same confirmation twice.
CREATE TABLE IF NOT EXISTS travel_reviews (
    message_id  TEXT PRIMARY KEY,
    reviewed_at TEXT NOT NULL,
    outcome     TEXT
);

-- Social (2026-10-19): plans with friends for Alex, Sam, or both. Mostly
-- mirrored from the shared iCloud calendar (cal_key set), plus reservations
-- and tickets found in email that aren't on it yet, plus anything typed in.
-- social.py explains the sync and why calendar rows keep hand-set fields.
CREATE TABLE IF NOT EXISTS social_events (
    id             INTEGER PRIMARY KEY,
    cal_key        TEXT UNIQUE,       -- calendar UID (uid@start for a repeat)
    source         TEXT NOT NULL,     -- calendar|email|hand
    title          TEXT NOT NULL,
    start_date     TEXT,
    start_time     TEXT,
    end_date       TEXT,
    end_time       TEXT,
    place          TEXT,
    who            TEXT NOT NULL DEFAULT 'both',   -- sam|alex|both
    who_by_hand    INTEGER NOT NULL DEFAULT 0,
    social         INTEGER NOT NULL DEFAULT 1,     -- 0: a calendar entry that isn't a plan (doctor, movers)
    social_by_hand INTEGER NOT NULL DEFAULT 0,
    status         TEXT NOT NULL DEFAULT 'on',     -- on|cancelled
    confirmation   TEXT,
    details        TEXT,              -- party size, seats, order number
    source_ref     TEXT,              -- Message-ID of the email, when there is one
    source_desc    TEXT,
    change_note    TEXT,
    cal_href       TEXT,              -- the event's URL on iCloud, for edit/delete
    cal_etag       TEXT,
    all_day        INTEGER NOT NULL DEFAULT 0,
    repeats        INTEGER NOT NULL DEFAULT 0,   -- part of a series: edit on a phone
    created_at     TEXT NOT NULL,
    updated_at     TEXT NOT NULL
);

-- The in-app assistant's conversations (assistant.py), so a follow-up
-- ("which shower?" / "Emma's") continues the same exchange.
CREATE TABLE IF NOT EXISTS assistant_chats (
    id         INTEGER PRIMARY KEY,
    user       TEXT NOT NULL,         -- sam|alex
    messages   TEXT NOT NULL,         -- JSON, the API message list
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

-- Alex's standing packing list (2026-12-02), shown under Travel. One list
-- for every trip: "Clear all" unticks everything, it never deletes items.
CREATE TABLE IF NOT EXISTS packing_items (
    id       INTEGER PRIMARY KEY,
    section  TEXT NOT NULL,
    label    TEXT NOT NULL,
    position INTEGER NOT NULL DEFAULT 0,
    packed   INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS social_reviews (
    message_id  TEXT PRIMARY KEY,
    reviewed_at TEXT NOT NULL,
    outcome     TEXT
);
"""


def connect():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


# Columns added after a table first shipped. CREATE TABLE IF NOT EXISTS does
# nothing to a table that already exists, so a new column has to be added
# explicitly or it simply never appears on the live database -- silently, since
# every query that does not mention it keeps working.
#
# The fourth item is a statement to run ONCE, right after the column is added.
# A new column arrives NULL on every existing row, which is fine for a column
# nothing existed for before and wrong for one that replaces the meaning of an
# old column. do_date is the second kind: until this change `due_date` WAS the
# plan, so without the backfill the Today screen would come up empty on the
# first load after a deploy -- with every task still there, and no error
# anywhere. A column that changes what an existing column means needs a backfill
# or it silently rewrites history.
MIGRATIONS = [
    ("suggestions", "notified_at", "TEXT", None),
    ("tasks", "parent_id", "INTEGER", None),
    ("tasks", "do_date", "TEXT",
     "UPDATE tasks SET do_date = due_date WHERE do_date IS NULL"),
    ("suggestions", "kind", "TEXT",
     "UPDATE suggestions SET kind = 'task' WHERE kind IS NULL"),
    ("suggestions", "completes_task_id", "INTEGER", None),
    # Back to one date (2026-10-12). Where a task had both, a plan EARLIER than
    # the deadline means the deadline was real: keep it, hard. A plan on or
    # after the deadline means the deadline was not really one (nobody plans
    # to miss a bill), so the plan wins and the task is soft. A task with only
    # a deadline is hard; one with only a plan is soft and takes the plan.
    ("tasks", "hard", "INTEGER NOT NULL DEFAULT 0", (
        "UPDATE tasks SET hard = 1 WHERE due_date IS NOT NULL "
        "AND (do_date IS NULL OR do_date < due_date)",
        "UPDATE tasks SET due_date = do_date WHERE hard = 0 AND do_date IS NOT NULL",
    )),
    # A to-do with a time pings Telegram at that time (2026-10-13). Ones whose
    # day has already gone count as pinged, or the first run sends a backlog.
    ("tasks", "pinged_at", "TEXT",
     "UPDATE tasks SET pinged_at = datetime('now') "
     "WHERE due_time IS NOT NULL AND due_date < date('now', 'localtime')"),
    # Calendar tab (2026-10-19): what editing a shared-calendar event needs.
    ("social_events", "cal_href", "TEXT", None),
    ("social_events", "cal_etag", "TEXT", None),
    ("social_events", "all_day", "INTEGER NOT NULL DEFAULT 0", None),
    ("social_events", "repeats", "INTEGER NOT NULL DEFAULT 0", None),
    # Scheduled page (2026-12-07): a template can be a job the bot does
    # ("agent"), started at run_time on its due day, instead of a to-do for
    # Alex. last_run_at/last_result show on the page.
    ("templates", "agent", "INTEGER NOT NULL DEFAULT 0", None),
    ("templates", "run_time", "TEXT", None),
    ("templates", "last_run_at", "TEXT", None),
    ("templates", "last_result", "TEXT", None),
    # A bot job made from the command line (any agent with a shell, including
    # ones that read untrusted email) waits for Alex's Approve on the
    # Scheduled tab, behind the app password, before it ever runs.
    ("templates", "approved", "INTEGER NOT NULL DEFAULT 1", None),
]


def _migrate(conn):
    for table, column, coltype, backfill in MIGRATIONS:
        have = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        if column in have:
            continue
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {coltype}")
        print(f"[db] added {table}.{column}")
        if backfill:
            statements = (backfill,) if isinstance(backfill, str) else backfill
            changed = sum(conn.execute(sql).rowcount for sql in statements)
            print(f"[db] backfilled {table}.{column} on {changed} row(s)")
    conn.commit()


def init():
    os.makedirs(os.path.dirname(DB_PATH), exist_ok=True)
    conn = connect()
    conn.executescript(SCHEMA)
    _migrate(conn)
    _seed_packing(conn)
    conn.commit()
    return conn


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def today():
    return datetime.date.today().isoformat()


# ---------------------------------------------------------------- key/value

def get_kv(conn, key, default=None):
    row = conn.execute("SELECT value FROM kv WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_kv(conn, key, value):
    conn.execute(
        "INSERT INTO kv (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )
    conn.commit()


def write_log(conn, kind, detail=""):
    conn.execute("INSERT INTO log (at, kind, detail) VALUES (?, ?, ?)", (now(), kind, detail))
    conn.commit()


def recent_log(conn, limit=50):
    return conn.execute("SELECT * FROM log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


# -------------------------------------------------------------------- tasks

# A task with `parent_id` set is a step of a bigger thing. The parent is a
# project: it is not itself something you can sit down and do, which is exactly
# why it would otherwise be pushed forever.
#
# So a parent that still has an open child is represented on every list and in
# every nudge BY that child, never by itself. Showing both means one project
# appears twice on the screen you rely on and escalates at you twice, and the
# ladder in nudge.py would then be counting pushes on a row nobody can act on.
# The "Everything" page is the one deliberate exception -- it passes
# include_parents so a project can be seen whole.
NOT_A_BLOCKED_PARENT = ("id NOT IN (SELECT parent_id FROM tasks "
                        "WHERE parent_id IS NOT NULL AND status = 'open')")


def add_task(conn, title, notes=None, area=None, due_date=None, due_time=None,
             priority=0, est_minutes=None, template_id=None, source="manual",
             source_ref=None, parent_id=None, hard=False):
    cur = conn.execute(
        "INSERT INTO tasks (title, notes, area, due_date, hard, due_time, priority, "
        "est_minutes, created_at, template_id, source, source_ref, parent_id) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (title.strip(), notes, area, due_date or None, 1 if hard and due_date else 0,
         due_time or None, priority,
         est_minutes, now(), template_id, source, source_ref, parent_id),
    )
    conn.commit()
    return cur.lastrowid


def get_task(conn, task_id):
    return conn.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()


def update_task(conn, task_id, **fields):
    allowed = {"title", "notes", "area", "due_date", "hard", "due_time",
               "priority", "est_minutes", "status", "snoozed_until", "parent_id"}
    sets, vals = [], []
    for key, value in fields.items():
        if key in allowed:
            sets.append(f"{key} = ?")
            if key == "hard":
                value = 1 if value else 0
            vals.append(value if value != "" else None)
    if not sets:
        return
    if "due_date" in fields or "due_time" in fields:
        sets.append("pinged_at = NULL")        # a new time earns a new ping
    vals.append(task_id)
    conn.execute(f"UPDATE tasks SET {', '.join(sets)} WHERE id = ?", vals)
    conn.commit()


def complete_task(conn, task_id):
    conn.execute("UPDATE tasks SET status='done', done_at=? WHERE id=?", (now(), task_id))
    conn.commit()


def reopen_task(conn, task_id):
    conn.execute("UPDATE tasks SET status='open', done_at=NULL WHERE id=?", (task_id,))
    conn.commit()


def drop_task(conn, task_id):
    """Explicitly deciding NOT to do something is a real outcome, not a deletion.

    Kept so the app can tell the difference between 'never got to it' and
    'looked at it and decided no' — only the first deserves a harder nudge."""
    conn.execute("UPDATE tasks SET status='dropped', done_at=? WHERE id=?", (now(), task_id))
    conn.commit()


def delete_task(conn, task_id):
    """Deletes the task and any steps hanging off it, and says how many.

    There is no foreign key doing this: parent_id is a plain column, so SQLite
    would happily leave the steps behind as rows that belong to nothing and
    appear nowhere, since every list either nests them under a parent or hides
    them. Orphans you cannot see are worse than orphans you can.
    """
    steps = conn.execute("SELECT COUNT(*) AS n FROM tasks WHERE parent_id = ?",
                         (task_id,)).fetchone()["n"]
    conn.execute("DELETE FROM tasks WHERE parent_id = ?", (task_id,))
    conn.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    conn.commit()
    return steps


def defer_task(conn, task_id, new_date):
    """Move the date and REMEMBER that you moved it. A hard deadline stays
    hard: pushing a bill is allowed, but it is still a bill.

    defer_count is what makes the app able to say 'this is the fourth time' —
    a plain to-do list forgets, which is exactly how things rot for months."""
    conn.execute(
        "UPDATE tasks SET due_date = ?, defer_count = defer_count + 1, "
        "nudge_level = 0 WHERE id = ?",
        (new_date, task_id),
    )
    conn.commit()


def snooze_task(conn, task_id, until_date):
    conn.execute("UPDATE tasks SET snoozed_until = ? WHERE id = ?", (until_date, task_id))
    conn.commit()


def list_tasks(conn, status="open", area=None, include_snoozed=False, limit=None,
               include_parents=False):
    sql = "SELECT * FROM tasks WHERE status = ?"
    params = [status]
    if area:
        sql += " AND area = ?"
        params.append(area)
    if not include_snoozed:
        sql += " AND (snoozed_until IS NULL OR snoozed_until <= ?)"
        params.append(today())
    if not include_parents:
        sql += f" AND {NOT_A_BLOCKED_PARENT}"
    # Undated items sort last so they can't crowd out committed ones.
    sql += " ORDER BY due_date IS NULL, due_date, hard DESC, priority DESC, id"
    if limit:
        sql += f" LIMIT {int(limit)}"
    return conn.execute(sql, params).fetchall()


# Every task list shares these two conditions, and forgetting either is how a
# snoozed task reappears or a project starts nagging twice.
_VISIBLE = ("status='open' AND (snoozed_until IS NULL OR snoozed_until <= :today) "
            f"AND {NOT_A_BLOCKED_PARENT}")


def overdue_tasks(conn):
    """A HARD deadline has passed. The loudest thing the app has to say."""
    return conn.execute(
        f"SELECT * FROM tasks WHERE {_VISIBLE} "
        "AND hard = 1 AND due_date IS NOT NULL AND due_date < :today "
        "ORDER BY due_date, priority DESC",
        {"today": today()},
    ).fetchall()


def planned_for(conn, day=None):
    """Everything dated `day` or earlier -- including days you skipped.

    `<= day` rather than `= day` on purpose: a soft date you did not keep does
    not quietly disappear the next morning, it rolls forward and keeps looking
    at you. A hard deadline already gone past is left out, because
    overdue_tasks says it louder and one task must not fill two sections.
    """
    day = day or today()
    return conn.execute(
        f"SELECT * FROM tasks WHERE {_VISIBLE} "
        "AND due_date IS NOT NULL AND due_date <= :day "
        "AND NOT (hard = 1 AND due_date < :today) "
        "ORDER BY due_date, hard DESC, priority DESC, due_time",
        {"day": day, "today": today()},
    ).fetchall()


def planned_between(conn, start, end):
    """Everything dated in a stretch of days ahead. Inclusive on both ends."""
    return conn.execute(
        f"SELECT * FROM tasks WHERE {_VISIBLE} "
        "AND due_date IS NOT NULL AND due_date >= :start AND due_date <= :end "
        "ORDER BY due_date, hard DESC, priority DESC, due_time",
        {"start": start, "end": end, "today": today()},
    ).fetchall()


def slipped_tasks(conn):
    """A soft date came and went. Not overdue -- nothing outside you forces it
    -- but a broken promise, and without this list a task with no deadline
    could be skipped forever in silence, which is exactly the rot the app
    exists to prevent."""
    return conn.execute(
        f"SELECT * FROM tasks WHERE {_VISIBLE} "
        "AND hard = 0 AND due_date IS NOT NULL AND due_date < :today "
        "ORDER BY due_date, priority DESC",
        {"today": today()},
    ).fetchall()


def unscheduled(conn):
    """No date. The honest Someday: nothing is pulling on it."""
    return conn.execute(
        f"SELECT * FROM tasks WHERE {_VISIBLE} "
        "AND due_date IS NULL "
        "ORDER BY priority DESC, id",
        {"today": today()},
    ).fetchall()


def snoozed_tasks(conn):
    """Open tasks hidden until a later date, soonest back first."""
    return conn.execute(
        "SELECT * FROM tasks WHERE status='open' AND snoozed_until > ? "
        "ORDER BY snoozed_until, id", (today(),)).fetchall()


def completed_since(conn, since_date):
    return conn.execute(
        "SELECT * FROM tasks WHERE status='done' AND done_at >= ? ORDER BY done_at DESC",
        (since_date,),
    ).fetchall()


def stale_tasks(conn, min_defers=3):
    """Things you keep pushing. The app's job is to name these out loud."""
    return conn.execute(
        "SELECT * FROM tasks WHERE status='open' AND defer_count >= ? "
        f"AND {NOT_A_BLOCKED_PARENT} "
        "ORDER BY defer_count DESC, due_date",
        (min_defers,),
    ).fetchall()


def children(conn, task_id):
    """Every step of a project, done ones included -- the detail page shows the
    whole shape, not just what is left."""
    return conn.execute(
        "SELECT * FROM tasks WHERE parent_id = ? "
        "ORDER BY status = 'open' DESC, due_date IS NULL, due_date, id",
        (task_id,),
    ).fetchall()


def child_progress(conn):
    """{parent_id: (done, total)} for every task that has steps.

    One query rather than one per row: the Everything page would otherwise do a
    count for each of a few hundred tasks to draw "2 of 4 done".
    """
    rows = conn.execute(
        "SELECT parent_id, "
        "  SUM(status != 'open') AS closed, COUNT(*) AS total "
        "FROM tasks WHERE parent_id IS NOT NULL GROUP BY parent_id"
    ).fetchall()
    return {r["parent_id"]: (r["closed"], r["total"]) for r in rows}


def find_open_task(conn, matches, exclude_id=None):
    """The first open task `matches(title)` calls the same thing, or None.

    What counts as "the same" belongs to capture.py, not here -- it is a
    question about English, not about storage -- so the comparison is passed in
    rather than written as SQL.
    """
    for row in conn.execute("SELECT id, title FROM tasks WHERE status='open' "
                            "AND id IS NOT ? ORDER BY id", (exclude_id,)):
        if matches(row["title"]):
            return row
    return None


def mark_nudged(conn, task_id, level):
    conn.execute("UPDATE tasks SET last_nudge_at = ?, nudge_level = ? WHERE id = ?",
                 (now(), level, task_id))
    conn.commit()


def counts(conn):
    row = conn.execute(
        "SELECT "
        " (SELECT COUNT(*) FROM tasks WHERE status='open') AS open, "
        f" (SELECT COUNT(*) FROM tasks WHERE status='open' AND hard = 1 "
        f"  AND due_date < :today AND {NOT_A_BLOCKED_PARENT}) AS overdue, "
        # Has to agree with planned_for, or the badge and the page it links to
        # disagree.
        f" (SELECT COUNT(*) FROM tasks WHERE status='open' AND due_date <= :today "
        f"  AND NOT (hard = 1 AND due_date < :today) "
        f"  AND {NOT_A_BLOCKED_PARENT}) AS today, "
        f" (SELECT COUNT(*) FROM tasks WHERE status='open' AND due_date IS NULL "
        f"  AND {NOT_A_BLOCKED_PARENT}) AS undated, "
        " (SELECT COUNT(*) FROM suggestions WHERE status='pending') AS pending",
        {"today": today()},
    ).fetchone()
    return dict(row)


# ---------------------------------------------------------------- templates

def add_template(conn, title, rule_kind, notes=None, area=None, rule_n=None,
                 rule_dow=None, rule_day=None, rule_month=None, lead_days=0,
                 anchor_date=None, agent=False, run_time=None, approved=True):
    cur = conn.execute(
        "INSERT INTO templates (title, notes, area, rule_kind, rule_n, rule_dow, "
        "rule_day, rule_month, lead_days, anchor_date, created_at, agent, run_time, approved) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (title.strip(), notes, area, rule_kind, rule_n, rule_dow, rule_day,
         rule_month, lead_days, anchor_date or today(), now(), 1 if agent else 0, run_time,
         1 if approved else 0),
    )
    conn.commit()
    return cur.lastrowid


def list_templates(conn, active_only=False):
    sql = "SELECT * FROM templates"
    if active_only:
        sql += " WHERE active = 1"
    sql += " ORDER BY active DESC, title"
    return conn.execute(sql).fetchall()


def get_template(conn, template_id):
    return conn.execute("SELECT * FROM templates WHERE id = ?", (template_id,)).fetchone()


def set_template_active(conn, template_id, active):
    conn.execute("UPDATE templates SET active = ? WHERE id = ?", (1 if active else 0, template_id))
    conn.commit()


def delete_template(conn, template_id):
    """Delete the rule; leave any tasks it already spawned alone.

    Those are real commitments now — dropping them because you cancelled the
    recurrence would silently erase work you may still owe."""
    conn.execute("UPDATE tasks SET template_id = NULL WHERE template_id = ?", (template_id,))
    conn.execute("DELETE FROM templates WHERE id = ?", (template_id,))
    conn.commit()


def mark_job_run(conn, template_id, due_date, result):
    """A bot job fired (or was skipped): remember which occurrence and how it went."""
    conn.execute("UPDATE templates SET last_due = ?, last_run_at = ?, last_result = ? WHERE id = ?",
                 (due_date, now(), result, template_id))
    conn.commit()


def set_job_result(conn, template_id, result):
    """Record a failed attempt without consuming the occurrence (retried next minute)."""
    conn.execute("UPDATE templates SET last_run_at = ?, last_result = ? WHERE id = ?",
                 (now(), result, template_id))
    conn.commit()


def set_template_last_due(conn, template_id, due_date):
    conn.execute("UPDATE templates SET last_due = ? WHERE id = ?", (due_date, template_id))
    conn.commit()


def template_has_task_for(conn, template_id, due_date):
    row = conn.execute(
        "SELECT id FROM tasks WHERE template_id = ? AND due_date = ?",
        (template_id, due_date),
    ).fetchone()
    return row is not None


# ------------------------------------------------------------------- events

def replace_events(conn, events):
    """Wholesale swap of the calendar mirror.

    The calendar is owned by iCloud, not by this app — merging would mean
    inventing a conflict-resolution policy for data we never edit. Deleting and
    re-inserting is honest and cheap at this size."""
    conn.execute("DELETE FROM cal_events")
    stamp = now()
    conn.executemany(
        "INSERT OR REPLACE INTO cal_events "
        "(uid, calendar, title, starts_at, ends_at, all_day, location, synced_at) "
        "VALUES (?,?,?,?,?,?,?,?)",
        [(e["uid"], e.get("calendar"), e.get("title"), e["starts_at"], e.get("ends_at"),
          1 if e.get("all_day") else 0, e.get("location"), stamp) for e in events],
    )
    conn.commit()
    set_kv(conn, "calendar_synced_at", stamp)


def events_between(conn, start_date, end_date):
    """starts_at is either 'YYYY-MM-DD' or a full ISO stamp, and both begin with
    the date — so a plain string range works on either form."""
    return conn.execute(
        "SELECT * FROM cal_events WHERE starts_at >= ? AND starts_at < ? "
        "ORDER BY starts_at",
        (start_date, end_date + "z"),
    ).fetchall()


# ------------------------------------------------------------ booking jobs
#
# The agent runs on the droplet; the browser that can actually book runs on his
# Mac, because from a datacenter IP SpotHero serves a CAPTCHA. This table is the
# seam between them. The Mac PULLS work from here rather than being pushed to,
# so his laptop needs no open port and no fixed address.

def add_booking_job(conn, book_date, start_time, end_time, kind="spothero"):
    cur = conn.execute(
        "INSERT INTO booking_jobs (kind, book_date, start_time, end_time, created_at) "
        "VALUES (?,?,?,?,?)", (kind, book_date, start_time, end_time, now()))
    conn.commit()
    return cur.lastrowid


def claim_booking_job(conn):
    """Hand the oldest pending job to the worker, exactly once.

    Claimed in a single UPDATE so two workers -- or one restarted mid-poll --
    cannot both take the same job and book the same day twice.
    """
    row = conn.execute(
        "SELECT * FROM booking_jobs WHERE status='pending' ORDER BY id LIMIT 1").fetchone()
    if not row:
        return None
    changed = conn.execute(
        "UPDATE booking_jobs SET status='claimed', claimed_at=? "
        "WHERE id=? AND status='pending'", (now(), row["id"])).rowcount
    conn.commit()
    return get_booking_job(conn, row["id"]) if changed else None


def finish_booking_job(conn, job_id, ok, paid_with=None, charged=None, note=None):
    conn.execute(
        "UPDATE booking_jobs SET status=?, paid_with=?, charged=?, note=?, finished_at=? "
        "WHERE id=?",
        ("done" if ok else "failed", paid_with, charged, note, now(), job_id))
    conn.commit()


def get_booking_job(conn, job_id):
    return conn.execute("SELECT * FROM booking_jobs WHERE id=?", (job_id,)).fetchone()


def unreported_booking_jobs(conn):
    """Finished jobs he has not been told about yet."""
    return conn.execute(
        "SELECT * FROM booking_jobs WHERE status IN ('done','failed') "
        "AND notified_at IS NULL ORDER BY id").fetchall()


def mark_booking_reported(conn, job_id):
    conn.execute("UPDATE booking_jobs SET notified_at=? WHERE id=?", (now(), job_id))
    conn.commit()


def recent_booking_jobs(conn, limit=10):
    return conn.execute(
        "SELECT * FROM booking_jobs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()


# --------------------------------------------------------------- reminders

def add_reminder(conn, text, remind_at, task_id=None):
    """remind_at is 'YYYY-MM-DD HH:MM' in LOCAL time, matching how a person says
    it. Storing UTC here would mean converting at both ends for no benefit — the
    only consumer is a process running on this box comparing against local now().
    """
    cur = conn.execute(
        "INSERT INTO reminders (text, remind_at, task_id, created_at) VALUES (?,?,?,?)",
        (text, remind_at, task_id, now()),
    )
    conn.commit()
    return cur.lastrowid


def due_reminders(conn, as_of):
    """Everything unsent whose time has arrived. `as_of` is 'YYYY-MM-DD HH:MM'.

    A string compare is correct for this format and sorts chronologically, which
    is the whole reason for storing it zero-padded.
    """
    return conn.execute(
        "SELECT * FROM reminders WHERE sent_at IS NULL AND remind_at <= ? "
        "ORDER BY remind_at",
        (as_of,),
    ).fetchall()


def due_timed_tasks(conn, as_of):
    """Open to-dos with a day and a time that has arrived, not yet pinged.
    `as_of` is 'YYYY-MM-DD HH:MM', compared as a string like due_reminders."""
    return conn.execute(
        "SELECT * FROM tasks WHERE status = 'open' AND pinged_at IS NULL "
        "AND due_date IS NOT NULL AND due_time IS NOT NULL "
        "AND due_date || ' ' || due_time <= ? ORDER BY due_date, due_time",
        (as_of,),
    ).fetchall()


def mark_task_pinged(conn, task_id):
    conn.execute("UPDATE tasks SET pinged_at = ? WHERE id = ?", (now(), task_id))
    conn.commit()


def mark_reminder_sent(conn, reminder_id):
    conn.execute("UPDATE reminders SET sent_at = ? WHERE id = ?", (now(), reminder_id))
    conn.commit()


def pending_reminders(conn, limit=20):
    return conn.execute(
        "SELECT * FROM reminders WHERE sent_at IS NULL ORDER BY remind_at LIMIT ?",
        (limit,),
    ).fetchall()


# -------------------------------------------------------------- suggestions

def add_suggestion(conn, title, source, source_ref=None, notes=None, area=None,
                   due_date=None, source_desc=None, rationale=None,
                   kind="task", completes_task_id=None):
    """Returns None if this source_ref was already suggested once.

    Idempotent on purpose: the email scan re-reads overlapping windows, and
    seeing the same 'pay your bill' suggestion five mornings running is exactly
    the noise that makes people ignore an inbox."""
    if source_ref:
        # Scoped to the kind: one email can both prove a task is finished and
        # imply a new one ("paid — your next statement is due the 4th"), and
        # those are two different questions to be asked once each.
        seen = conn.execute(
            "SELECT id FROM suggestions WHERE source_ref = ? AND kind = ?",
            (source_ref, kind),
        ).fetchone()
        if seen:
            return None
    if kind == "done" and completes_task_id:
        # Never ask twice about the same task, however many emails mention it.
        open_ask = conn.execute(
            "SELECT id FROM suggestions WHERE kind='done' AND status='pending' "
            "AND completes_task_id = ?", (completes_task_id,)
        ).fetchone()
        if open_ask:
            return None
    cur = conn.execute(
        "INSERT INTO suggestions (kind, title, notes, area, due_date, source, source_ref, "
        "source_desc, rationale, completes_task_id, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (kind, title.strip(), notes, area, due_date or None, source, source_ref,
         source_desc, rationale, completes_task_id, now()),
    )
    conn.commit()
    return cur.lastrowid


def list_suggestions(conn, status="pending", kind=None):
    sql = "SELECT * FROM suggestions WHERE status = ?"
    params = [status]
    if kind:
        sql += " AND kind = ?"
        params.append(kind)
    return conn.execute(
        sql + " ORDER BY due_date IS NULL, due_date, id DESC", params
    ).fetchall()


def get_suggestion(conn, sugg_id):
    return conn.execute("SELECT * FROM suggestions WHERE id = ?", (sugg_id,)).fetchone()


def accept_suggestion(conn, sugg_id, **overrides):
    """Act on a suggestion. Your edits win over what was parsed.

    kind='task' creates the task. kind='done' ticks the named one off, and
    re-checks that it is still open first: the scan runs hourly and he may well
    have ticked it himself in between, in which case this is a no-op rather
    than an error, and certainly not a reason to reopen anything.

    A date that came from an email is a hard deadline unless the Inbox form
    says otherwise: an email tells you when the world needs something (a bill,
    an appointment), not a day you picked.
    """
    sugg = get_suggestion(conn, sugg_id)
    if not sugg or sugg["status"] != "pending":
        return None

    if sugg["kind"] == "done":
        target = get_task(conn, sugg["completes_task_id"])
        if target and target["status"] == "open":
            complete_task(conn, sugg["completes_task_id"])
            write_log(conn, "done-from-email", target["title"])
        conn.execute(
            "UPDATE suggestions SET status='accepted', decided_at=? WHERE id=?",
            (now(), sugg_id),
        )
        conn.commit()
        return sugg["completes_task_id"]

    task_id = add_task(
        conn,
        title=overrides.get("title") or sugg["title"],
        notes=overrides.get("notes", sugg["notes"]),
        area=overrides.get("area") or sugg["area"],
        due_date=overrides.get("due_date", sugg["due_date"]),
        hard=overrides.get("hard", True),
        source="email",
        source_ref=sugg["source_ref"],
    )
    conn.execute(
        "UPDATE suggestions SET status='accepted', task_id=?, decided_at=? WHERE id=?",
        (task_id, now(), sugg_id),
    )
    conn.commit()
    return task_id


def unnotified_suggestions(conn):
    """Pending suggestions he has not been asked about yet.

    The `notified_at` stamp is what keeps an hourly scan from re-asking about
    the same commitment every hour until he answers."""
    return conn.execute(
        "SELECT * FROM suggestions WHERE status='pending' AND notified_at IS NULL "
        "ORDER BY id"
    ).fetchall()


def mark_suggestion_notified(conn, sugg_id):
    conn.execute("UPDATE suggestions SET notified_at = ? WHERE id = ?", (now(), sugg_id))
    conn.commit()


def dismiss_suggestion(conn, sugg_id):
    conn.execute(
        "UPDATE suggestions SET status='dismissed', decided_at=? WHERE id=?",
        (now(), sugg_id),
    )
    conn.commit()


def dismissed_examples(conn, limit=40, kind="task"):
    """What he has said no to, for ONE kind of suggestion.

    Filtered by kind so the two classifiers never learn from each other's
    rejections: "no, that email is not a new task" teaches nothing whatsoever
    about whether an email proves a task is finished, and mixing them would
    make each one worse.

    Fed back into the scan as negative examples.

    Without this the classifier is told what a commitment is in the abstract and
    never told what THIS person actually wants on his list -- so it keeps
    offering the same kind of thing and he keeps declining it. Six of the first
    six were dismissed."""
    return conn.execute(
        "SELECT title, source_desc FROM suggestions WHERE status='dismissed' "
        "AND kind = ? ORDER BY id DESC LIMIT ?",
        (kind, limit),
    ).fetchall()


def accepted_examples(conn, limit=20, kind="task"):
    """And what he said yes to, so the lesson is not purely negative."""
    return conn.execute(
        "SELECT title, source_desc FROM suggestions WHERE status='accepted' "
        "AND kind = ? ORDER BY id DESC LIMIT ?",
        (kind, limit),
    ).fetchall()


def open_titles(conn):
    """Titles already on the list or awaiting his answer, so the same
    commitment arriving in a second email is not offered twice -- which happened
    with one booking form on day one."""
    rows = conn.execute(
        "SELECT title FROM tasks WHERE status='open' "
        "UNION SELECT title FROM suggestions WHERE status IN ('pending','accepted')"
    ).fetchall()
    return [r["title"] for r in rows]


def seen_refs(conn):
    """Every message id already judged, whether or not it made a suggestion.

    The suggestions half keeps pre-email_reviews data idempotent. The reviews
    half is the important one: a non-commitment must not be sent to a paid model
    again on a later scan merely because there was nothing to save.
    """
    rows = conn.execute(
        "SELECT source_ref FROM email_reviews "
        "UNION SELECT source_ref FROM suggestions WHERE source_ref IS NOT NULL"
    ).fetchall()
    return {r["source_ref"] for r in rows}


def mark_email_reviews(conn, outcomes):
    """Persist {Message-ID: outcome} after a whole scan succeeds.

    Callers deliberately do this only after both triage and extraction finish.
    A provider/network failure therefore leaves the messages eligible for a
    later retry, while a legitimate empty result is remembered permanently.
    """
    if not outcomes:
        return
    stamp = now()
    conn.executemany(
        "INSERT INTO email_reviews (source_ref, reviewed_at, outcome) VALUES (?,?,?) "
        "ON CONFLICT(source_ref) DO UPDATE SET "
        "reviewed_at=excluded.reviewed_at, outcome=excluded.outcome",
        [(ref, stamp, outcome) for ref, outcome in outcomes.items()],
    )
    conn.commit()


# ---------------------------------------------------------------- projects

PROJECT_FIELDS = ("name", "folder", "status", "about", "next_step", "waiting_on")
# "idea" is something Alex wants built but nothing exists yet: no folder, no
# code. It sits in its own list under Active, and pressing Work on this on it
# turns it into an active project (see work.build_prompt for what the session
# is told to do with one).
PROJECT_STATUSES = ("idea", "active", "paused", "done")


def list_projects(conn):
    return conn.execute(
        "SELECT * FROM projects ORDER BY "
        "CASE status WHEN 'active' THEN 0 WHEN 'idea' THEN 1 WHEN 'paused' THEN 2 "
        "ELSE 3 END, "
        "updated_at DESC").fetchall()


def get_project(conn, project_id):
    return conn.execute("SELECT * FROM projects WHERE id = ?", (project_id,)).fetchone()


def find_project(conn, words):
    """By id, exact name, or a unique piece of the name. None if no match or
    if the words fit more than one project -- guessing would edit the wrong one."""
    words = str(words).strip()
    if words.lstrip("p").isdigit():
        return get_project(conn, int(words.lstrip("p")))
    exact = conn.execute("SELECT * FROM projects WHERE lower(name) = lower(?)",
                         (words,)).fetchone()
    if exact:
        return exact
    rows = conn.execute("SELECT * FROM projects WHERE lower(name) LIKE ? "
                        "OR lower(folder) LIKE ?",
                        (f"%{words.lower()}%", f"%{words.lower()}%")).fetchall()
    return rows[0] if len(rows) == 1 else None


def add_project(conn, name, **fields):
    stamp = now()
    cur = conn.execute(
        "INSERT INTO projects (name, folder, status, about, next_step, waiting_on, "
        "created_at, updated_at) VALUES (?,?,?,?,?,?,?,?)",
        (name.strip(), fields.get("folder"), fields.get("status") or "active",
         fields.get("about"), fields.get("next_step"), fields.get("waiting_on"),
         stamp, stamp))
    conn.commit()
    return cur.lastrowid


def update_project(conn, project_id, **fields):
    fields = {k: v for k, v in fields.items() if k in PROJECT_FIELDS}
    if not fields:
        return
    fields["updated_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE projects SET {sets} WHERE id = ?",
                 (*fields.values(), project_id))
    conn.commit()


# ------------------------------------------------------------------- travel

TRIP_FIELDS = ("name", "start_date", "end_date", "no_flight", "no_stay", "notes")
ITEM_FIELDS = ("trip_id", "kind", "direction", "status", "title", "provider",
               "confirmation", "start_date", "start_time", "end_date", "end_time",
               "place", "city", "details", "source_ref", "source_desc", "change_note")
ITEM_KINDS = ("flight", "stay", "car", "train", "other")


def list_trips(conn):
    return conn.execute(
        "SELECT * FROM trips ORDER BY COALESCE(start_date, '9999'), id").fetchall()


def get_trip(conn, trip_id):
    return conn.execute("SELECT * FROM trips WHERE id = ?", (trip_id,)).fetchone()


def add_trip(conn, name, **fields):
    fields = {k: v for k, v in fields.items() if k in TRIP_FIELDS and k != "name"}
    stamp = now()
    cols = ["name", *fields, "created_at", "updated_at"]
    cur = conn.execute(
        f"INSERT INTO trips ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        (name.strip(), *fields.values(), stamp, stamp))
    conn.commit()
    return cur.lastrowid


def update_trip(conn, trip_id, **fields):
    fields = {k: v for k, v in fields.items() if k in TRIP_FIELDS}
    if not fields:
        return
    fields["updated_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE trips SET {sets} WHERE id = ?", (*fields.values(), trip_id))
    conn.commit()


def delete_trip(conn, trip_id):
    """Its bookings go with it: trip_id is a plain column, not a foreign key."""
    conn.execute("DELETE FROM trip_items WHERE trip_id = ?", (trip_id,))
    conn.execute("DELETE FROM trips WHERE id = ?", (trip_id,))
    conn.commit()


def trip_items(conn, trip_id):
    return conn.execute(
        "SELECT * FROM trip_items WHERE trip_id = ? "
        "ORDER BY COALESCE(start_date, '9999'), COALESCE(start_time, ''), id",
        (trip_id,)).fetchall()


def get_trip_item(conn, item_id):
    return conn.execute("SELECT * FROM trip_items WHERE id = ?", (item_id,)).fetchone()


def find_trip_items(conn, confirmation):
    """Every item with this confirmation number, any trip, cancelled or not.
    Case and spaces ignored: "ewk nyj" in one email is QXT4LM in another."""
    if not confirmation:
        return []
    key = confirmation.replace(" ", "").upper()
    return conn.execute(
        "SELECT * FROM trip_items WHERE UPPER(REPLACE(confirmation, ' ', '')) = ?",
        (key,)).fetchall()


def add_trip_item(conn, **fields):
    fields = {k: v for k, v in fields.items() if k in ITEM_FIELDS}
    stamp = now()
    cols = [*fields, "created_at", "updated_at"]
    cur = conn.execute(
        f"INSERT INTO trip_items ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        (*fields.values(), stamp, stamp))
    conn.commit()
    return cur.lastrowid


def update_trip_item(conn, item_id, **fields):
    fields = {k: v for k, v in fields.items() if k in ITEM_FIELDS}
    if not fields:
        return
    fields["updated_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE trip_items SET {sets} WHERE id = ?", (*fields.values(), item_id))
    conn.commit()


def delete_trip_item(conn, item_id):
    conn.execute("DELETE FROM trip_items WHERE id = ?", (item_id,))
    conn.commit()


def travel_reviewed(conn):
    return {r["message_id"] for r in conn.execute("SELECT message_id FROM travel_reviews")}


def mark_travel_reviewed(conn, message_id, outcome):
    conn.execute(
        "INSERT INTO travel_reviews (message_id, reviewed_at, outcome) VALUES (?,?,?) "
        "ON CONFLICT(message_id) DO UPDATE SET reviewed_at = excluded.reviewed_at, "
        "outcome = excluded.outcome", (message_id, now(), outcome))
    conn.commit()


# ------------------------------------------------------------------- social

SOCIAL_FIELDS = ("cal_key", "source", "title", "start_date", "start_time", "end_date",
                 "end_time", "place", "who", "who_by_hand", "social", "social_by_hand",
                 "status", "confirmation", "details", "source_ref", "source_desc",
                 "change_note", "cal_href", "cal_etag", "all_day", "repeats")
WHO = ("both", "sam", "alex")


def list_social(conn, since=None):
    """Every event (or those ending on/after `since`), soonest first."""
    sql, args = "SELECT * FROM social_events", ()
    if since:
        sql += " WHERE COALESCE(end_date, start_date, '9999') >= ?"
        args = (since,)
    return conn.execute(
        sql + " ORDER BY COALESCE(start_date, '9999'), COALESCE(start_time, ''), id",
        args).fetchall()


def get_social(conn, event_id):
    return conn.execute("SELECT * FROM social_events WHERE id = ?", (event_id,)).fetchone()


def social_by_key(conn, cal_key):
    return conn.execute("SELECT * FROM social_events WHERE cal_key = ?", (cal_key,)).fetchone()


def find_social(conn, confirmation):
    """Case and spaces ignored, as for trips."""
    if not confirmation:
        return []
    key = confirmation.replace(" ", "").upper()
    return conn.execute(
        "SELECT * FROM social_events WHERE UPPER(REPLACE(confirmation, ' ', '')) = ?",
        (key,)).fetchall()


def add_social(conn, **fields):
    fields = {k: v for k, v in fields.items() if k in SOCIAL_FIELDS}
    stamp = now()
    cols = [*fields, "created_at", "updated_at"]
    cur = conn.execute(
        f"INSERT INTO social_events ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
        (*fields.values(), stamp, stamp))
    conn.commit()
    return cur.lastrowid


def update_social(conn, event_id, **fields):
    fields = {k: v for k, v in fields.items() if k in SOCIAL_FIELDS}
    if not fields:
        return
    fields["updated_at"] = now()
    sets = ", ".join(f"{k} = ?" for k in fields)
    conn.execute(f"UPDATE social_events SET {sets} WHERE id = ?", (*fields.values(), event_id))
    conn.commit()


def delete_social(conn, event_id):
    conn.execute("DELETE FROM social_events WHERE id = ?", (event_id,))
    conn.commit()


def social_reviewed(conn):
    return {r["message_id"] for r in conn.execute("SELECT message_id FROM social_reviews")}


def mark_social_reviewed(conn, message_id, outcome):
    conn.execute(
        "INSERT INTO social_reviews (message_id, reviewed_at, outcome) VALUES (?,?,?) "
        "ON CONFLICT(message_id) DO UPDATE SET reviewed_at = excluded.reviewed_at, "
        "outcome = excluded.outcome", (message_id, now(), outcome))
    conn.commit()


# ---------------------------------------------------------------- assistant

def get_chat(conn, chat_id, user):
    return conn.execute("SELECT * FROM assistant_chats WHERE id = ? AND user = ?",
                        (chat_id, user)).fetchone()


def save_chat(conn, user, messages, chat_id=None):
    stamp = now()
    if chat_id:
        conn.execute("UPDATE assistant_chats SET messages = ?, updated_at = ? WHERE id = ?",
                     (messages, stamp, chat_id))
        conn.commit()
        return chat_id
    cur = conn.execute("INSERT INTO assistant_chats (user, messages, created_at, updated_at) "
                       "VALUES (?,?,?,?)", (user, messages, stamp, stamp))
    conn.commit()
    return cur.lastrowid


def log_of(conn, kind, limit=5):
    return conn.execute("SELECT * FROM log WHERE kind = ? ORDER BY id DESC LIMIT ?",
                        (kind, limit)).fetchall()


# ------------------------------------------------------------- packing list

# A starter packing list.
# Seeded once; after that the app's own list is the copy that counts, so a
# kv flag (not "is the table empty") stops removed items coming back.
PACKING_SEED = [
    ("Toiletries", ["Toothbrush", "Toothpaste", "Floss", "Deodorant", "Sunscreen"]),
    ("Electronics", ["Laptop", "Laptop charger", "Kindle", "Headphones",
                     "iPhone charger", "Kindle charger"]),
    ("Essentials", ["Wallet", "Keys", "Passport (if needed)", "Medications", "Sunglasses"]),
    ("Clothing", ["Underwear", "Socks"]),
    ("Travel comfort", ["Neck pillow", "Eye mask"]),
]


def _seed_packing(conn):
    if get_kv(conn, "packing_seeded"):
        return
    pos = 0
    for section, labels in PACKING_SEED:
        for label in labels:
            pos += 1
            conn.execute("INSERT INTO packing_items (section, label, position) VALUES (?, ?, ?)",
                         (section, label, pos))
    set_kv(conn, "packing_seeded", now())


def packing_items(conn):
    return conn.execute("SELECT * FROM packing_items ORDER BY position, id").fetchall()


def packing_sections(conn):
    """[(section, [rows])] in list order, sections in order of first item."""
    out = {}
    for row in packing_items(conn):
        out.setdefault(row["section"], []).append(row)
    return list(out.items())


def set_packed(conn, item_id, packed):
    conn.execute("UPDATE packing_items SET packed = ? WHERE id = ?", (1 if packed else 0, item_id))
    conn.commit()


def clear_packing(conn):
    n = conn.execute("UPDATE packing_items SET packed = 0 WHERE packed = 1").rowcount
    conn.commit()
    return n


def add_packing_item(conn, section, label):
    section = (section or "").strip() or "Other"
    pos = conn.execute("SELECT MAX(position) FROM packing_items WHERE section = ?",
                       (section,)).fetchone()[0]
    if pos is None:
        pos = conn.execute("SELECT COALESCE(MAX(position), 0) FROM packing_items").fetchone()[0]
    # Slot in after the section's last item; shift everything below down one.
    conn.execute("UPDATE packing_items SET position = position + 1 WHERE position > ?", (pos,))
    cur = conn.execute("INSERT INTO packing_items (section, label, position) VALUES (?, ?, ?)",
                       (section, label.strip(), pos + 1))
    conn.commit()
    return cur.lastrowid


def delete_packing_item(conn, item_id):
    row = conn.execute("SELECT * FROM packing_items WHERE id = ?", (item_id,)).fetchone()
    conn.execute("DELETE FROM packing_items WHERE id = ?", (item_id,))
    conn.commit()
    return row
