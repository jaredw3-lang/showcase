"""Upload handling: validate, rename, store.

Three rules, all of which exist because uploads are the one place a personal app
touches untrusted bytes:

  1. The client's filename never reaches the filesystem. Storage keys are
     server-generated uuid4 + a extension we chose from the sniffed type.
  2. Type is decided by MAGIC BYTES, not by the Content-Type header or the
     extension — both are trivially spoofed.
  3. Size is capped before anything is written to disk.

EXIF: the browser resizes on a <canvas> before upload, which re-encodes the image
and drops EXIF (including GPS) as a side effect. That's convenient, not a
guarantee — it's client-side, so it can be bypassed. Nothing here depends on it;
these checks stand on their own.
"""
import os
import uuid

import db

MAX_BYTES = 20 * 1024 * 1024      # generous: the client normally sends <1 MB

# PDFs are read for extraction and then thrown away — see read_pdf below. The
# cap is much tighter than MAX_BYTES because a PDF is the one thing that arrives
# at full size: the browser can't shrink it on a canvas the way it does a photo.
MAX_PDF_BYTES = 10 * 1024 * 1024
PDF_MAGIC = b"%PDF-"

# Claude's vision API accepts jpeg/png/gif/webp. HEIC (what an iPhone shoots by
# default) is deliberately NOT here — the browser canvas converts it to JPEG on
# the way in, and accepting it raw would store something we can't later read.
#
# application/pdf is deliberately NOT here either, and that is load-bearing: this
# table drives save(), so keeping PDFs out of it is what guarantees every row in
# the media table is an image a template can put in an <img>.
SIGNATURES = [
    (b"\xff\xd8\xff",          "image/jpeg", ".jpg"),
    (b"\x89PNG\r\n\x1a\n",     "image/png",  ".png"),
    (b"GIF87a",                "image/gif",  ".gif"),
    (b"GIF89a",                "image/gif",  ".gif"),
]


class UploadError(ValueError):
    """Rejected upload. The message is safe to show the user."""


def sniff(head):
    """Leading bytes -> (mime, extension). WebP needs a split check: 'RIFF' at 0
    and 'WEBP' at 8, with the file size in between."""
    for magic, mime, ext in SIGNATURES:
        if head.startswith(magic):
            return mime, ext
    if head[:4] == b"RIFF" and head[8:12] == b"WEBP":
        return "image/webp", ".webp"
    if head[4:8] == b"ftyp" and head[8:12] in (b"heic", b"heix", b"mif1", b"heim"):
        raise UploadError(
            "That's a HEIC photo and it arrived unconverted — the page normally "
            "turns it into a JPEG before sending, so this usually means that step "
            "failed. Try picking it again. If it keeps happening, iPhone Settings "
            "→ Camera → Formats → Most Compatible shoots JPEG from the start."
        )
    raise UploadError("That doesn't look like an image (JPEG, PNG, WebP or GIF).")


def is_pdf(file_storage):
    """Cheap peek at the magic bytes, leaving the stream where it found it."""
    head = file_storage.stream.read(len(PDF_MAGIC))
    file_storage.stream.seek(0)
    return head == PDF_MAGIC


def read_pdf(file_storage):
    """Validate an uploaded PDF and return its bytes.

    Deliberately separate from save(): a PDF is read for extraction and never
    written to disk. Storing them would multiply — every nightly backup tars the
    whole media directory and fourteen are kept, so each stored byte costs
    fifteen — and nothing in the app can render a PDF anyway.

    The trade is real and worth naming: unlike a photographed page, there is no
    stored copy to check the transcription against afterwards. The review screen
    is the only chance to catch a misread.
    """
    data = file_storage.read(MAX_PDF_BYTES + 1)
    if not data:
        raise UploadError("That file was empty.")
    if len(data) > MAX_PDF_BYTES:
        raise UploadError(
            f"That PDF is over {MAX_PDF_BYTES // (1024 * 1024)} MB. Scanning fewer "
            "pages at a time usually fixes it."
        )
    if not data.startswith(PDF_MAGIC):
        raise UploadError("That doesn't look like a PDF.")
    return data


def save(file_storage, *, kind, recipe_id=None, cook_id=None, caption=None,
         position=None, width=None, height=None, conn=None):
    """Validate and store an uploaded file, returning its media row id.

    `width`/`height` are passed through from the browser (the canvas knows them
    after resizing) purely so the page can reserve layout space and avoid reflow.
    They're cosmetic — nothing trusts them.
    """
    if file_storage is None or not file_storage.filename:
        raise UploadError("No file was attached.")

    data = file_storage.read(MAX_BYTES + 1)
    if not data:
        raise UploadError("That file was empty.")
    if len(data) > MAX_BYTES:
        raise UploadError(f"That image is over {MAX_BYTES // (1024 * 1024)} MB.")

    mime, ext = sniff(data[:16])          # raises UploadError on anything unknown

    os.makedirs(db.MEDIA, exist_ok=True)
    storage_key = f"{uuid.uuid4().hex}{ext}"
    path = os.path.join(db.MEDIA, storage_key)
    with open(path, "wb") as fh:
        fh.write(data)

    own = conn is None
    conn = conn or db.connect()
    try:
        if position is None:
            position = db.next_position(conn, recipe_id) if recipe_id else 0
        media_id = db.add_media(
            conn, storage_key, kind, recipe_id=recipe_id, cook_id=cook_id,
            mime_type=mime, position=position, width=width, height=height,
            bytes_=len(data), caption=caption,
        )
        if own:
            conn.commit()
        return media_id
    except Exception:
        # Don't leave an orphan file behind if the insert fails.
        try:
            os.remove(path)
        except OSError:
            pass
        raise
    finally:
        if own:
            conn.close()


def delete(conn, media_id):
    """Remove the row and its file. Missing files are not an error — the row
    going away is what matters."""
    row = db.get_media(conn, media_id)
    if not row:
        return
    conn.execute("DELETE FROM media WHERE id = ?", (media_id,))
    try:
        os.remove(os.path.join(db.MEDIA, row["storage_key"]))
    except OSError:
        pass


def as_int(value):
    """Form field -> int or None, without raising on junk."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
