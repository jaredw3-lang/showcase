"""Add someone to the caddie — the only supported way to edit users.json.

  python src/adduser.py david --label David        # generates a password
  python src/adduser.py david --password "..."     # or set/reset a known one
  python src/adduser.py --list                     # who exists today

users.json holds plaintext passwords and is gitignored, so it exists ONLY on the
droplet and can never arrive by deploy. That makes hand-editing it over ssh the
default path, and hand-editing is how you get a stray comma that logs everyone
out at once — load_users() raises, before_request sees no users, and the app
falls through to its open dev mode. This script is here so nobody has to.

Three things it does that a text editor will not:

1. NEVER DROPS AN EXISTING USER. If users.json is absent the app is still
   serving, on the CADDIE_PASSWORD fallback in load_users() -- writing a fresh
   file containing only the new user would silently take that login away. So an
   absent file is seeded from the same fallback first, and the new user is added
   to it.
2. Writes atomically at mode 0600. A half-written users.json is an outage for
   everyone, and the file is a list of passwords.
3. Seeds profile/users/<name>/fixes.md, so their My Tips page opens on an empty
   list rather than nothing at all.

No restart: load_users() reads the file on every request, so the new login works
the moment this exits.
"""
import argparse
import json
import os
import secrets
import sys

from dotenv import load_dotenv

import users as users_mod

# users.py reads CADDIE_PASSWORD straight off the environment and never loads
# .env -- it doesn't have to, because everything that imports it (server.py,
# caddie.py) has already done so. This script is the exception: it is run as
# `ssh droplet "python .../adduser.py ..."`, and a non-interactive ssh command
# gets no .env. Without this line the fallback below reads empty on the one
# invocation that matters, and the "never drops an existing login" guarantee
# quietly inverts into the lockout it exists to prevent.
load_dotenv(os.path.join(users_mod.ROOT, ".env"))

# Ambiguous glyphs removed: this gets typed once, on a phone, probably on a first
# tee. 0/O and 1/l/I cost more than the handful of bits they add back.
ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def make_password(groups=3, size=4):
    """Hyphenated groups — 'k7rt-9wmq-3xda'. ~60 bits, and thumb-typable."""
    return "-".join(
        "".join(secrets.choice(ALPHABET) for _ in range(size)) for _ in range(groups)
    )


def read_users():
    """Raw users.json (original case preserved, unlike load_users()), plus
    whether it was actually on disk. Returns ({}, False) when it is not."""
    if not os.path.exists(users_mod.USERS_PATH):
        return {}, False
    with open(users_mod.USERS_PATH) as fh:
        return json.load(fh), True


def seed_from_fallback():
    """The single-user record load_users() synthesises from CADDIE_PASSWORD.

    Reproduced here rather than called, because load_users() returns the same
    shape whether it read a file or invented one, and only the invented case
    needs writing down."""
    pw = os.environ.get("CADDIE_PASSWORD")
    if not pw:
        return {}
    return {"alex": {"password": pw, "arccos": True, "label": "Alex"}}


def write_users(data):
    """Atomic + 0600. os.replace is the rename; the mode is set before any
    password is in the file, not after."""
    tmp = users_mod.USERS_PATH + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump(data, fh, indent=2, sort_keys=True)
        fh.write("\n")
    os.replace(tmp, users_mod.USERS_PATH)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Add or update a caddie login.")
    ap.add_argument("name", nargs="?", help="login name (lowercased)")
    ap.add_argument("--label", help="display name (default: capitalised login name)")
    ap.add_argument("--password", help="set an explicit password (default: generated)")
    ap.add_argument("--arccos", action="store_true",
                    help="this user's caddie reads data/profile.json. Only true for "
                         "whoever's Arccos login is in .env -- there is one profile, "
                         "so flagging a second user hands them the first one's data.")
    ap.add_argument("--list", action="store_true", help="list users and exit")
    args = ap.parse_args(argv)

    existing, on_disk = read_users()

    if args.list:
        if not on_disk:
            fb = seed_from_fallback()
            print(f"no users.json; running on the CADDIE_PASSWORD fallback"
                  f"{' as alex' if fb else ' with NO users (open dev mode)'}")
            existing = fb
        for n, rec in sorted(existing.items()):
            flag = " [arccos]" if rec.get("arccos") else ""
            print(f"  {n:<12} {rec.get('label') or n.capitalize()}{flag}")
        return 0

    if not args.name:
        ap.error("a login name is required (or pass --list)")

    # load_users() lowercases every key it returns and login lowercases what is
    # typed, so a capitalised key here would be a user nobody can ever log in as.
    name = args.name.strip().lower()
    if not name:
        ap.error("login name is empty")

    if not on_disk:
        existing = seed_from_fallback()
        if existing:
            print("-- no users.json yet; seeding it from CADDIE_PASSWORD so the "
                  "existing login keeps working")
        else:
            print("-- no users.json and no CADDIE_PASSWORD: the app is running open. "
                  "Writing this file CLOSES it, so add yourself too.")

    updating = name in existing
    if updating and not args.password:
        print(f"{name} already exists. Pass --password to reset it, or pick another name.",
              file=sys.stderr)
        return 1

    password = args.password or make_password()
    record = dict(existing.get(name) or {})
    record["password"] = password
    record["label"] = args.label or record.get("label") or name.capitalize()
    # Only set on create: --arccos is a flag, so its absence on an update would
    # otherwise silently demote a user who already had it.
    if not updating:
        record["arccos"] = bool(args.arccos)
    elif args.arccos:
        record["arccos"] = True

    existing[name] = record
    write_users(existing)

    # Their own tips file, empty but real -- write_tips() lays down the header
    # the My Tips page and the caddie both read.
    if not os.path.exists(users_mod.fixes_path(name)):
        users_mod.write_tips(name, [])

    print(f"-- {'updated' if updating else 'added'} {name} ({record['label']})"
          f"{' [arccos]' if record.get('arccos') else ''}")
    print("-- no restart needed; users.json is read on every request")
    print()
    print(f"   username: {name}")
    print(f"   password: {password}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
