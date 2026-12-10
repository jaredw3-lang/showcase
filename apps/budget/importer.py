"""Read Chase CSV downloads into plain transaction dicts.

Chase gives two different files, told apart by their header row:

  credit card: Transaction Date,Post Date,Description,Category,Type,Amount,Memo
  checking:    Details,Posting Date,Description,Amount,Type,Balance,Check or Slip #

In both, money out is negative. Every row comes back with a `kind`:

  spend     counts toward spending (a refund is a negative spend)
  income    money in: pay, Zelle received
  transfer  money moving between your own accounts — ignored in totals

Transfers matter most. Paying the card from checking shows up twice (a debit
in checking, a "Payment" on the card), and the purchases themselves are
already on the card, so counting either one would double your spending.

    python3 -m importer some.csv     # show how a file would be read
"""
import csv
import datetime
import hashlib
import io
import re
import sys

CARD_HEADER = {"Transaction Date", "Post Date", "Description", "Category", "Type", "Amount"}
CHECKING_HEADER = {"Details", "Posting Date", "Description", "Amount", "Type", "Balance"}

# Checking descriptions that are money moving between your own accounts.
TRANSFER_PATTERNS = [
    r"payment to chase card",
    r"chase credit crd",
    r"\bautopay\b",
    r"online transfer",
    r"\btransfer (to|from)\b",
    r"\bacct_xfer\b",
]

ZELLE_OUT = re.compile(r"zelle (payment )?to (?P<who>.+?)( \w*\d{5,}\w*)?$", re.I)
ZELLE_IN = re.compile(r"zelle (payment )?from (?P<who>.+?)( \w*\d{5,}\w*)?$", re.I)


class ImportError_(ValueError):
    """A file we could not read, with a message fit to show the user."""


def last_four(filename):
    """Chase names downloads like Chase1234_Activity20261011.CSV."""
    m = re.search(r"chase(\d{4})", filename or "", re.I)
    return m.group(1) if m else None


def _date(s):
    return datetime.datetime.strptime(s.strip(), "%m/%d/%Y").date().isoformat()


def _amount(s):
    return round(float(s.replace(",", "").replace("$", "").strip()), 2)


def _is_transfer(description, chase_type):
    text = f"{description} {chase_type}".lower()
    return any(re.search(p, text) for p in TRANSFER_PATTERNS)


def _card_row(r):
    chase_type = (r.get("Type") or "").strip()
    kind = "transfer" if chase_type.lower() == "payment" else "spend"
    return {
        "date": _date(r["Transaction Date"]),
        "description": r["Description"].strip(),
        "amount": _amount(r["Amount"]),
        "chase_category": (r.get("Category") or "").strip(),
        "chase_type": chase_type,
        "kind": kind,
    }


def _checking_row(r):
    desc = " ".join(r["Description"].split())
    chase_type = (r.get("Type") or "").strip()
    amount = _amount(r["Amount"])
    category = ""
    if _is_transfer(desc, chase_type):
        kind = "transfer"
    elif amount > 0:
        kind = "income"
        if ZELLE_IN.search(desc):
            category = "Zelle"
    else:
        kind = "spend"
        if ZELLE_OUT.search(desc):
            category = "Zelle"
    return {
        "date": _date(r["Posting Date"]),
        "description": desc,
        "amount": amount,
        "chase_category": category,
        "chase_type": chase_type,
        "kind": kind,
    }


def parse(text, filename=""):
    """Return (account_kind, rows). Raises ImportError_ for anything unreadable."""
    text = text.lstrip("﻿")
    reader = csv.DictReader(io.StringIO(text))
    header = {h.strip() for h in (reader.fieldnames or []) if h}
    if CARD_HEADER <= header:
        account_kind, read = "card", _card_row
    elif CHECKING_HEADER <= header:
        account_kind, read = "checking", _checking_row
    else:
        raise ImportError_(
            f"{filename or 'That file'} doesn't look like a Chase download "
            f"(columns: {', '.join(sorted(header)) or 'none'}).")

    rows, seen = [], {}
    for n, r in enumerate(reader, start=2):
        r = {(k or "").strip(): (v or "") for k, v in r.items() if k}
        if not any(v.strip() for v in r.values()):
            continue
        try:
            row = read(r)
        except (KeyError, ValueError) as e:
            raise ImportError_(f"{filename or 'File'} line {n}: couldn't read it ({e}).")
        # Two identical coffees on the same day are two purchases, not a
        # duplicate. Counting repeats within the file keeps them apart while a
        # re-import of the same days still lands on the same fingerprints.
        base = (row["date"], row["description"], f"{row['amount']:.2f}")
        seen[base] = seen.get(base, 0) + 1
        row["fingerprint"] = hashlib.sha1(
            "|".join(base + (str(seen[base]),)).encode()).hexdigest()
        rows.append(row)
    return account_kind, rows


if __name__ == "__main__":
    for path in sys.argv[1:]:
        with open(path, encoding="utf-8-sig") as f:
            kind, rows = parse(f.read(), path)
        print(f"{path}: {kind}, {len(rows)} rows, card ending {last_four(path) or '?'}")
        for r in rows:
            print(f"  {r['date']}  {r['amount']:>9.2f}  {r['kind']:<8}  "
                  f"{r['chase_category'] or '-':<20}  {r['description']}")
