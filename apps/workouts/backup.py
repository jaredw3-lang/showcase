"""Nightly backup: a consistent copy of the SQLite database, keep the last 14.

    python3 backup.py      # -> ../workouts-backups/workouts-YYYYmmdd-HHMMSS.db

Uses sqlite's online backup API, so it's safe while the app is writing.
Same disk as the data — version history, not disaster recovery.
"""
import datetime
import glob
import os
import sqlite3

import db

KEEP = 14
DEST = os.environ.get("BACKUP_DIR") or os.path.join(os.path.dirname(db.ROOT), "workouts-backups")

if __name__ == "__main__":
    os.makedirs(DEST, exist_ok=True)
    out = os.path.join(DEST, f"workouts-{datetime.datetime.now():%Y%m%d-%H%M%S}.db")
    src = sqlite3.connect(db.DB_PATH)
    dst = sqlite3.connect(out)
    src.backup(dst)
    dst.close()
    src.close()
    for old in sorted(glob.glob(os.path.join(DEST, "workouts-*.db")))[:-KEEP]:
        os.remove(old)
    print(out)
