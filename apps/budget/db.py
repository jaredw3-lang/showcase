"""SQLite storage and the spending sums.

Amounts keep Chase's sign: money out is negative. "Spent" is therefore the
negated sum of `spend` rows, so a refund (a positive spend) lowers it.
"""
import datetime
import os
import sqlite3

ROOT = os.path.dirname(os.path.abspath(__file__))
DB_PATH = os.environ.get("BUDGET_DB") or os.path.join(ROOT, "data", "budget.db")

KINDS = ("spend", "income", "transfer")

# Chase's own card categories, plus the few the checking account needs.
CATEGORIES = [
    "Groceries", "Food & Drink", "Shopping", "Bills & Utilities", "Rent",
    "Gas", "Automotive", "Travel", "Entertainment", "Health & Wellness",
    "Personal", "Home", "Gifts & Donations", "Education",
    "Professional Services", "Fees & Adjustments", "Zelle", "Cash", "Other",
    # big one-off home work, kept out of the "on pace" figure on Months
    "Home Projects",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  kind TEXT NOT NULL,                 -- card | checking | monarch
  last_four TEXT,                     -- for monarch: Monarch's account id
  UNIQUE (kind, last_four)
);
CREATE TABLE IF NOT EXISTS transactions (
  id INTEGER PRIMARY KEY,
  account_id INTEGER NOT NULL REFERENCES accounts(id),
  date TEXT NOT NULL,                 -- YYYY-MM-DD
  description TEXT NOT NULL,
  amount REAL NOT NULL,               -- negative = money out
  chase_category TEXT NOT NULL DEFAULT '',
  chase_type TEXT NOT NULL DEFAULT '',
  category TEXT,                      -- your override; NULL means use chase_category
  kind TEXT NOT NULL,                 -- spend | income | transfer
  fingerprint TEXT NOT NULL,          -- Chase CSV: hash of the row; Monarch: its transaction id
  imported_at TEXT NOT NULL,
  UNIQUE (account_id, fingerprint)
);
CREATE INDEX IF NOT EXISTS tx_date ON transactions(date);
CREATE TABLE IF NOT EXISTS rules (
  id INTEGER PRIMARY KEY,
  pattern TEXT NOT NULL UNIQUE,       -- case-insensitive "description contains"
  category TEXT,
  kind TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS flags (     -- "to check": odd charges and maybe-split bills (alerts.py)
  id INTEGER PRIMARY KEY,
  tx_id INTEGER NOT NULL REFERENCES transactions(id) ON DELETE CASCADE,
  type TEXT NOT NULL,                 -- odd | split
  reason TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', -- open | fine | requested | not_shared
  created_at TEXT NOT NULL,
  notified_at TEXT,                   -- sent on Telegram (or folded into the first summary)
  UNIQUE (tx_id, type)
);
CREATE TABLE IF NOT EXISTS messages (  -- the chat thread
  id INTEGER PRIMARY KEY,
  role TEXT NOT NULL,                 -- user | assistant
  content TEXT NOT NULL,
  created_at TEXT NOT NULL
);
"""

# CREATE TABLE IF NOT EXISTS never adds a column to an existing table, so every
# column added after the first version goes here as well.
MIGRATIONS = [
    ("transactions", "edited", "INTEGER NOT NULL DEFAULT 0"),  # you changed it here; sync leaves it alone
    ("transactions", "pending", "INTEGER NOT NULL DEFAULT 0"),
]

CATEGORY_SQL = "COALESCE(NULLIF(t.category, ''), NULLIF(t.chase_category, ''), 'Other')"


def connect(path=None):
    path = path or DB_PATH
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    for table, column, decl in MIGRATIONS:
        have = {r["name"] for r in conn.execute(f"PRAGMA table_info({table})")}
        if column not in have:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {decl}")
    return conn


def _now():
    return datetime.datetime.now().isoformat(timespec="seconds")


# ---------------------------------------------------------------- import

def account_for(conn, kind, last_four, name=None):
    row = conn.execute("SELECT * FROM accounts WHERE kind = ? AND last_four IS ?",
                       (kind, last_four)).fetchone()
    if row:
        if name and row["name"] != name:
            conn.execute("UPDATE accounts SET name = ? WHERE id = ?", (name, row["id"]))
        return row["id"]
    name = name or f"{'Card' if kind == 'card' else 'Checking'} {last_four or ''}".strip()
    return conn.execute("INSERT INTO accounts (name, kind, last_four) VALUES (?, ?, ?)",
                        (name, kind, last_four)).lastrowid


def _rule_for(rules, description):
    d = description.lower()
    # Longest pattern wins, so "zelle to mom" beats "zelle".
    for r in sorted(rules, key=lambda r: -len(r["pattern"])):
        if r["pattern"].lower() in d:
            return r
    return None


def add_transactions(conn, account_id, rows):
    """Insert rows, skipping ones already imported. Returns (added, skipped)."""
    rules = conn.execute("SELECT * FROM rules").fetchall()
    added = skipped = 0
    for r in rows:
        rule = _rule_for(rules, r["description"])
        category = rule["category"] if rule and rule["category"] else None
        kind = rule["kind"] if rule and rule["kind"] else r["kind"]
        cur = conn.execute(
            """INSERT OR IGNORE INTO transactions
               (account_id, date, description, amount, chase_category, chase_type,
                category, kind, fingerprint, imported_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (account_id, r["date"], r["description"], r["amount"], r["chase_category"],
             r["chase_type"], category, kind, r["fingerprint"], _now()))
        if cur.rowcount:
            added += 1
        else:
            skipped += 1
    return added, skipped


# ---------------------------------------------------------------- editing

def get_transaction(conn, tx_id):
    return conn.execute(f"""SELECT t.*, {CATEGORY_SQL} AS cat, a.name AS account
                            FROM transactions t JOIN accounts a ON a.id = t.account_id
                            WHERE t.id = ?""", (tx_id,)).fetchone()


def update_transaction(conn, tx_id, category, kind, pattern=None):
    """Change one transaction. With a pattern, also save a rule and apply it to
    every past transaction whose description contains it. Returns how many
    other transactions the rule changed."""
    conn.execute("UPDATE transactions SET category = ?, kind = ?, edited = 1 WHERE id = ?",
                 (category, kind, tx_id))
    if not pattern:
        return 0
    conn.execute("""INSERT INTO rules (pattern, category, kind, created_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(pattern) DO UPDATE SET category = excluded.category,
                                                       kind = excluded.kind""",
                 (pattern, category, kind, _now()))
    cur = conn.execute("""UPDATE transactions SET category = ?, kind = ?, edited = 1
                          WHERE id != ? AND instr(lower(description), lower(?)) > 0""",
                       (category, kind, tx_id, pattern))
    return cur.rowcount


def rules(conn):
    return conn.execute("SELECT * FROM rules ORDER BY pattern COLLATE NOCASE").fetchall()


def delete_rule(conn, rule_id):
    """Forget the rule. Transactions it already changed keep their category.
    Returns the rule, or None if there was no such rule."""
    row = conn.execute("SELECT * FROM rules WHERE id = ?", (rule_id,)).fetchone()
    conn.execute("DELETE FROM rules WHERE id = ?", (rule_id,))
    return row


def add_rule(conn, pattern, category=None, kind=None):
    """Save a rule from the chat and apply it to every past transaction whose
    description contains the pattern. Unlike the transaction screen, a blank
    category or kind leaves that part of each transaction alone, so "treat
    Venmo as a transfer" doesn't wipe Venmo's categories. Returns how many
    transactions it changed."""
    conn.execute("""INSERT INTO rules (pattern, category, kind, created_at)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(pattern) DO UPDATE SET category = excluded.category,
                                                       kind = excluded.kind""",
                 (pattern, category or None, kind or None, _now()))
    cur = conn.execute("""UPDATE transactions SET category = COALESCE(?, category),
                                                  kind = COALESCE(?, kind), edited = 1
                          WHERE instr(lower(description), lower(?)) > 0""",
                       (category or None, kind or None, pattern))
    return cur.rowcount


def set_transactions(conn, ids, category=None, kind=None):
    """Recategorize specific transactions; blank leaves that part alone.
    Returns how many exist and were changed."""
    if not ids:
        return 0
    marks = ",".join("?" * len(ids))
    cur = conn.execute(f"""UPDATE transactions SET category = COALESCE(?, category),
                                                   kind = COALESCE(?, kind), edited = 1
                           WHERE id IN ({marks})""", (category or None, kind or None, *ids))
    return cur.rowcount


def categories_in_use(conn):
    """Every category name a transaction has, plus the built-in list."""
    seen = [r["cat"] for r in conn.execute(
        f"SELECT DISTINCT {CATEGORY_SQL} AS cat FROM transactions t ORDER BY cat")]
    return sorted(set(seen) | set(CATEGORIES), key=str.lower)


def search(conn, text="", start=None, end=None, category=None, kind=None, limit=40):
    """Transactions whose description contains `text`, newest first. start and
    end are inclusive ISO dates. Returns (rows, total_matching)."""
    where, args = ["1"], []
    if text:
        where.append("instr(lower(t.description), lower(?)) > 0")
        args.append(text)
    if start:
        where.append("t.date >= ?")
        args.append(start)
    if end:
        where.append("t.date <= ?")
        args.append(end)
    if category:
        where.append(f"lower({CATEGORY_SQL}) = lower(?)")
        args.append(category)
    if kind:
        where.append("t.kind = ?")
        args.append(kind)
    w = " AND ".join(where)
    total = conn.execute(f"SELECT COUNT(*) FROM transactions t WHERE {w}", args).fetchone()[0]
    rows = conn.execute(f"""SELECT t.*, {CATEGORY_SQL} AS cat, a.name AS account
                            FROM transactions t JOIN accounts a ON a.id = t.account_id
                            WHERE {w} ORDER BY t.date DESC, t.id DESC LIMIT ?""",
                        (*args, limit)).fetchall()
    return rows, total


# ---------------------------------------------------------------- chat

def add_message(conn, role, content):
    conn.execute("INSERT INTO messages (role, content, created_at) VALUES (?, ?, ?)",
                 (role, content, _now()))


def list_messages(conn):
    return conn.execute("SELECT * FROM messages ORDER BY id").fetchall()


def clear_messages(conn):
    conn.execute("DELETE FROM messages")


# ---------------------------------------------------------------- periods

def period(view, anchor):
    """(start, end_exclusive, label) of the week (Mon–Sun) or month holding anchor."""
    if view == "week":
        start = anchor - datetime.timedelta(days=anchor.weekday())
        end = start + datetime.timedelta(days=7)
        last = end - datetime.timedelta(days=1)
        if start.month == last.month:
            label = f"{start:%b} {start.day}–{last.day}"
        else:
            label = f"{start:%b} {start.day} – {last:%b} {last.day}"
        return start, end, label
    start = anchor.replace(day=1)
    end = (start + datetime.timedelta(days=32)).replace(day=1)
    return start, end, f"{start:%B %Y}"


def step(view, anchor, n):
    """Move anchor n weeks or months."""
    if view == "week":
        return anchor + datetime.timedelta(weeks=n)
    m = anchor.year * 12 + anchor.month - 1 + n
    return datetime.date(m // 12, m % 12 + 1, 1)


def _range(start, end):
    return start.isoformat(), end.isoformat()


def totals(conn, start, end):
    row = conn.execute("""
        SELECT COALESCE(-SUM(CASE WHEN kind = 'spend' THEN amount END), 0) AS spent,
               COALESCE(SUM(CASE WHEN kind = 'income' THEN amount END), 0) AS income,
               COUNT(CASE WHEN kind = 'spend' THEN 1 END) AS n
        FROM transactions WHERE date >= ? AND date < ?""", _range(start, end)).fetchone()
    return {"spent": round(row["spent"], 2), "income": round(row["income"], 2), "n": row["n"]}


def by_category(conn, start, end):
    return conn.execute(f"""
        SELECT {CATEGORY_SQL} AS cat, -SUM(t.amount) AS spent, COUNT(*) AS n
        FROM transactions t
        WHERE t.kind = 'spend' AND t.date >= ? AND t.date < ?
        GROUP BY cat HAVING spent != 0 ORDER BY spent DESC""", _range(start, end)).fetchall()


def history(conn, view, anchor, n=12):
    """Spending for the n periods ending with the one holding anchor, oldest first."""
    out = []
    for i in range(n - 1, -1, -1):
        a = step(view, anchor, -i)
        start, end, label = period(view, a)
        out.append({"start": start, "label": label, **totals(conn, start, end)})
    return out


PROJECTS = "Home Projects"   # big one-off home costs, shown apart from everyday spending


def monthly(conn, n=12, newest=None, today=None):
    """n months, newest first, ending with the month holding `newest` (default
    this month): what was spent, how much of it was home projects, and the
    rest. The month in progress also gets a run rate: everyday spending so
    far / days so far × days in the month, plus the projects paid so far
    (a one-off project bill doesn't recur because the month goes on)."""
    today = today or datetime.date.today()
    newest = (newest or today).replace(day=1)
    out = []
    for i in range(n):
        start = step("month", newest, -i)
        _, end, label = period("month", start)
        row = conn.execute(f"""
            SELECT COALESCE(-SUM(t.amount), 0) AS spent,
                   COALESCE(-SUM(CASE WHEN {CATEGORY_SQL} = ? THEN t.amount END), 0) AS projects,
                   COUNT(*) AS n
            FROM transactions t WHERE t.kind = 'spend' AND t.date >= ? AND t.date < ?""",
            (PROJECTS, *_range(start, end))).fetchone()
        m = {"start": start, "label": label, "n": row["n"], "spent": round(row["spent"], 2),
             "projects": round(row["projects"], 2),
             "without": round(row["spent"] - row["projects"], 2), "pace": None}
        if start <= today < end:
            scale = (end - start).days / today.day
            without = round(m["without"] * scale, 2)
            m["pace"] = {"spent": round(without + m["projects"], 2), "without": without,
                         "days": today.day, "of": (end - start).days}
        out.append(m)
    return out


def transactions(conn, start, end, category=None, kind=None):
    sql = f"""SELECT t.*, {CATEGORY_SQL} AS cat, a.name AS account
              FROM transactions t JOIN accounts a ON a.id = t.account_id
              WHERE t.date >= ? AND t.date < ?"""
    args = list(_range(start, end))
    if category:
        sql += f" AND {CATEGORY_SQL} = ?"
        args.append(category)
    if kind:
        sql += " AND t.kind = ?"
        args.append(kind)
    return conn.execute(sql + " ORDER BY t.date DESC, t.id DESC", args).fetchall()


def accounts(conn):
    return conn.execute("""
        SELECT a.*, COUNT(t.id) AS n, MIN(t.date) AS first, MAX(t.date) AS last
        FROM accounts a LEFT JOIN transactions t ON t.account_id = a.id
        GROUP BY a.id ORDER BY a.kind, a.last_four""").fetchall()


def latest_date(conn):
    row = conn.execute("SELECT MAX(date) AS d FROM transactions").fetchone()
    return datetime.date.fromisoformat(row["d"]) if row["d"] else None


# ---------------------------------------------------------------- sync

def upsert_synced(conn, account_id, rows, start, end):
    """Make the stored transactions for these accounts between start and end
    (inclusive ISO dates) match `rows` exactly. New ones are added; changed ones
    are updated, except the category and kind of any you edited here; ones that
    vanished upstream (a pending charge that posted under a new id, a deleted
    duplicate) are removed. Returns (added, updated, removed)."""
    rules = conn.execute("SELECT * FROM rules").fetchall()
    added = updated = 0
    for r in rows:
        acct = account_id(r) if callable(account_id) else account_id
        old = conn.execute("SELECT * FROM transactions WHERE account_id = ? AND fingerprint = ?",
                           (acct, r["fingerprint"])).fetchone()
        if old is None:
            rule = _rule_for(rules, r["description"])
            conn.execute(
                """INSERT INTO transactions
                   (account_id, date, description, amount, chase_category, chase_type,
                    category, kind, fingerprint, imported_at, pending)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (acct, r["date"], r["description"], r["amount"], r["chase_category"],
                 r["chase_type"], rule["category"] if rule and rule["category"] else None,
                 rule["kind"] if rule and rule["kind"] else r["kind"],
                 r["fingerprint"], _now(), int(r.get("pending", 0))))
            added += 1
            continue
        fields = {"date": r["date"], "description": r["description"], "amount": r["amount"],
                  "chase_category": r["chase_category"], "chase_type": r["chase_type"],
                  "pending": int(r.get("pending", 0))}
        if not old["edited"] and not _rule_for(rules, r["description"]):
            fields["kind"] = r["kind"]
        if any(old[k] != v for k, v in fields.items()):
            conn.execute(f"UPDATE transactions SET {', '.join(k + ' = ?' for k in fields)} WHERE id = ?",
                         (*fields.values(), old["id"]))
            updated += 1
    keep = {r["fingerprint"] for r in rows}
    stale = [row["id"] for row in conn.execute(
        """SELECT t.id, t.fingerprint FROM transactions t JOIN accounts a ON a.id = t.account_id
           WHERE a.kind = 'monarch' AND t.date >= ? AND t.date <= ?""", (start, end))
        if row["fingerprint"] not in keep]
    conn.executemany("DELETE FROM transactions WHERE id = ?", [(i,) for i in stale])
    return added, updated, len(stale)


def set_meta(conn, key, value):
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    conn.execute("INSERT INTO meta VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                 (key, value))


def get_meta(conn, key):
    conn.execute("CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT)")
    row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else None
