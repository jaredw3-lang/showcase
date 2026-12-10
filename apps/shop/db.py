"""SQLite storage for Shop.

A *hunt* is one shopping trip ("Golf rain gear, Nov 28"). It has *slots*, one
per thing to buy ("Rain jacket"), and each slot has *items*: the bot's pick
plus alternatives. An item has *colors* and *photos*; a photo may belong to a
color, so tapping a color dot swaps the pictures.

What you do in the app (keep, skip, pick a color, ask to buy) is written
to *events*. The "Tell the bot" button sends the unsent ones to the Telegram
bot in one message.
"""
import datetime
import os
import sqlite3

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("SHOP_DATA") or os.path.join(ROOT, "data")
DB_PATH = os.path.join(DATA, "shop.db")
PHOTOS = os.path.join(DATA, "photos")

# The lists a hunt is sorted into (state -> what the app calls it):
#   suggested  "For review": the bot found it, you haven't decided
#   kept       "To buy": he decided to buy it; not ordered yet
#   bought     "Bought": ordered (the bot sets this after checkout)
#   skipped    "Skipped": he said no
STATES = ("suggested", "kept", "bought", "skipped")
TABS = [("review", "suggested", "For review"), ("tobuy", "kept", "To buy"),
        ("bought", "bought", "Bought"), ("skipped", "skipped", "Skipped")]

# Photos of skipped items, and of colors not picked, are deleted this long
# after the hunt was made. Kept and bought items keep the photos of the color
# you picked forever.
CLEANUP_DAYS = 30

SCHEMA = """
CREATE TABLE IF NOT EXISTS hunts (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS slots (
  id INTEGER PRIMARY KEY,
  hunt_id INTEGER NOT NULL REFERENCES hunts(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  outfit INTEGER NOT NULL DEFAULT 0,    -- 1: worn together, shown in the outfit strip
  position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY,
  slot_id INTEGER NOT NULL REFERENCES slots(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  brand TEXT NOT NULL DEFAULT '',
  store TEXT NOT NULL DEFAULT '',
  url TEXT NOT NULL DEFAULT '',
  price REAL,
  was_price REAL,
  size TEXT NOT NULL DEFAULT '',
  why TEXT NOT NULL DEFAULT '',         -- one line: why the bot picked it
  color_note TEXT NOT NULL DEFAULT '',  -- why the suggested color
  deadline TEXT NOT NULL DEFAULT '',    -- YYYY-MM-DD the price ends, if any
  cart TEXT NOT NULL DEFAULT '',        -- where it sits in a cart, e.g. "Bot Chrome"
  pick INTEGER NOT NULL DEFAULT 0,      -- 1: the bot's recommendation for the slot
  state TEXT NOT NULL DEFAULT 'suggested',
  sold_out_colors INTEGER NOT NULL DEFAULT 0,  -- colors hidden: none left in his size
  position INTEGER NOT NULL DEFAULT 0,
  created TEXT NOT NULL,
  updated TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS colors (
  id INTEGER PRIMARY KEY,
  item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  name TEXT NOT NULL,
  suggested INTEGER NOT NULL DEFAULT 0,
  chosen INTEGER NOT NULL DEFAULT 0,
  position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS photos (
  id INTEGER PRIMARY KEY,
  item_id INTEGER NOT NULL REFERENCES items(id) ON DELETE CASCADE,
  color_id INTEGER REFERENCES colors(id) ON DELETE CASCADE,  -- NULL: any color
  file TEXT NOT NULL,                   -- relative to data/photos
  source TEXT NOT NULL DEFAULT '',
  bytes INTEGER NOT NULL DEFAULT 0,
  position INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS events (
  id INTEGER PRIMARY KEY,
  item_id INTEGER REFERENCES items(id) ON DELETE CASCADE,
  hunt_id INTEGER REFERENCES hunts(id) ON DELETE CASCADE,
  kind TEXT NOT NULL,                   -- keep | skip | undo | color | more | buy
  detail TEXT NOT NULL DEFAULT '',
  created TEXT NOT NULL,
  sent TEXT                             -- when it went to the bot
);
CREATE TABLE IF NOT EXISTS messages (   -- questions and answers, in the app
  id INTEGER PRIMARY KEY,
  hunt_id INTEGER NOT NULL REFERENCES hunts(id) ON DELETE CASCADE,
  item_id INTEGER REFERENCES items(id) ON DELETE SET NULL,  -- NULL: about the whole hunt
  author TEXT NOT NULL,                 -- me | bot
  text TEXT NOT NULL,
  reply_to INTEGER REFERENCES messages(id) ON DELETE SET NULL,
  created TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS changes (    -- last time the bot changed a hunt
  hunt_id INTEGER PRIMARY KEY REFERENCES hunts(id) ON DELETE CASCADE,
  at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS profile (
  key TEXT PRIMARY KEY,                 -- e.g. "Jacket size", "Owns"
  value TEXT NOT NULL
);
"""


def now():
    return datetime.datetime.now().isoformat(timespec="seconds")


def connect():
    os.makedirs(DATA, exist_ok=True)
    os.makedirs(PHOTOS, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    con.executescript(SCHEMA)
    cols = {r[1] for r in con.execute("PRAGMA table_info(hunts)")}
    if "done" not in cols:  # added 2026-11-29: a finished search moves to Done
        con.execute("ALTER TABLE hunts ADD COLUMN done TEXT NOT NULL DEFAULT ''")  # date, '' = active
        con.commit()
    return con


def set_done(con, hunt_id, done=True):
    con.execute("UPDATE hunts SET done = ? WHERE id = ?",
                (datetime.date.today().isoformat() if done else "", hunt_id))
    con.commit()


# ---- hunts and slots -------------------------------------------------------

def add_hunt(con, title, note=""):
    cur = con.execute("INSERT INTO hunts (title, note, created) VALUES (?, ?, ?)",
                      (title, note, now()))
    con.commit()
    return cur.lastrowid


def find_hunt(con, ref):
    """A hunt by id, or the newest whose title contains `ref`."""
    if str(ref).isdigit():
        return con.execute("SELECT * FROM hunts WHERE id = ?", (int(ref),)).fetchone()
    return con.execute("SELECT * FROM hunts WHERE title LIKE ? ORDER BY id DESC",
                       (f"%{ref}%",)).fetchone()


def slot_for(con, hunt_id, name, outfit=None):
    row = con.execute("SELECT * FROM slots WHERE hunt_id = ? AND lower(name) = lower(?)",
                      (hunt_id, name)).fetchone()
    if row:
        if outfit is not None and bool(row["outfit"]) != bool(outfit):
            con.execute("UPDATE slots SET outfit = ? WHERE id = ?", (int(outfit), row["id"]))
            con.commit()
        return row["id"]
    pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM slots WHERE hunt_id = ?",
                      (hunt_id,)).fetchone()[0]
    cur = con.execute("INSERT INTO slots (hunt_id, name, outfit, position) VALUES (?, ?, ?, ?)",
                      (hunt_id, name, int(bool(outfit)), pos))
    con.commit()
    return cur.lastrowid


# ---- items -----------------------------------------------------------------

ITEM_FIELDS = ("title", "brand", "store", "url", "price", "was_price", "size", "why",
               "color_note", "deadline", "cart", "pick", "state", "sold_out_colors")


def add_item(con, slot_id, **fields):
    fields = {k: v for k, v in fields.items() if k in ITEM_FIELDS and v is not None}
    pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM items WHERE slot_id = ?",
                      (slot_id,)).fetchone()[0]
    if fields.get("pick"):
        pos = -1 - pos  # the pick shows first
    t = now()
    cols = ["slot_id", "position", "created", "updated", *fields]
    vals = [slot_id, pos, t, t, *fields.values()]
    cur = con.execute(f"INSERT INTO items ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                      vals)
    con.commit()
    return cur.lastrowid


def update_item(con, item_id, **fields):
    fields = {k: v for k, v in fields.items() if k in ITEM_FIELDS and v is not None}
    if not fields:
        return
    if "state" in fields and fields["state"] not in STATES:
        raise ValueError(f"state must be one of {', '.join(STATES)}")
    sets = ", ".join(f"{k} = ?" for k in fields)
    con.execute(f"UPDATE items SET {sets}, updated = ? WHERE id = ?",
                [*fields.values(), now(), item_id])
    con.commit()


def item(con, item_id):
    return con.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()


def add_color(con, item_id, name, suggested=False, chosen=False):
    row = con.execute("SELECT id FROM colors WHERE item_id = ? AND lower(name) = lower(?)",
                      (item_id, name)).fetchone()
    if row:
        return row["id"]
    pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM colors WHERE item_id = ?",
                      (item_id,)).fetchone()[0]
    cur = con.execute(
        "INSERT INTO colors (item_id, name, suggested, chosen, position) VALUES (?, ?, ?, ?, ?)",
        (item_id, name, int(suggested), int(chosen), pos))
    con.commit()
    return cur.lastrowid


def choose_color(con, item_id, color_id):
    con.execute("UPDATE colors SET chosen = (id = ?) WHERE item_id = ?", (color_id, item_id))
    con.execute("UPDATE items SET updated = ? WHERE id = ?", (now(), item_id))
    con.commit()


def add_photo(con, item_id, file, color_id=None, source="", nbytes=0):
    pos = con.execute("SELECT COALESCE(MAX(position), -1) + 1 FROM photos WHERE item_id = ?",
                      (item_id,)).fetchone()[0]
    cur = con.execute(
        "INSERT INTO photos (item_id, color_id, file, source, bytes, position) VALUES (?, ?, ?, ?, ?, ?)",
        (item_id, color_id, file, source, nbytes, pos))
    con.commit()
    return cur.lastrowid


# ---- reading a hunt for the page -------------------------------------------

def hunt_view(con, hunt_id):
    """The whole hunt as plain dicts: slots -> items -> colors/photos."""
    hunt = dict(con.execute("SELECT * FROM hunts WHERE id = ?", (hunt_id,)).fetchone())
    slots = [dict(s) for s in con.execute(
        "SELECT * FROM slots WHERE hunt_id = ? ORDER BY position, id", (hunt_id,))]
    for s in slots:
        s["items"] = []
        for it in con.execute("SELECT * FROM items WHERE slot_id = ? ORDER BY position, id",
                              (s["id"],)):
            it = dict(it)
            it["colors"] = [dict(c) for c in con.execute(
                "SELECT * FROM colors WHERE item_id = ? ORDER BY position, id", (it["id"],))]
            it["photos"] = [dict(p) for p in con.execute(
                "SELECT * FROM photos WHERE item_id = ? ORDER BY position, id", (it["id"],))]
            chosen = next((c for c in it["colors"] if c["chosen"]), None) or \
                next((c for c in it["colors"] if c["suggested"]), None) or \
                (it["colors"][0] if it["colors"] else None)
            it["current_color"] = chosen["id"] if chosen else None
            for c in it["colors"]:
                c["cover"] = next((p["file"] for p in it["photos"] if p["color_id"] == c["id"]), None)
            s["items"].append(it)
    hunt["slots"] = slots
    every = [it for s in slots for it in s["items"]]
    hunt["counts"] = {st: sum(1 for it in every if it["state"] == st) for st in STATES}
    # the bottom bar: what he has decided to buy and hasn't bought yet
    hunt["total"] = sum(it["price"] or 0 for it in every if it["state"] == "kept")
    hunt["was_total"] = sum((it["was_price"] or it["price"] or 0) for it in every
                            if it["state"] == "kept")
    hunt["count"] = hunt["counts"]["kept"]
    deadlines = {}
    for s in slots:
        for it in s["items"]:
            if it["deadline"] and it["state"] in ("kept", "suggested"):
                stores = deadlines.setdefault(it["deadline"], [])
                if it["store"] not in stores:
                    stores.append(it["store"])
    hunt["deadlines"] = sorted(deadlines.items())  # [(date, [stores])]
    return hunt


def hunts(con):
    rows = []
    for h in con.execute("SELECT * FROM hunts ORDER BY id DESC"):
        h = dict(h)
        h["cover"] = (con.execute(
            """SELECT p.file FROM photos p JOIN items i ON i.id = p.item_id
               JOIN slots s ON s.id = i.slot_id WHERE s.hunt_id = ?
               ORDER BY i.pick DESC, s.position, p.position LIMIT 1""", (h["id"],)).fetchone()
            or [None])[0]
        by = {st: (n, t) for st, n, t in con.execute(
            """SELECT i.state, COUNT(*), COALESCE(SUM(i.price), 0) FROM items i
               JOIN slots s ON s.id = i.slot_id WHERE s.hunt_id = ? GROUP BY i.state""", (h["id"],))}
        h["review"] = by.get("suggested", (0, 0))[0]
        h["count"], h["total"] = by.get("kept", (0, 0))          # to buy
        h["bought"], h["bought_total"] = by.get("bought", (0, 0))
        h["items"] = con.execute(
            "SELECT COUNT(*) FROM items i JOIN slots s ON s.id = i.slot_id WHERE s.hunt_id = ?",
            (h["id"],)).fetchone()[0]
        rows.append(h)
    return rows


# ---- events (taps waiting for the bot) -------------------------------------

def log_event(con, item_id, kind, detail=""):
    hunt_id = con.execute(
        "SELECT s.hunt_id FROM items i JOIN slots s ON s.id = i.slot_id WHERE i.id = ?",
        (item_id,)).fetchone()[0]
    con.execute("INSERT INTO events (item_id, hunt_id, kind, detail, created) VALUES (?, ?, ?, ?, ?)",
                (item_id, hunt_id, kind, detail, now()))
    con.commit()


def pending(con, hunt_id=None):
    q = """SELECT e.*, i.title, i.store, i.size, i.price, i.url, s.name AS slot FROM events e
           JOIN items i ON i.id = e.item_id JOIN slots s ON s.id = i.slot_id
           WHERE e.sent IS NULL"""
    args = []
    if hunt_id:
        q += " AND e.hunt_id = ?"
        args.append(hunt_id)
    return [dict(r) for r in con.execute(q + " ORDER BY e.id", args)]


def mark_sent(con, ids):
    con.executemany("UPDATE events SET sent = ? WHERE id = ?", [(now(), i) for i in ids])
    con.commit()


def summarize(events):
    """Collapse taps into one line per item: the last word on each wins
    (keep then skip = skip), color picks and requests are kept alongside."""
    by_item = {}
    for e in events:
        d = by_item.setdefault(e["item_id"], {"title": e["title"], "store": e["store"],
                                              "slot": e.get("slot", ""),
                                              "state": None, "color": None, "asks": []})
        if e["kind"] in ("keep", "skip", "undo"):
            d["state"] = e["kind"]
        elif e["kind"] == "color":
            d["color"] = e["detail"]
        elif e["kind"] in ("more", "buy"):
            if e["kind"] not in d["asks"]:
                d["asks"].append(e["kind"])
    words = {"keep": "decided: to buy", "skip": "skip it", "undo": "back to review (undecided)"}
    asks = {"more": "show me alternatives", "buy": "buy it now"}
    parts = []
    for item_id, d in by_item.items():
        bits = []
        if d["state"]:
            bits.append(words[d["state"]])
        if d["color"]:
            bits.append(f"color {d['color']}")
        bits += [asks[a] if a != "more" or not d["slot"] else
                 f'{asks[a]} (add them to the "{d["slot"]}" section)' for a in d["asks"]]
        if bits:
            parts.append(f"{d['title']} ({d['store']}, item {item_id}): {', '.join(bits)}")
    return parts


# ---- "the bot changed this hunt" (so an open page offers to refresh) --------

MESSAGE_MAX = 2000


def add_message(con, hunt_id, author, text, item_id=None, reply_to=None):
    text = (text or "").strip()[:MESSAGE_MAX]
    if not text:
        raise ValueError("empty message")
    cur = con.execute(
        "INSERT INTO messages (hunt_id, item_id, author, text, reply_to, created) VALUES (?, ?, ?, ?, ?, ?)",
        (hunt_id, item_id, author, text, reply_to, now()))
    con.commit()
    return cur.lastrowid


def message(con, msg_id):
    return con.execute("SELECT * FROM messages WHERE id = ?", (msg_id,)).fetchone()


def messages(con, hunt_id, after=0):
    """Oldest first, with the item's title for the general chat view."""
    return [dict(r) for r in con.execute(
        """SELECT m.*, i.title AS item_title, i.slot_id AS slot_id FROM messages m
           LEFT JOIN items i ON i.id = m.item_id
           WHERE m.hunt_id = ? AND m.id > ? ORDER BY m.id""", (hunt_id, after))]


def unanswered(con, hunt_id):
    """Your questions the bot hasn't replied to yet."""
    return [r[0] for r in con.execute(
        """SELECT q.id FROM messages q WHERE q.hunt_id = ? AND q.author = 'me'
           AND NOT EXISTS (SELECT 1 FROM messages a WHERE a.reply_to = q.id)""", (hunt_id,))]


def touch(con, hunt_id):
    import time
    con.execute("INSERT INTO changes (hunt_id, at) VALUES (?, ?) "
                "ON CONFLICT(hunt_id) DO UPDATE SET at = excluded.at", (hunt_id, f"{time.time():.3f}"))
    con.commit()


def changed_at(con, hunt_id):
    row = con.execute("SELECT at FROM changes WHERE hunt_id = ?", (hunt_id,)).fetchone()
    return row["at"] if row else ""


def hunt_of_item(con, item_id):
    row = con.execute("SELECT s.hunt_id FROM items i JOIN slots s ON s.id = i.slot_id "
                      "WHERE i.id = ?", (item_id,)).fetchone()
    return row[0] if row else None


# ---- profile ---------------------------------------------------------------

def profile(con):
    return [dict(r) for r in con.execute("SELECT * FROM profile ORDER BY key")]


def set_profile(con, key, value):
    if value:
        con.execute("INSERT INTO profile (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value", (key, value))
    else:
        con.execute("DELETE FROM profile WHERE key = ?", (key,))
    con.commit()


# ---- storage and cleanup ---------------------------------------------------

def storage(con):
    n, b = con.execute("SELECT COUNT(*), COALESCE(SUM(bytes), 0) FROM photos").fetchone()
    return {"photos": n, "bytes": b}


def cleanup(con, today=None, dry_run=False):
    """Delete photos nobody needs: everything of a skipped item, and the
    colors not picked on a kept/bought item, once the hunt is CLEANUP_DAYS
    old. Undecided items are left alone. Returns the photos removed."""
    today = today or datetime.date.today()
    cutoff = (today - datetime.timedelta(days=CLEANUP_DAYS)).isoformat()
    rows = con.execute(
        """SELECT p.id, p.file, p.bytes FROM photos p
           JOIN items i ON i.id = p.item_id JOIN slots s ON s.id = i.slot_id
           JOIN hunts h ON h.id = s.hunt_id
           WHERE h.created < ? AND (
             i.state = 'skipped'
             OR (i.state IN ('kept', 'bought') AND p.color_id IS NOT NULL
                 AND EXISTS (SELECT 1 FROM colors c WHERE c.item_id = i.id AND c.chosen = 1)
                 AND p.color_id NOT IN (SELECT c.id FROM colors c WHERE c.item_id = i.id AND c.chosen = 1)))""",
        (cutoff,)).fetchall()
    if dry_run:
        return [dict(r) for r in rows]
    for r in rows:
        try:
            os.remove(os.path.join(PHOTOS, r["file"]))
        except FileNotFoundError:
            pass
    con.executemany("DELETE FROM photos WHERE id = ?", [(r["id"],) for r in rows])
    con.commit()
    return [dict(r) for r in rows]
