"""Back up the recipe book.

  python3 backup.py                    # -> ~/Documents/recipe-book-backups/
  python3 backup.py /some/other/dir

The database and the photos are still ONE unit — a recipes.db without its media
is half a record, the cook history surviving with every dish faceless — but they
are backed up by DIFFERENT MEANS, because they change in completely different
ways:

  recipes.db   rewritten constantly, small (~780 KB)  -> a dated tarball a night,
                                                         KEEP of them retained
  data/media/  append-only, immutable, large (~44 MB) -> one mirrored directory,
                                                         new files added to it

This used to tar both together every night. That cost 15x: one live copy of every
photo plus fourteen identical copies inside fourteen archives. Media filenames are
uuid4 and written exactly once (see media.py), so those fourteen copies were
byte-for-byte the same file, and the job spent its time re-gzipping ~42 MB of
already-compressed JPEGs to capture a few hundred KB of real change — nightly, on
a single shared vCPU, three times over.

TO RESTORE: untar the dated archive for recipes.db, and take the photos from the
`media/` directory beside it. The mirror is a SUPERSET of any archive's media —
it never deletes — so an old database still finds every photo it references.

Uses SQLite's backup API rather than copying the file, so a snapshot taken while
the app is mid-write is still consistent.
"""
import datetime
import os
import shutil
import sqlite3
import sys
import tarfile
import tempfile

import db

DEFAULT_DEST = os.path.expanduser("~/Documents/recipe-book-backups")
KEEP = 14          # keep the most recent N database archives


def snapshot_db(target_path):
    """Consistent copy even if the app is writing right now."""
    source = sqlite3.connect(db.DB_PATH)
    dest = sqlite3.connect(target_path)
    with dest:
        source.backup(dest)
    source.close()
    dest.close()


def run(dest_dir=DEFAULT_DEST):
    if not os.path.exists(db.DB_PATH):
        print("Nothing to back up yet — no database.")
        return None

    os.makedirs(dest_dir, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    archive = os.path.join(dest_dir, f"recipe-book-{stamp}.tar.gz")

    with tempfile.TemporaryDirectory() as tmp:
        db_copy = os.path.join(tmp, "recipes.db")
        snapshot_db(db_copy)
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(db_copy, arcname="recipes.db")

    copied, kept = mirror_media(dest_dir)

    size = os.path.getsize(archive)
    conn = db.connect()
    counts = {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
              for t in ("recipes", "cooks", "media")}
    conn.close()

    print(f"{archive}  ({size/1024:.0f} KB)")
    print(f"  {counts['recipes']} recipes · {counts['cooks']} cooks · {counts['media']} photos")
    print(f"  media mirror: {copied} new, {kept} already held")

    prune(dest_dir)
    return archive


def mirror_media(dest_dir):
    """Append-only copy of data/media beside the archives. Returns (copied, kept).

    A file already in the mirror is skipped rather than re-copied: storage keys
    are uuid4 and written once, so same name means same bytes. Never overwriting
    is also what keeps this safe — if a live file were ever damaged or truncated,
    the mirror keeps the good copy instead of faithfully replicating the damage.

    Nothing is deleted here. A photo removed from the app stays in the mirror,
    which is what makes an old database restorable against a current mirror.
    """
    if not os.path.isdir(db.MEDIA):
        return 0, 0
    mirror = os.path.join(dest_dir, "media")
    os.makedirs(mirror, exist_ok=True)

    copied = kept = 0
    for name in os.listdir(db.MEDIA):
        source = os.path.join(db.MEDIA, name)
        if not os.path.isfile(source):
            continue
        target = os.path.join(mirror, name)
        if os.path.exists(target):
            kept += 1
            continue
        # Copy to a temp name first, then rename: a crash mid-copy would
        # otherwise leave a truncated file that every later run skips as "held".
        staging = target + ".partial"
        shutil.copy2(source, staging)
        os.replace(staging, target)
        copied += 1
    return copied, kept


def prune(dest_dir):
    """Keep the most recent KEEP archives; quietly drop older ones."""
    archives = sorted(
        f for f in os.listdir(dest_dir)
        if f.startswith("recipe-book-") and f.endswith(".tar.gz")
    )
    for stale in archives[:-KEEP]:
        os.remove(os.path.join(dest_dir, stale))
        print(f"  pruned {stale}")


if __name__ == "__main__":
    run(sys.argv[1] if len(sys.argv) > 1 else DEFAULT_DEST)
