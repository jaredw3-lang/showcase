"""Build a fresh demo database: six months of made-up card and checking activity.

    BUDGET_DB=data/demo.db python3 demo_seed.py

Deletes the database at BUDGET_DB (or the default path) first, so running it
again resets the demo. Every merchant amount here is invented; the random
generator is seeded, so the demo looks the same after each reset.
"""
import datetime
import hashlib
import os
import random

import alerts
import db

# (description, chase category, typical amount, times a month)
CARD = [
    ("HARVEST LANE MARKET #552", "Groceries", 68, 4), ("CORNER GROCER #1711", "Groceries", 42, 2),
    ("SQ *DRIFTWOOD COFFEE", "Food & Drink", 5.75, 8), ("TACO NORTE 2291", "Food & Drink", 14, 3),
    ("DASHEATS*SAFFRON HOUSE", "Food & Drink", 38, 2), ("MORNING BUN BAKERY 0412", "Food & Drink", 7, 3),
    ("BOXWAVE MKTPL*2K4J8", "Shopping", 34, 4), ("BRIGHTMART 00027", "Shopping", 56, 1),
    ("FUELSTOP 57442", "Gas", 52, 2), ("RIDEHOP *TRIP", "Travel", 21, 3),
    ("STREAMBOX.TV", "Entertainment", 15.49, 1), ("TUNEFLOW MUSIC", "Entertainment", 10.49, 1),
    ("CITY POWER WEB ONLINE", "Bills & Utilities", 112, 1), ("FIBERLINK INTERNET", "Bills & Utilities", 80, 1),
    ("CORNERSTONE PHARMACY #3381", "Health & Wellness", 18, 1), ("IRONWORKS GYM", "Health & Wellness", 79, 1),
    ("TRAILHEAD OUTFITTERS #84", "Shopping", 89, 0.4), ("BUILDRIGHT HARDWARE 6234", "Home", 74, 0.8),
    ("GREENTHUMB LAWN CARE", "Bills & Utilities", 140, 0.5), ("LAKESIDE BUILDERS INV", "Home", 2400, 0.35),
    ("SKYLARK AIR", "Travel", 380, 0.25), ("HARBORVIEW INN", "Travel", 290, 0.2),
]
CHECKING = [
    ("ACME CORP PAYROLL PPD", "income", 4200, 2), ("ZELLE TO ALEX P", "spend", 60, 1),
    ("RENT AUTOPAY GREENLEAF PM", "spend", 2850, 1), ("CARD AUTOPAY", "transfer", 2600, 1),
    ("FRIENDPAY CASHOUT", "income", 45, 0.5),
]
RULES = [("LAKESIDE BUILDERS", "Home Projects", "spend"), ("GREENTHUMB LAWN CARE", "Home", "spend"),
         ("RENT AUTOPAY", "Rent", "spend"), ("ZELLE TO", "Zelle", "spend")]


def _fp(*parts):
    return hashlib.sha1("|".join(map(str, parts)).encode()).hexdigest()[:16]


def _rows(rng, merchants, start, end, checking=False):
    rows, day = [], start
    months = max(1, (end - start).days / 30)
    for desc, cat_or_kind, amt, per_month in merchants:
        n = rng.random() < per_month * months - int(per_month * months)
        for _ in range(int(per_month * months) + n):
            d = start + datetime.timedelta(days=rng.randrange((end - start).days + 1))
            value = round(amt * rng.uniform(0.75, 1.3), 2) if amt > 20 else amt
            if checking:
                kind = cat_or_kind
                rows.append({"date": d.isoformat(), "description": desc,
                             "amount": value if kind == "income" else -value, "chase_category": "",
                             "chase_type": "ACH_CREDIT" if kind == "income" else "ACH_DEBIT", "kind": kind})
            else:
                rows.append({"date": d.isoformat(), "description": desc, "amount": -value,
                             "chase_category": cat_or_kind, "chase_type": "Sale", "kind": "spend"})
    for i, r in enumerate(rows):
        r["fingerprint"] = _fp(r["date"], r["description"], r["amount"], i)
    return rows


def build():
    path = db.DB_PATH
    if os.path.exists(path):
        os.remove(path)
    conn = db.connect()
    rng = random.Random(7)
    for pattern, category, kind in RULES:
        db.add_rule(conn, pattern, category, kind)
    today = datetime.date.today()
    start = (today.replace(day=1) - datetime.timedelta(days=150)).replace(day=1)
    card = db.account_for(conn, "card", "4321", "Rewards card ••4321")
    checking = db.account_for(conn, "checking", "8765", "Checking ••8765")
    db.add_transactions(conn, card, _rows(rng, CARD, start, today))
    db.add_transactions(conn, checking, _rows(rng, CHECKING, start, today, checking=True))
    # Two charges for the "to check" list: a duplicate and an unusually large one.
    recent = (today - datetime.timedelta(days=2)).isoformat()
    db.add_transactions(conn, card, [
        {"date": recent, "description": "SQ *DRIFTWOOD COFFEE", "amount": -5.75, "chase_category": "Food & Drink",
         "chase_type": "Sale", "kind": "spend", "fingerprint": _fp("dup", 1)},
        {"date": recent, "description": "SQ *DRIFTWOOD COFFEE", "amount": -5.75, "chase_category": "Food & Drink",
         "chase_type": "Sale", "kind": "spend", "fingerprint": _fp("dup", 2)},
        {"date": recent, "description": "BOXWAVE MKTPL*9XQ21", "amount": -412.87, "chase_category": "Shopping",
         "chase_type": "Sale", "kind": "spend", "fingerprint": _fp("big", 1)},
        {"date": recent, "description": "OSTERIA ROMA DINNER", "amount": -186.40, "chase_category": "Food & Drink",
         "chase_type": "Sale", "kind": "spend", "fingerprint": _fp("split", 1)},
    ])
    for role, text in [
        ("user", "How much did I spend eating out last month, and what was the biggest one?"),
        ("assistant", "Last month you spent $412 on Food & Drink across 17 charges. The biggest was "
                      "DashEats (Saffron House) at $46.20. Coffee alone was $78, mostly Driftwood Coffee."),
        ("user", "File anything from Greenthumb Lawn Care under Home from now on."),
        ("assistant", "Done. I added a rule: descriptions containing 'GREENTHUMB LAWN CARE' go to "
                      "Home. It applied to 3 past charges too. You can remove it on Rules."),
    ]:
        db.add_message(conn, role, text)
    db.set_meta(conn, "last_sync", datetime.datetime.now().isoformat(timespec="seconds"))
    conn.commit()
    try:
        alerts.scan(conn, today=today)
        conn.commit()
    except Exception as e:  # the demo still works without the to-check list
        print("alerts.scan skipped:", e)
    n = conn.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]
    print(f"demo database ready: {path} ({n} transactions)")


if __name__ == "__main__":
    build()
