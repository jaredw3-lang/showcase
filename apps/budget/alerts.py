"""Things worth a second look, flagged after each sync and sent on Telegram.

  .venv/bin/python alerts.py          # scan, then message anything new
  .venv/bin/python alerts.py --dry    # scan and print, send nothing

Two kinds of flag, both on the app's "To check" page until you answer them:

- **odd**: a charge that doesn't look like your usual: the same amount twice
  in two days, a first charge from somewhere new that's big, far more than you
  usually spend at that place, anything over $1,000, or a fee.
- **split**: a bill you may have paid for a group and could Venmo-request
  for: a big dinner, tickets, a trip, a party-size grocery run, or several
  identical charges the same day (tickets for other people).

Places you never split (a wine club, a subscription) can be silenced for
good: `alerts.py --never-split "Hollow Oak"` (any part of the name). That
closes their open split flags and no split flag is raised for them again;
odd-charge flags (double charges, fees) still are.

Each transaction is flagged at most once per kind; answering ("looks fine",
"requested", "not shared") is remembered, so nothing nags twice. Pending
charges are skipped: Monarch gives a charge a new id when it posts, so
flagging the pending one would flag it twice.
"""
import argparse
import datetime
import json
import os
import re
import statistics
import urllib.parse
import urllib.request

import db

APP_URL = os.environ.get("BUDGET_URL", "http://127.0.0.1:5012")
TELEGRAM_ENV = os.path.expanduser("~/.claude/channels/telegram/.env")
TELEGRAM_CHAT = os.environ.get("BUDGET_TELEGRAM_CHAT", "")

FIRST_DAYS = 60   # the first scan looks back this far, and sends one summary
DAYS = 45         # later scans: the window sync re-reads

# (words in the category name, at least this much, what to call it)
SPLIT_GROUPS = [
    (("restaurant", "bars", "food & drink", "dining"), 200, "Big dinner or bar tab"),
    (("entertainment", "recreation", "parties", "events"), 200, "Tickets or an outing"),
    (("travel", "vacation", "hotel", "airline"), 400, "Trip cost"),
    (("grocer",), 350, "Party-size grocery run"),
    (("taxi", "ride share"), 120, "Long ride"),
]
TICKET_WORDS = ("travel", "vacation", "airline", "entertainment", "recreation", "events")
PAYBACK_WORDS = ("venmo", "zelle", "paypal", "cash app")
FEE_WORDS = ("late fee", "interest charge", "overdraft", "foreign transaction", "annual fee")

NEVER_SPLIT_KEY = "never_split"   # meta: JSON list of lowercase name fragments

STATUSES = {"odd": ("fine",), "split": ("requested", "not_shared")}


def _money(v):
    return f"${v:,.2f}"


def _day(iso):
    return datetime.date.fromisoformat(iso).strftime("%b %-d")


def _spend_rows(conn, since):
    return conn.execute(f"""SELECT t.*, {db.CATEGORY_SQL} AS cat FROM transactions t
                            WHERE t.kind = 'spend' AND t.pending = 0 AND t.date >= ?
                            ORDER BY t.date, t.id""", (since,)).fetchall()


def _odd_reason(t, prior, twins, first_date):
    amt = -t["amount"]
    d = datetime.date.fromisoformat(t["date"])
    if re.search(r"\bfees?\b", t["cat"].lower()) or \
            any(w in t["description"].lower() for w in FEE_WORDS):
        return "A fee"
    if amt >= 50 and twins:
        return "Same amount here twice in a row: charged twice?"
    if not prior:
        # Only call it new if there's enough history before it to know.
        if amt >= 500 and first_date and d - first_date >= datetime.timedelta(days=90):
            return "First charge from here, and a big one"
    elif len(prior) >= 3:
        usual = statistics.median(prior)
        if amt >= 3 * usual and amt > max(prior) and amt - usual >= 150:
            return f"About {amt / usual:.0f}× your usual {_money(usual)} here"
    return None


def never_split(conn):
    return json.loads(db.get_meta(conn, NEVER_SPLIT_KEY) or "[]")


def _is_never_split(desc, quiet):
    d = desc.lower()
    return any(q in d for q in quiet)


def add_never_split(conn, name):
    """Never ask about splitting charges whose name contains `name`; closes
    their open split flags. Returns how many open flags were closed."""
    name = name.strip().lower()
    if not name:
        raise ValueError("empty name")
    quiet = never_split(conn)
    if name not in quiet:
        quiet.append(name)
        db.set_meta(conn, NEVER_SPLIT_KEY, json.dumps(quiet))
    closed = 0
    for f in flags(conn):
        if f["type"] == "split" and _is_never_split(f["description"], [name]):
            answer(conn, f["flag_id"], "not_shared")
            closed += 1
    conn.commit()
    return closed


def _split_reason(t, same_day):
    amt = -t["amount"]
    cat = t["cat"].lower()
    if len(same_day) >= 2 and amt >= 100 and any(w in cat for w in TICKET_WORDS):
        return f"{len(same_day)} charges of {_money(amt)} the same day: tickets for others?"
    for words, least, label in SPLIT_GROUPS:
        if amt >= least and any(w in cat for w in words):
            return label
    return None


def scan(conn, today=None, days=DAYS):
    """Flag spending from the last `days` days. Returns the new flags' ids."""
    today = today or datetime.date.today()
    since = today - datetime.timedelta(days=days)
    rows = _spend_rows(conn, (since - datetime.timedelta(days=365)).isoformat())
    first = conn.execute("SELECT MIN(date) FROM transactions").fetchone()[0]
    first_date = datetime.date.fromisoformat(first) if first else None
    by_merchant = {}
    for r in rows:
        by_merchant.setdefault(r["description"].lower(), []).append(r)
    quiet = never_split(conn)
    new = []
    for t in rows:
        if t["date"] < since.isoformat() or t["amount"] >= 0:
            continue
        d = datetime.date.fromisoformat(t["date"])
        here = by_merchant[t["description"].lower()]
        prior = [-r["amount"] for r in here
                 if r["amount"] < 0 and (r["date"], r["id"]) < (t["date"], t["id"])
                 and (d - datetime.date.fromisoformat(r["date"])).days <= 365]
        # earlier same-amount charge the same or the day before (the later one is the odd one)
        twins = [r for r in here if r["amount"] == t["amount"]
                 and (r["date"], r["id"]) < (t["date"], t["id"])
                 and (d - datetime.date.fromisoformat(r["date"])).days <= 1]
        same_day = [r for r in here if r["amount"] == t["amount"] and r["date"] == t["date"]]
        flags = []
        split = None if _is_never_split(t["description"], quiet) else _split_reason(t, same_day)
        tickets = split and len(same_day) >= 2 and "tickets" in split
        # several identical tickets: flag the first of them once, not each
        if split and not (tickets and same_day[0]["id"] != t["id"]):
            flags.append(("split", split))
        # A likely group bill is already on the list; only call it odd too
        # if it looks like a double charge (and not a set of tickets).
        odd = _odd_reason(t, prior, twins, first_date)
        if odd and (not split or (twins and not tickets)):
            flags.append(("odd", odd))
        for kind, reason in flags:
            cur = conn.execute("""INSERT OR IGNORE INTO flags (tx_id, type, reason, created_at)
                                  VALUES (?, ?, ?, ?)""", (t["id"], kind, reason, db._now()))
            if cur.rowcount:
                new.append(cur.lastrowid)
    return new


def flags(conn, status="open"):
    """Flags with their transaction, newest charge first. For a split, `paid`
    names money that came in by Venmo/Zelle/etc. in the three weeks after,
    which may mean it's already settled."""
    rows = conn.execute(f"""
        SELECT f.id AS flag_id, f.type, f.reason, f.status, f.notified_at,
               t.*, {db.CATEGORY_SQL} AS cat, a.name AS account
        FROM flags f JOIN transactions t ON t.id = f.tx_id JOIN accounts a ON a.id = t.account_id
        WHERE f.status = ? ORDER BY t.date DESC, t.id DESC""", (status,)).fetchall()
    out = []
    for r in rows:
        r = dict(r)
        r["paid"] = None
        if r["type"] == "split":
            end = (datetime.date.fromisoformat(r["date"]) + datetime.timedelta(days=21)).isoformat()
            like = " OR ".join("instr(lower(description), ?) > 0" for _ in PAYBACK_WORDS)
            p = conn.execute(f"""SELECT date, amount, description FROM transactions
                                 WHERE amount > 0 AND date >= ? AND date <= ? AND ({like})
                                 ORDER BY date LIMIT 1""",
                             (r["date"], end, *PAYBACK_WORDS)).fetchone()
            if p:
                r["paid"] = f"{_money(p['amount'])} came in by {p['description']} on {_day(p['date'])}"
        out.append(r)
    return out


def open_count(conn):
    return conn.execute("""SELECT COUNT(*) FROM flags f JOIN transactions t ON t.id = f.tx_id
                           WHERE f.status = 'open'""").fetchone()[0]


def answer(conn, flag_id, status):
    row = conn.execute("SELECT type FROM flags WHERE id = ?", (flag_id,)).fetchone()
    if not row or status not in STATUSES[row["type"]] + ("open",):
        return False
    conn.execute("UPDATE flags SET status = ? WHERE id = ?", (status, flag_id))
    return True


def message(conn, first=False):
    """The Telegram text for flags not yet sent, or None if there are none."""
    unsent = [f for f in flags(conn) if not f["notified_at"]]
    if not unsent:
        return None, []
    link = f"{APP_URL}/check"
    if first:
        n_split = sum(f["type"] == "split" for f in unsent)
        text = (f"💸 Budget now flags odd charges and group bills you might Venmo-request for. "
                f"From the last {FIRST_DAYS} days: {n_split} possible split{'s' if n_split != 1 else ''}, "
                f"{len(unsent) - n_split} odd charge{'s' if len(unsent) - n_split != 1 else ''}.\n{link}")
        return text, unsent
    lines = []
    for f in unsent[:8]:
        what = "Venmo for it?" if f["type"] == "split" else "Check it"
        lines.append(f"• {f['description']} {_money(-f['amount'])} ({_day(f['date'])}): "
                     f"{f['reason']}. {what}")
    if len(unsent) > 8:
        lines.append(f"…and {len(unsent) - 8} more")
    head = "💸 Budget: worth a look" if len(unsent) > 1 else "💸 Budget:"
    return head + "\n" + "\n".join(lines) + f"\n{link}", unsent


def telegram_send(text):
    token = None
    with open(TELEGRAM_ENV) as f:
        for line in f:
            if line.startswith("TELEGRAM_BOT_TOKEN="):
                token = line.split("=", 1)[1].strip().strip('"')
    if not token:
        raise RuntimeError("no Telegram bot token")
    body = urllib.parse.urlencode({"chat_id": TELEGRAM_CHAT, "text": text,
                                   "disable_web_page_preview": "true"}).encode()
    with urllib.request.urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                                body, timeout=20) as resp:
        if not json.load(resp).get("ok"):
            raise RuntimeError("Telegram refused the message")


def run(conn, send=telegram_send, today=None):
    """Scan, then send one message about anything new. Returns the text sent."""
    first = db.get_meta(conn, "alerts_started") is None
    scan(conn, today, FIRST_DAYS if first else DAYS)
    text, unsent = message(conn, first)
    if text and send:
        send(text)
    if send:
        conn.executemany("UPDATE flags SET notified_at = ? WHERE id = ?",
                         [(db._now(), f["flag_id"]) for f in unsent])
        db.set_meta(conn, "alerts_started", db._now())
    conn.commit()
    return text


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--dry", action="store_true", help="print instead of sending")
    p.add_argument("--never-split", metavar="NAME",
                   help="never ask about splitting charges whose name contains NAME")
    a = p.parse_args()
    c = db.connect()
    if a.never_split:
        n = add_never_split(c, a.never_split)
        print(f"Won't ask about splitting '{a.never_split}' again; closed {n} open flag(s). "
              f"Never-split list: {', '.join(never_split(c))}")
    elif a.dry:
        first = db.get_meta(c, "alerts_started") is None
        scan(c, days=FIRST_DAYS if first else DAYS)
        for f in flags(c):
            print(f"{f['date']} {f['type']:5} {-f['amount']:>9.2f}  {f['description'][:30]:30} "
                  f"{f['reason']}{'  [' + f['paid'] + ']' if f['paid'] else ''}")
        c.rollback()
    else:
        print(run(c) or "nothing new")
    c.close()
