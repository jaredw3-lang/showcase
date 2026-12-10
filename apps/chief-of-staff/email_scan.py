"""Read recent Gmail over IMAP and turn real commitments into SUGGESTIONS.

    python3 email_scan.py            # scan the last 3 days
    python3 email_scan.py --days 14  # first run / catching up
    python3 email_scan.py --dry-run  # print what it would suggest, save nothing

Auth is an app password (myaccount.google.com → Security → 2-Step Verification →
App passwords), same shape as the iCloud one the calendar uses. IMAP is read-only
here: the mailbox is opened with readonly=True, so a scan can never mark a
message read, move it, or delete it.

Nothing this file produces lands on the to-do list. It writes to `suggestions`,
which is inert until you accept one — see the header of db.py for why.
"""
import argparse
import datetime
import email
import email.header
import email.utils
import imaplib
import os
import threading
import time
import re
import sys

IMAP_HOST = "imap.gmail.com"
MAX_MESSAGES = 120          # a busy week; keeps one scan to a single model call

# Senders that never contain a commitment. Cheap pre-filter — every message
# dropped here is one we don't pay to have read.
NOISE = [
    "noreply@google.com", "no-reply@accounts.google", "notifications@",
    "newsletter@", "news@", "marketing@", "promo", "deals@", "info@",
    "updates@", "digest@", "@substack.com", "@mailchimp", "@sendgrid.net",
    "linkedin.com", "facebookmail.com", "twitter.com", "x.com",
    "instagram.com", "nextdoor.com", "@medium.com", "@quora.com",
]

NOISE_SUBJECTS = [
    "unsubscribe", "% off", "sale ends", "flash sale", "newsletter",
    "your daily", "weekly digest", "trending", "new post", "webinar",
    "black friday", "cyber monday", "limited time",
]


def _decode(raw):
    """MIME-encoded headers ('=?UTF-8?B?...') → readable text."""
    if not raw:
        return ""
    parts = []
    for chunk, charset in email.header.decode_header(raw):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(charset or "utf-8", "replace"))
        else:
            parts.append(chunk)
    return " ".join(parts).strip()


def _looks_like_noise(sender, subject):
    haystack = f"{sender} {subject}".lower()
    return (any(n in sender.lower() for n in NOISE)
            or any(n in haystack for n in NOISE_SUBJECTS))


def _decode_body(text):
    """Undo transfer encoding before anything tries to read the text.

    We fetch a bare body part without its MIME headers, so the encoding has to
    be inferred. Cheap and worth it: undecoded quoted-printable turns "Gate E11"
    into "Gate=20E11" and litters every line break with =0A, which is what the
    model then has to read a flight time out of.
    """
    import base64
    import quopri

    if len(re.findall(r"=[0-9A-F]{2}", text)) >= 2:
        try:
            text = quopri.decodestring(text.encode("utf-8", "replace")).decode(
                "utf-8", "replace")
        except Exception:                        # noqa: BLE001 - not actually QP
            pass
    stripped = re.sub(r"\s+", "", text)
    if len(stripped) > 40 and re.fullmatch(r"[A-Za-z0-9+/=]+", stripped):
        try:
            text = base64.b64decode(stripped + "===").decode("utf-8", "replace")
        except Exception:                        # noqa: BLE001 - not base64
            pass
    return text


def _strip_html(text):
    text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
    # We only fetch the first few KB of a body, so a big <style> block is often
    # TRUNCATED -- its closing tag never arrives, the rule above cannot match,
    # and the snippet fills up with CSS instead of the message. An opening tag
    # with no close means the rest of what we have is that block.
    text = re.sub(r"<(script|style)[^>]*>.*\Z", " ", text, flags=re.S | re.I)
    text = re.sub(r"<[^>]+>", " ", text)
    text = (text.replace("&nbsp;", " ").replace("&amp;", "&")
                .replace("&lt;", "<").replace("&gt;", ">").replace("&#39;", "'"))
    return re.sub(r"\s+", " ", text).strip()


# One IMAP connection, reused. Measured against Gmail: 1.66s to connect and log
# in, 0.26s to run the search afterwards -- so on a fresh connection per call,
# six sevenths of an email lookup is handshake. A single question can touch mail
# five times (search, narrow, narrow again, read, read), which was eight
# seconds of pure reconnection inside a reply that already felt slow.
#
# Held for IMAP_REUSE_SECONDS and revalidated with a NOOP before every use, so a
# connection Gmail has quietly dropped is replaced rather than raising in the
# middle of a tool call. Guarded by a lock: tool calls run on the bridge's
# stream thread while the cron scan may be running in another process, and
# imaplib objects are not safe to share across threads.
IMAP_REUSE_SECONDS = 300

_pool = {"conn": None, "at": 0.0}
_pool_lock = threading.Lock()


def _open():
    user = os.environ.get("GMAIL_ADDRESS")
    password = os.environ.get("GMAIL_APP_PASSWORD")
    if not user or not password:
        raise RuntimeError(
            "GMAIL_ADDRESS / GMAIL_APP_PASSWORD not set — email reading is off."
        )
    conn = imaplib.IMAP4_SSL(IMAP_HOST)
    conn.login(user, password)
    # readonly=True is the whole safety story and it lives here, so every caller
    # inherits it — a scan or a search can never mark a message read, move it,
    # or delete it.
    conn.select("INBOX", readonly=True)
    return conn


def _connect():
    """A read-only INBOX connection, reused when one is already warm.

    Callers must hand it back with _release(), NOT logout() — logging out would
    close the shared connection and put the next caller back on the slow path.
    """
    with _pool_lock:
        conn, at = _pool["conn"], _pool["at"]
        if conn is not None and (time.time() - at) < IMAP_REUSE_SECONDS:
            try:
                conn.noop()
                _pool["at"] = time.time()
                return conn
            except Exception:                    # noqa: BLE001 - dropped server-side
                _pool["conn"] = None
        elif conn is not None:
            try:
                conn.logout()
            except Exception:                    # noqa: BLE001
                pass
            _pool["conn"] = None

        conn = _open()
        _pool["conn"], _pool["at"] = conn, time.time()
        return conn


ALL_MAIL = '"[Gmail]/All Mail"'


def _connect_everywhere():
    """A read-only connection to All Mail: archived mail, not only the inbox.

    Deliberately not pooled. The pooled connection stays on INBOX for the scan,
    and switching it back and forth would race between threads. _release()
    logs this one out because it is not the pooled one. Spam and Trash are
    still left out; Gmail keeps those outside All Mail.
    """
    conn = _open()
    conn.select(ALL_MAIL, readonly=True)
    return conn


def _release(conn):
    """Hand a connection back. Kept alive if it is the pooled one."""
    with _pool_lock:
        if conn is _pool["conn"]:
            return
    try:
        conn.logout()
    except Exception:                            # noqa: BLE001
        pass


def close():
    """Drop the pooled connection. For a long-lived process shutting down."""
    with _pool_lock:
        if _pool["conn"] is not None:
            try:
                _pool["conn"].logout()
            except Exception:                    # noqa: BLE001
                pass
            _pool["conn"] = None


def _message(conn, num):
    """One message as {id, from, subject, date, snippet}, or None if unparseable.

    Headers plus the first 4KB of the first body part. Fetching whole messages
    would pull megabytes of marketing images for no gain — sender and subject
    carry most of the signal anyway. 4KB rather than 1.5KB because an HTML
    email's <head> and stylesheet routinely exceed 1.5KB on their own, leaving
    a snippet of pure CSS; the snippet is capped at 600 chars either way, so
    this costs IMAP transfer only and nothing at the model.
    """
    _, chunk = conn.fetch(
        num,
        "(BODY.PEEK[HEADER.FIELDS (FROM SUBJECT DATE MESSAGE-ID)] "
        "BODY.PEEK[1]<0.4000>)",
    )
    headers, body = "", ""
    for part in chunk:
        if not isinstance(part, tuple):
            continue
        text = part[1].decode("utf-8", "replace")
        if ":" in text.split("\n", 1)[0] and "Subject:" in text or "From:" in text:
            headers += text
        else:
            body += text

    parsed = email.message_from_string(headers)
    message_id = (parsed.get("Message-ID") or f"imap-{num.decode()}").strip()
    when = parsed.get("Date")
    try:
        when = email.utils.parsedate_to_datetime(when).date().isoformat()
    except Exception:                            # noqa: BLE001 - malformed Date header
        when = ""

    return {
        "id": message_id,
        "from": _decode(parsed.get("From")),
        "subject": _decode(parsed.get("Subject")) or "(no subject)",
        "date": when,
        "snippet": _strip_html(_decode_body(body))[:600],
    }


def fetch(days=3, limit=MAX_MESSAGES):
    """Recent inbox messages as [{id, from, subject, date, snippet}].

    Noise-filtered: this feeds the paid commitment scan, so every message
    dropped here is one we don't pay to have read.
    """
    since = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%d-%b-%Y")
    conn = _connect()
    try:
        _, data = conn.search(None, f'(SINCE "{since}")')
        ids = data[0].split()[-limit:]
        messages = []
        for num in ids:
            msg = _message(conn, num)
            if msg and not _looks_like_noise(msg["from"], msg["subject"]):
                messages.append(msg)
        return messages
    finally:
        _release(conn)


def search(query, days=90, limit=60, deep=False, everywhere=False):
    """Keyword search over recent mail, newest first.

    Deliberately NOT noise-filtered, unlike `fetch`. The filter exists to keep
    marketing out of the commitment scan, but it drops senders like `updates@`
    that carry exactly what someone asking "when is my flight" wants. When a
    person names what they're looking for, trust the question over the filter.

    `limit` keeps the NEWEST matches, so it truncates from the wrong end for a
    question about an older booking: 26 United messages matched a 90-day search
    against a cap of 25, and the one dropped was the July confirmation being
    looked for. Hence 60, and `read()` for the message that matters.

    Matches SUBJECT and FROM by default. Body search is opt-in (`deep`) because
    IMAP matches raw substrings, not meaning: "united" appears in "United States"
    in the footer of nearly every commercial email, so a body search for an
    airline returns the newsletter and the postal digest ahead of the booking.
    Subject and sender are where the signal actually is.

    `everywhere` searches All Mail instead of the inbox, so archived mail is
    found too. This exists because the Claude Gmail connector is refused some
    messages outright (some ticket confirmations, for
    example) and leaves them out of its searches, so agents need a search
    that sees everything.
    """

    safe = query.replace('"', " ").strip()
    if not safe:
        return []
    since = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%d-%b-%Y")
    # IMAP OR is prefix notation, hence the nesting.
    match = f'(OR SUBJECT "{safe}" FROM "{safe}")'
    if deep:
        match = f'(OR {match} BODY "{safe}")'
    criteria = f'(SINCE "{since}" {match})'

    conn = _connect_everywhere() if everywhere else _connect()
    try:
        _, data = conn.search(None, criteria)
        ids = data[0].split()[-limit:]
        messages = []
        for num in reversed(ids):                # newest first
            msg = _message(conn, num)
            if msg:
                messages.append(msg)
        return messages
    finally:
        _release(conn)


def search_subjects(words, days=2):
    """All Mail messages from the last `days` whose subject contains ANY of
    `words`, oldest first, unfiltered. For the travel scan (travel.py), which
    narrows these further itself: one IMAP query instead of fetching the
    headers of every message in the window."""
    safe = [w.replace('"', " ").strip() for w in words if w.strip()]
    if not safe:
        return []
    since = (datetime.date.today() - datetime.timedelta(days=days)).strftime("%d-%b-%Y")
    # IMAP OR takes exactly two operands, so N words nest N-1 ORs deep.
    match = f'SUBJECT "{safe[-1]}"'
    for w in reversed(safe[:-1]):
        match = f'OR SUBJECT "{w}" {match}'
    conn = _connect_everywhere()
    try:
        _, data = conn.search(None, f'(SINCE "{since}" {match})')
        return [m for m in (_message(conn, num) for num in data[0].split()) if m]
    finally:
        _release(conn)


def read(message_id, max_chars=12000, everywhere=False):
    """The FULL text of one message, found by its Message-ID.

    Search exists to find candidates; this exists to read one. The snippet a
    search returns is the first 600 characters of the first body part, which for
    an airline confirmation is the MileagePlus letterhead and nothing else — the
    flight segments, times and airports live several KB further down. Without
    this, a booking email could be found and still be useless, which is exactly
    what happened with a July eTicket that was sitting in the inbox the whole
    time.

    Unlike the snippet path this walks the real MIME tree and lets the email
    library decode each part, so quoted-printable and base64 are handled
    properly rather than by inference. text/plain is preferred; HTML is stripped
    only when there is no plain alternative.
    """
    # Normalise the id before it reaches IMAP. The model sometimes hands this
    # back HTML-escaped (&lt;abc@host&gt;) after reading it out of a search
    # result, and a Message-ID search for that matches nothing -- the read
    # fails, the agent assumes the email is wrong, and it goes back to
    # searching. Cheap to accept every reasonable spelling instead.
    import html
    safe = html.unescape(str(message_id)).replace('"', "").strip()
    safe = safe.strip("<>").strip()
    if not safe:
        return None

    conn = _connect_everywhere() if everywhere else _connect()
    try:
        _, data = conn.search(None, f'(HEADER Message-ID "{safe}")')
        ids = data[0].split()
        if not ids:
            return None
        _, chunk = conn.fetch(ids[-1], "(RFC822)")
        raw = next((part[1] for part in chunk if isinstance(part, tuple)), None)
        if not raw:
            return None

        msg = email.message_from_bytes(raw)
        plain, html = [], []
        for part in msg.walk():
            if part.get_content_maintype() == "multipart":
                continue
            if part.get_filename():                  # skip attachments
                continue
            ctype = part.get_content_type()
            if ctype not in ("text/plain", "text/html"):
                continue
            payload = part.get_payload(decode=True)  # decodes QP/base64 for us
            if not payload:
                continue
            charset = part.get_content_charset() or "utf-8"
            try:
                text = payload.decode(charset, "replace")
            except LookupError:                      # bogus charset label
                text = payload.decode("utf-8", "replace")
            (plain if ctype == "text/plain" else html).append(text)

        body = "\n".join(plain) if plain else _strip_html("\n".join(html))
        body = re.sub(r"\n{3,}", "\n\n", body).strip()
        return {
            "id": f"<{safe}>",
            "from": _decode(msg.get("From")),
            "to": _decode(msg.get("To")),
            "subject": _decode(msg.get("Subject")) or "(no subject)",
            "date": msg.get("Date") or "",
            "body": body[:max_chars],
            "truncated": len(body) > max_chars,
        }
    finally:
        _release(conn)


def scan(conn_db, days=3, dry_run=False):
    """Fetch → skip reviewed → cheap triage → extract → write suggestions.

    Two passes over the SAME fetched messages, because email carries news in
    both directions: some of it means you have picked up an obligation, and
    some of it means you have discharged one. One IMAP fetch, two questions.

    Neither pass writes to the task list. Both produce suggestions he answers.
    """
    import ai
    import db
    import triage

    messages = fetch(days=days)
    seen = db.seen_refs(conn_db)
    fresh = [m for m in messages if m["id"] not in seen]
    print(f"[email] {len(messages)} messages, {len(fresh)} not yet reviewed")

    completions = _scan_completions(conn_db, messages, fresh, dry_run=dry_run)

    if not fresh:
        return completions

    today = db.today()
    rejected = db.dismissed_examples(conn_db)
    accepted = db.accepted_examples(conn_db)
    existing = db.open_titles(conn_db)

    candidates = fresh
    scores = {}
    if triage.available():
        try:
            candidates, scores = triage.select(
                fresh, today, rejected=rejected, accepted=accepted, existing=existing)
            print(f"[email] Jev kept {len(candidates)}/{len(fresh)} for extraction "
                  f"(threshold {triage.THRESHOLD:.2f})")
        except Exception as exc:                # noqa: BLE001 - safe cheap-model fallback
            print(f"[email] Jev unavailable ({type(exc).__name__}: {exc}); "
                  "sending fresh mail to the email model")

    found = []
    if candidates:
        found = ai.find_commitments(
            candidates, today,
            rejected=rejected,
            accepted=accepted,
            existing=existing,
        )
    by_id = {m["id"]: m for m in fresh}
    written = []

    for item in found:
        source = by_id.get(item.get("ref"))
        if not source:
            # The model echoed an id we didn't send. Dropping it is correct —
            # a suggestion with no traceable source can't be judged.
            continue
        desc = f"{source['from']} · {source['date']}"
        if dry_run:
            print(f"  · {item['title']}  [{item.get('area')}] "
                  f"{item.get('due_date') or 'no date'}\n      from {desc}"
                  f"\n      why: {item.get('rationale')}")
            continue
        made = db.add_suggestion(
            conn_db,
            title=item["title"],
            source="email",
            source_ref=item["ref"],
            area=item.get("area"),
            due_date=item.get("due_date"),
            source_desc=desc,
            rationale=item.get("rationale"),
            notes=f"Subject: {source['subject']}",
        )
        if made:
            written.append(item["title"])

    # This was the missing half of idempotency: messages that produced no
    # suggestion must be remembered too. Do it only after provider calls and
    # database writes succeed, so a real failure remains retryable.
    suggested_refs = {item.get("ref") for item in found if item.get("ref") in by_id}
    candidate_refs = {mail["id"] for mail in candidates}
    outcomes = {}
    for mail in fresh:
        ref = mail["id"]
        if ref in suggested_refs:
            outcomes[ref] = "suggested"
        elif scores and ref not in candidate_refs:
            outcomes[ref] = "triage_rejected"
        else:
            outcomes[ref] = "model_rejected"
    if not dry_run:
        db.mark_email_reviews(conn_db, outcomes)

    if written:
        db.write_log(conn_db, "email", f"{len(written)} suggested: " + "; ".join(written))
    print(f"[email] {len(written)} new suggestion(s)")
    return written + completions


def _scan_completions(conn_db, messages, fresh, dry_run=False):
    """Ask which open tasks these emails prove are already finished.

    Proposes only. See the argument in ai.find_completions: a wrong tick-off
    hides work he still owes and he never learns it happened, so the answer is
    always a question in the Inbox rather than a write.

    The question is about a PAIR -- this email, that task. Only pairs with a
    changed side need another judgment:

      new mail × every open task
      old mail × newly-created open tasks

    The overlap (new mail × new tasks) is in the first group, so it is never
    paid for twice. This preserves the case where an old receipt proves a task
    created afterwards is done without resending the whole mailbox merely
    because one newsletter arrived.
    """
    import ai
    import db

    open_tasks = db.list_tasks(conn_db, status="open", include_parents=True)
    if not messages or not open_tasks:
        return []

    # One side must be new since the last time this asked: either mail arrived,
    # or a task did. Nothing new on either side means the answer cannot have
    # changed, so there is nothing to pay for.
    #
    # Tasks are tracked by highest id rather than by created_at, because
    # created_at is second-resolution: a task added in the same second as a
    # scan compares equal, not greater, and would be skipped until the next new
    # mail happened along. Ids are monotonic and exact.
    high_water = db.get_kv(conn_db, "completions_scanned_task_id")
    new_tasks = [t for t in open_tasks if high_water is None
                 or t["id"] > int(high_water)]
    if high_water is not None and not fresh and not new_tasks:
        print("[email] no new mail and no new tasks -- skipping the completion pass")
        return []

    fresh_ids = {mail["id"] for mail in fresh}
    old_messages = [mail for mail in messages if mail["id"] not in fresh_ids]
    work = []
    if fresh:
        work.append(("new mail", fresh, open_tasks))
    if old_messages and new_tasks:
        work.append(("new tasks", old_messages, new_tasks))

    rejected = db.dismissed_examples(conn_db, kind="done")
    found = []
    for label, mail_batch, task_batch in work:
        print(f"[email] completion pass ({label}): "
              f"{len(mail_batch)} mail × {len(task_batch)} tasks")
        found.extend(ai.find_completions(
            mail_batch,
            [{"id": t["id"], "title": t["title"], "area": t["area"],
              "due_date": t["due_date"]} for t in task_batch],
            db.today(),
            rejected=rejected,
        ))
    by_id = {m["id"]: m for m in messages}
    by_task = {t["id"]: t for t in open_tasks}
    written = []

    for item in found:
        source = by_id.get(item.get("ref"))
        task = by_task.get(item.get("task_id"))
        # The model was given the ids; anything else it names is a mistake, and
        # a proposal to tick off a task nobody can trace is not judgeable.
        if not source or not task:
            continue
        desc = f"{source['from']} · {source['date']}"
        if dry_run:
            print(f"  ✓ looks done: #{task['id']} {task['title']}"
                  f"\n      from {desc}\n      why: {item.get('rationale')}")
            continue
        made = db.add_suggestion(
            conn_db,
            kind="done",
            completes_task_id=task["id"],
            title=task["title"],
            source="email",
            source_ref=item["ref"],
            source_desc=desc,
            rationale=item.get("rationale"),
            notes=f"Subject: {source['subject']}",
        )
        if made:
            written.append(f"done? {task['title']}")

    if not dry_run:
        db.set_kv(conn_db, "completions_scanned_task_id",
                  str(max(t["id"] for t in open_tasks)))
    if written:
        db.write_log(conn_db, "email", f"{len(written)} look done: " + "; ".join(written))
    print(f"[email] {len(written)} completion(s) to confirm")
    return written


def main():
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--days", type=int, default=3)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    import db
    conn = db.init()
    try:
        scan(conn, days=args.days, dry_run=args.dry_run)
    except RuntimeError as exc:
        print(f"[email] {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
