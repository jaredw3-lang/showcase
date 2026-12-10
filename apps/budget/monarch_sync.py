"""Pull transactions from Monarch Money, which is already linked to Chase and
everything else, so nobody has to download a CSV.

    .venv/bin/python monarch_sync.py login     # once: reads the login from 1Password
    .venv/bin/python monarch_sync.py           # sync (PM2 runs this every 3 hours)
    .venv/bin/python monarch_sync.py --days 400

Monarch has no official API. This uses the community-maintained
`monarchmoneycommunity` library, which talks to the same GraphQL endpoint as
Monarch's web app. If Monarch changes it, sync breaks until the library is
updated (`pip install -U monarchmoneycommunity`).

Monarch is the source of truth for what a transaction is: its category, and
whether its category group is expense, income, or transfer. Anything you
change in this app (category or kind) is kept across syncs. Transactions
Monarch hides from reports are stored as transfers so they never count.
"""
import argparse
import asyncio
import datetime
import json
import os
import subprocess
import sys

from dotenv import load_dotenv

from monarchmoney import LoginFailedException, MonarchMoney, RequireMFAException

import db

ROOT = os.path.dirname(os.path.abspath(__file__))
load_dotenv(os.path.join(ROOT, ".env"))
SESSION = os.environ.get("MONARCH_SESSION") or os.path.join(ROOT, "data", "monarch_session.pickle")
FIRST_SYNC_DAYS = 400   # a year of history for the bars, plus a margin
RESYNC_DAYS = 45        # Monarch recategorizes and posts pending charges for weeks
PAGE = 500
OP_VAULT = os.environ.get("OP_VAULT", "Private")
OP_ITEM = os.environ.get("MONARCH_OP_ITEM", "Monarch")

KIND_BY_GROUP = {"expense": "spend", "income": "income", "transfer": "transfer"}
# Monarch categories that count toward nothing, like a transfer. Taxes are a
# few huge payments a year that swamp the weekly and monthly picture.
LEFT_OUT = {c.strip() for c in os.environ.get("BUDGET_LEFT_OUT", "Taxes").split(",") if c.strip()}


class NotLoggedIn(RuntimeError):
    pass


def logged_in():
    return os.path.exists(SESSION)


def _op(*args):
    """Run the 1Password CLI. Uses OP_SERVICE_ACCOUNT_TOKEN from .env when set
    (a read-only service account); otherwise the
    1Password app's CLI integration, which asks for Touch ID. Values are
    returned to this process only and never printed or logged."""
    env = dict(os.environ)
    token = os.environ.get("OP_SERVICE_ACCOUNT_TOKEN")
    if token:
        env["OP_SERVICE_ACCOUNT_TOKEN"] = token
    out = subprocess.run(["op", *args], env=env, capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise LoginFailedException(f"1Password: {(out.stderr or out.stdout).strip()[:300]}")
    return out.stdout.strip()


def _credentials():
    """(email, password, one-time code or None) for the Monarch item in 1Password."""
    item = json.loads(_op("item", "get", OP_ITEM, "--vault", OP_VAULT, "--format", "json",
                          "--reveal"))
    fields = {(f.get("purpose") or f.get("id") or "").lower(): f.get("value")
              for f in item.get("fields") or []}
    email, password = fields.get("username"), fields.get("password")
    if not email or not password:
        raise LoginFailedException(f"The 1Password item '{OP_ITEM}' has no username or password.")
    has_otp = any(f.get("type") == "OTP" for f in item.get("fields") or [])
    code = _op("item", "get", OP_ITEM, "--vault", OP_VAULT, "--otp") if has_otp else None
    return email, password, code


async def _login():
    email, password, code = _credentials()
    mm = MonarchMoney(session_file=SESSION)
    try:
        await mm.login(email, password, use_saved_session=False, save_session=True)
    except RequireMFAException:
        if not code:
            raise LoginFailedException(
                "Monarch wants a two-factor code and the 1Password item has no one-time "
                "password field. Add Monarch's authenticator setup to that item.")
        await mm.multi_factor_authenticate(email, password, code)
        mm.save_session(SESSION)
    os.chmod(SESSION, 0o600)
    accounts = await mm.get_accounts()
    print(f"Signed in to Monarch. It sees {len(accounts.get('accounts', []))} accounts.")


def to_row(t, kind_by_category):
    category = t.get("category") or {}
    kind = kind_by_category.get(category.get("id"), "spend")
    if t.get("hideFromReports") or category.get("name") in LEFT_OUT:
        kind = "transfer"
    merchant = (t.get("merchant") or {}).get("name")
    return {
        "date": t["date"],
        "description": merchant or t.get("plaidName") or "(no description)",
        "amount": round(float(t["amount"]), 2),   # Monarch: negative = money out, like Chase
        "chase_category": category.get("name") or "",
        "chase_type": t.get("plaidName") or "",
        "kind": kind,
        "fingerprint": f"monarch:{t['id']}",
        "pending": bool(t.get("pending")),
        "account": t.get("account") or {},
    }


def drop_twin_accounts(rows):
    """Drop rows from an account Monarch has twice. When the same bank login
    is connected twice (two people each linking a joint account), Monarch
    holds two copies of one account with the same name and the same
    transactions under different ids, and every charge would count twice. Two
    same-named accounts are twins only when most of the smaller one's
    transactions (date, amount, description) are also in the larger, because
    some banks really do have several distinct accounts with one name.
    The smaller copy goes; on a tie, the one with the higher id."""
    by_account = {}
    for r in rows:
        by_account.setdefault(r["account"].get("id"), []).append(r)
    by_name = {}
    for acct, rs in by_account.items():
        by_name.setdefault(rs[0]["account"].get("displayName"), []).append(acct)
    drop = set()
    for accts in by_name.values():
        accts.sort(key=lambda a: (-len(by_account[a]), str(a)))
        for i, keep in enumerate(accts):
            if keep in drop:
                continue
            kept = {(r["date"], r["amount"], r["description"]) for r in by_account[keep]}
            for other in accts[i + 1:]:
                theirs = [(r["date"], r["amount"], r["description"]) for r in by_account[other]]
                if other not in drop and sum(t in kept for t in theirs) >= 0.8 * len(theirs):
                    drop.add(other)
    return [r for r in rows if r["account"].get("id") not in drop]


async def _fetch(days):
    if not logged_in():
        raise NotLoggedIn("Not connected to Monarch yet.")
    mm = MonarchMoney(session_file=SESSION)
    mm.load_session(SESSION)
    cats = await mm.get_transaction_categories()
    kind_by_category = {c["id"]: KIND_BY_GROUP.get((c.get("group") or {}).get("type"), "spend")
                        for c in cats.get("categories", [])}
    end = datetime.date.today()
    start = end - datetime.timedelta(days=days)
    out, offset = [], 0
    while True:
        page = await mm.get_transactions(limit=PAGE, offset=offset, start_date=start.isoformat(),
                                         end_date=end.isoformat())
        results = page["allTransactions"]["results"]
        out += [to_row(t, kind_by_category) for t in results]
        offset += len(results)
        if not results or offset >= page["allTransactions"]["totalCount"]:
            break
    return start.isoformat(), end.isoformat(), drop_twin_accounts(out)


def sync(days=None, conn=None):
    """Fetch and store. Returns a dict summary; raises NotLoggedIn or the
    library's exceptions on failure (after recording the error)."""
    own = conn is None
    conn = conn or db.connect()
    try:
        if days is None:
            days = RESYNC_DAYS if db.get_meta(conn, "monarch_last_sync") else FIRST_SYNC_DAYS
        try:
            start, end, rows = asyncio.run(_fetch(days))
        except Exception as e:  # noqa: BLE001 — record any failure for the Sync page
            db.set_meta(conn, "monarch_last_error", f"{datetime.datetime.now():%b %-d %-I:%M%p}: {e}")
            conn.commit()
            raise
        accounts = {}

        def account_id(r):
            a = r["account"]
            key = a.get("id") or "unknown"
            if key not in accounts:
                accounts[key] = db.account_for(conn, "monarch", key, a.get("displayName") or "Monarch")
            return accounts[key]

        added, updated, removed = db.upsert_synced(conn, account_id, rows, start, end)
        db.set_meta(conn, "monarch_last_sync", datetime.datetime.now().isoformat(timespec="seconds"))
        db.set_meta(conn, "monarch_last_error", "")
        conn.commit()
        return {"fetched": len(rows), "added": added, "updated": updated, "removed": removed,
                "start": start, "end": end}
    finally:
        if own:
            conn.close()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("command", nargs="?", default="sync", choices=["sync", "login"])
    p.add_argument("--days", type=int)
    args = p.parse_args()
    if args.command == "login":
        try:
            asyncio.run(_login())
        except LoginFailedException as e:
            sys.exit(f"Monarch said no: {e}")
        sys.exit(0)
    try:
        s = sync(args.days)
    except NotLoggedIn as e:
        sys.exit(f"{e} Run: .venv/bin/python monarch_sync.py login")
    print(f"{datetime.datetime.now():%Y-%m-%d %H:%M} {s['start']}..{s['end']}: "
          f"{s['fetched']} fetched, {s['added']} new, {s['updated']} changed, {s['removed']} removed")
    # Then flag odd charges and maybe-split bills, and say so on Telegram. A
    # failure here is logged but doesn't make the sync look failed.
    import alerts
    conn = db.connect()
    try:
        sent = alerts.run(conn)
        if sent:
            print("alerts sent:", sent.splitlines()[0])
    except Exception as e:  # noqa: BLE001
        print(f"alerts failed: {e}")
    finally:
        conn.close()
