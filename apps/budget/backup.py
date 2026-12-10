"""Nightly backup: a consistent copy of the SQLite database, keep the last 14.

    python3 backup.py      # -> ../budget-backups/budget-YYYYmmdd-HHMMSS.db

Uses sqlite's online backup API, so it's safe while the app is writing.
Same disk as the data — version history, not disaster recovery.
"""
import datetime
import glob
import os
import sqlite3

import db

KEEP = 14
DEST = os.environ.get("BACKUP_DIR") or os.path.join(os.path.dirname(db.ROOT), "budget-backups")

if __name__ == "__main__":
    os.makedirs(DEST, exist_ok=True)
    out = os.path.join(DEST, f"budget-{datetime.datetime.now():%Y%m%d-%H%M%S}.db")
    src = sqlite3.connect(db.DB_PATH)
    dst = sqlite3.connect(out)
    src.backup(dst)
    dst.close()
    src.close()
    for old in sorted(glob.glob(os.path.join(DEST, "budget-*.db")))[:-KEEP]:
        os.remove(old)
    print(out)
