"""Read-only mirror of the iCloud calendar, over CalDAV. No dependencies.

Same approach TeeBooker already uses to WRITE tee times (src/calendar.js) —
principal → calendar-home-set → list collections → query — but here we only ever
read. Auth is an Apple app-specific password from appleid.apple.com.

Two things that make this simpler than it looks:

  * We ask the server to EXPAND recurring events (`<C:expand>`), so a weekly
    standup arrives as N dated instances and we never implement RRULE.
  * We only ever look ~30 days ahead, so the whole mirror is a few dozen rows
    and can be replaced wholesale on each sync.
"""
import base64
import datetime
import os
import re
import urllib.error
import urllib.request

ICLOUD_ROOT = "https://caldav.icloud.com/"
TIMEOUT = 30

# Calendars to ignore entirely, lowercased substrings. Birthdays especially:
# hundreds of all-day events that would drown the actual day.
SKIP_DEFAULT = "birthdays,siri suggestions,holidays"


def _creds():
    user = os.environ.get("ICLOUD_APPLE_ID")
    password = os.environ.get("ICLOUD_APP_PASSWORD")
    if not user or not password:
        raise RuntimeError(
            "ICLOUD_APPLE_ID / ICLOUD_APP_PASSWORD not set — calendar sync is off."
        )
    return user, password


def _request(url, method, body=None, depth="0", content_type="application/xml; charset=utf-8"):
    user, password = _creds()
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    req = urllib.request.Request(url, method=method,
                                 data=body.encode("utf-8") if body else None)
    req.add_header("Authorization", f"Basic {token}")
    req.add_header("Depth", depth)
    req.add_header("Content-Type", content_type)
    req.add_header("User-Agent", "life-admin/1.0")
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
        return resp.read().decode("utf-8", "replace")


def _tag(xml, name):
    """Namespace-prefix-agnostic single-tag read. iCloud's prefixes are not
    stable across responses, so matching on the local name is the robust move."""
    m = re.search(rf"<(?:\w+:)?{name}[^>]*>(.*?)</(?:\w+:)?{name}>", xml, re.S | re.I)
    return m.group(1).strip() if m else None


def _all_responses(xml):
    return re.findall(r"<(?:\w+:)?response[^>]*>(.*?)</(?:\w+:)?response>", xml, re.S | re.I)


def _abs_url(href):
    if href.startswith("http"):
        return href
    return "https://caldav.icloud.com" + href


def discover_calendars():
    """Returns [(display_name, collection_url)] for every calendar collection."""
    xml = _request(
        ICLOUD_ROOT, "PROPFIND",
        '<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-principal/></d:prop></d:propfind>',
    )
    principal_block = _tag(xml, "current-user-principal")
    principal = _abs_url(_tag(principal_block or "", "href"))

    xml = _request(
        principal, "PROPFIND",
        '<d:propfind xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        "<d:prop><c:calendar-home-set/></d:prop></d:propfind>",
    )
    home_block = _tag(xml, "calendar-home-set")
    home = _abs_url(_tag(home_block or "", "href"))

    xml = _request(
        home, "PROPFIND",
        '<d:propfind xmlns:d="DAV:"><d:prop>'
        "<d:displayname/><d:resourcetype/></d:prop></d:propfind>",
        depth="1",
    )

    calendars = []
    for block in _all_responses(xml):
        # resourcetype must actually contain <calendar/>; the home itself and
        # inbox/outbox collections come back in the same listing. iCloud
        # writes it <calendar xmlns="urn:ietf:params:xml:ns:caldav"/>, with an
        # attribute, which the old pattern (no attributes allowed) never
        # matched: until 2026-10-19 this returned no calendars at all and the
        # app quietly lived on the published feed alone.
        if not re.search(r"<(?:\w+:)?calendar(?:\s[^>]*)?/?>", block, re.I):
            continue
        name = _tag(block, "displayname") or ""
        href = _tag(block, "href")
        if href:
            calendars.append((name, _abs_url(href)))
    return calendars


def _query_events(collection_url, start, end):
    """CalDAV REPORT with server-side recurrence expansion."""
    fmt = "%Y%m%dT%H%M%SZ"
    body = (
        '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        "<d:prop><c:calendar-data>"
        f'<c:expand start="{start.strftime(fmt)}" end="{end.strftime(fmt)}"/>'
        "</c:calendar-data></d:prop>"
        "<c:filter><c:comp-filter name=\"VCALENDAR\">"
        "<c:comp-filter name=\"VEVENT\">"
        f'<c:time-range start="{start.strftime(fmt)}" end="{end.strftime(fmt)}"/>'
        "</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>"
    )
    return _request(collection_url, "REPORT", body, depth="1")


def _unfold(ics):
    """ICS folds long lines with a leading space or tab on the continuation."""
    return re.sub(r"\r?\n[ \t]", "", ics)


def _parse_dt(value, params):
    """Returns (iso_string, is_all_day).

    All-day events are kept as bare dates on purpose — an all-day event has no
    time, and inventing midnight makes it sort among real appointments."""
    value = value.strip()
    if "VALUE=DATE" in params or re.fullmatch(r"\d{8}", value):
        d = datetime.datetime.strptime(value[:8], "%Y%m%d").date()
        return d.isoformat(), True
    if value.endswith("Z"):
        utc = datetime.datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=datetime.timezone.utc)
        return utc.astimezone().replace(tzinfo=None).isoformat(timespec="minutes"), False
    # Floating or TZID-qualified local time. iCloud sends the wall-clock time we
    # want to display, so we take it at face value rather than pulling in a tz db.
    naive = datetime.datetime.strptime(value[:15], "%Y%m%dT%H%M%S")
    return naive.isoformat(timespec="minutes"), False


def _parse_vevents(ics, calendar_name):
    events = []
    for block in re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", _unfold(ics), re.S):
        fields = {}
        for line in block.strip().splitlines():
            if ":" not in line:
                continue
            head, _, value = line.partition(":")
            name, _, params = head.partition(";")
            fields.setdefault(name.upper(), []).append((params, value))

        def first(name):
            got = fields.get(name)
            return got[0] if got else None

        dtstart = first("DTSTART")
        if not dtstart:
            continue
        # Cancelled instances of a recurring series still come back; skip them.
        status = first("STATUS")
        if status and status[1].strip().upper() == "CANCELLED":
            continue

        starts_at, all_day = _parse_dt(dtstart[1], dtstart[0])
        dtend = first("DTEND")
        ends_at = _parse_dt(dtend[1], dtend[0])[0] if dtend else None

        uid = (first("UID") or ("", ""))[1].strip()
        # ICS escapes commas/semicolons/newlines in TEXT values; ics.unescape
        # turns a literal backslash-n back into a real line break.
        import ics as _ics
        events.append({
            # An expanded series repeats one UID across instances, so the start
            # has to be part of the key or every weekly meeting collapses to one.
            "uid": f"{uid}@{starts_at}",
            "calendar": calendar_name,
            "title": _ics.unescape((first("SUMMARY") or ("", "(untitled)"))[1].strip()),
            "starts_at": starts_at,
            "ends_at": ends_at,
            "all_day": all_day,
            "location": _ics.unescape((first("LOCATION") or ("", None))[1]),
            # For social.py, which keys on the real UID so an event that
            # moves is a change, not a delete and a new event. Instances of a
            # repeating series carry RECURRENCE-ID once expanded.
            "base_uid": uid,
            "repeats": first("RECURRENCE-ID") is not None or first("RRULE") is not None,
        })
    return events


def fetch(days_ahead=30, days_back=1):
    """Every event in the window, across every calendar not skipped."""
    skip = [s.strip().lower() for s in
            os.environ.get("CALENDAR_SKIP", SKIP_DEFAULT).split(",") if s.strip()]
    only = [s.strip().lower() for s in
            os.environ.get("CALENDAR_ONLY", "").split(",") if s.strip()]

    now = datetime.datetime.now(datetime.timezone.utc)
    start = now - datetime.timedelta(days=days_back)
    end = now + datetime.timedelta(days=days_ahead)

    events = []
    for name, url in discover_calendars():
        lowered = name.lower()
        if only and not any(o in lowered for o in only):
            continue
        if any(s in lowered for s in skip):
            continue
        try:
            xml = _query_events(url, start, end)
        except urllib.error.HTTPError as exc:
            # One unreadable calendar (a subscribed feed, say) shouldn't cost you
            # the rest of the sync.
            print(f"  ! {name}: HTTP {exc.code}")
            continue
        for chunk in re.findall(r"<(?:\w+:)?calendar-data[^>]*>(.*?)</(?:\w+:)?calendar-data>",
                                xml, re.S | re.I):
            ics = (chunk.replace("&lt;", "<").replace("&gt;", ">")
                        .replace("&quot;", '"').replace("&amp;", "&"))
            events.extend(_parse_vevents(ics, name))

    # De-dupe on the composite uid; an event in two calendars is one event.
    unique = {e["uid"]: e for e in events}
    return sorted(unique.values(), key=lambda e: e["starts_at"])


def calendar_url(name, cache=None):
    """The CalDAV collection URL of one calendar by name (case-insensitive).
    `cache` is a dict-like (the app passes its kv store) so the three-request
    discovery doesn't run on every page view."""
    wanted = name.strip().lower()
    if cache is not None and cache.get(wanted):
        return cache[wanted]
    match = [url for n, url in discover_calendars() if n.strip().lower() == wanted]
    if not match:
        raise RuntimeError(f"No iCloud calendar called {name!r}.")
    if cache is not None:
        cache[wanted] = match[0]
    return match[0]


def fetch_calendar(name, days_ahead=180, days_back=1, url=None):
    """One calendar by name, ignoring CALENDAR_ONLY/SKIP, for the Social and
    Calendar tabs. Each event also carries `href` and `etag`, its address on
    the server and version, which editing and deleting it need. Raises if the
    calendar isn't there, rather than returning nothing and letting every
    event look deleted."""
    import html
    url = url or calendar_url(name)
    now = datetime.datetime.now(datetime.timezone.utc)
    fmt = "%Y%m%dT%H%M%SZ"
    start = (now - datetime.timedelta(days=days_back)).strftime(fmt)
    end = (now + datetime.timedelta(days=days_ahead)).strftime(fmt)
    body = (
        '<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">'
        f'<d:prop><d:getetag/><c:calendar-data><c:expand start="{start}" end="{end}"/>'
        "</c:calendar-data></d:prop>"
        '<c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT">'
        f'<c:time-range start="{start}" end="{end}"/>'
        "</c:comp-filter></c:comp-filter></c:filter></c:calendar-query>"
    )
    xml = _request(url, "REPORT", body, depth="1")
    events = []
    for block in _all_responses(xml):
        data = _tag(block, "calendar-data")
        if not data:
            continue
        href, etag = _tag(block, "href"), html.unescape(_tag(block, "getetag") or "")
        for e in _parse_vevents(html.unescape(data), name):
            e.update(href=_abs_url(href) if href else None, etag=etag or None)
            events.append(e)
    return sorted({e["uid"]: e for e in events}.values(), key=lambda e: e["starts_at"])


# ---------------------------------------------------------------- writing
#
# Added 2026-10-19 for the Calendar tab: the app, `cos cal-*` and the Telegram
# bot add, move and delete events on the shared calendar. Times go up in UTC,
# as TeeBooker's do, so no VTIMEZONE block is needed; iPhones show them in
# local time. An edit fetches the event fresh and changes only the lines it
# means to (title, times, place), so alarms, notes and invitees someone set on
# a phone survive; and it sends If-Match, so an edit made on a phone in the
# meantime is refused (CalendarConflict) instead of silently overwritten.

LOCAL_TZ = os.environ.get("LIFE_TZ", "America/Los_Angeles")


class CalendarConflict(RuntimeError):
    pass


def _send(url, method, body=None, headers=None):
    """(status, headers, text). HTTP errors are returned, not raised, except
    412 (the event changed since it was read), which is a CalendarConflict."""
    user, password = _creds()
    token = base64.b64encode(f"{user}:{password}".encode()).decode()
    req = urllib.request.Request(url, method=method,
                                 data=body.encode("utf-8") if body else None)
    req.add_header("Authorization", f"Basic {token}")
    req.add_header("User-Agent", "life-admin/1.0")
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
            return resp.status, dict(resp.headers), resp.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        if exc.code == 412:
            raise CalendarConflict(
                "That event was changed on someone's phone since the app last read "
                "it. Refresh and try again.") from exc
        return exc.code, dict(exc.headers or {}), exc.read().decode("utf-8", "replace")


def _esc(text):
    return (text.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
                .replace("\r\n", "\\n").replace("\n", "\\n"))


def _fold(line):
    """RFC 5545: lines over 75 octets continue on the next with a space."""
    raw = line.encode("utf-8")
    if len(raw) <= 75:
        return line
    out, chunk = [], b""
    for ch in line:
        b = ch.encode("utf-8")
        if len(chunk) + len(b) > (75 if not out else 74):
            out.append(chunk.decode("utf-8"))
            chunk = b""
        chunk += b
    out.append(chunk.decode("utf-8"))
    return "\r\n ".join(out)


def _aware(date, time, tz=None):
    import zoneinfo
    return datetime.datetime.combine(datetime.date.fromisoformat(date),
                                     datetime.time.fromisoformat(time),
                                     zoneinfo.ZoneInfo(tz or LOCAL_TZ))


def _utc(date, time, tz=None):
    return _aware(date, time, tz).astimezone(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def time_lines(start_date, start_time=None, end_date=None, end_time=None,
               start_tz=None, end_tz=None):
    """DTSTART/DTEND lines. No start time: an all-day event (DTEND is the day
    after the last day). A start time and no end: one hour. start_tz/end_tz
    are for a flight, which leaves in one time zone and lands in another
    (times are as printed on the ticket); otherwise both are LOCAL_TZ."""
    end_date = end_date or start_date
    if not start_time:
        last = max(datetime.date.fromisoformat(end_date),
                   datetime.date.fromisoformat(start_date))
        after = (last + datetime.timedelta(days=1)).strftime("%Y%m%d")
        return [f"DTSTART;VALUE=DATE:{start_date.replace('-', '')}",
                f"DTEND;VALUE=DATE:{after}"]
    if not end_time:
        start = datetime.datetime.fromisoformat(f"{start_date}T{start_time}")
        later = start + datetime.timedelta(hours=1)
        end_date, end_time = later.date().isoformat(), later.strftime("%H:%M")
    if _aware(end_date, end_time, end_tz) <= _aware(start_date, start_time, start_tz):
        end_date = (datetime.date.fromisoformat(start_date)
                    + datetime.timedelta(days=1)).isoformat()   # ends after midnight
    return [f"DTSTART:{_utc(start_date, start_time, start_tz)}",
            f"DTEND:{_utc(end_date, end_time, end_tz)}"]


def _stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def create_event(collection_url, title, start_date, start_time=None, end_date=None,
                 end_time=None, place=None, notes=None, uid=None, start_tz=None,
                 end_tz=None):
    """Put a new event on the calendar. Returns (uid, href, etag). `uid` lets
    the caller name it (a flight is trip-item-<id>@life-admin), so it can be
    found again without remembering anything."""
    import uuid
    uid = uid or f"{uuid.uuid4()}@life-admin"
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//life-admin//Chief of Staff//EN",
             "BEGIN:VEVENT", f"UID:{uid}", f"DTSTAMP:{_stamp()}", f"CREATED:{_stamp()}",
             *time_lines(start_date, start_time, end_date, end_time, start_tz, end_tz),
             f"SUMMARY:{_esc(title)}"]
    if place:
        lines.append(f"LOCATION:{_esc(place)}")
    if notes:
        lines.append(f"DESCRIPTION:{_esc(notes)}")
    lines += ["END:VEVENT", "END:VCALENDAR"]
    href = collection_url.rstrip("/") + f"/{uid}.ics"
    status, headers, text = _send(href, "PUT", "\r\n".join(map(_fold, lines)) + "\r\n",
                                  {"Content-Type": "text/calendar; charset=utf-8",
                                   "If-None-Match": "*"})
    if status not in (200, 201, 204):
        raise RuntimeError(f"iCloud refused the new event (HTTP {status}): {text[:200]}")
    return uid, href, headers.get("ETag") or headers.get("Etag")


_REPLACED = {"title": ("SUMMARY",), "place": ("LOCATION",),
             "when": ("DTSTART", "DTEND", "DURATION"), "notes": ("DESCRIPTION",)}


def update_event(href, title=None, place=None, when=None, notes=None):
    """Change an event in place. `when` is a dict for time_lines(). place=""
    clears the location. Returns the new etag. Refuses a repeating event:
    changing one instance of a series means writing an exception, which the
    Calendar app does better."""
    status, headers, text = _send(href, "GET")
    if status != 200:
        raise RuntimeError(f"Couldn't read that event from iCloud (HTTP {status}).")
    etag = headers.get("ETag") or headers.get("Etag")
    ics = _unfold(text).replace("\r\n", "\n")
    if ics.count("BEGIN:VEVENT") != 1 or re.search(r"^RRULE[:;]", ics, re.M):
        raise RuntimeError("That's a repeating event; change it in the Calendar app.")
    drop = set()
    new = []
    if title is not None:
        drop |= set(_REPLACED["title"])
        new.append(f"SUMMARY:{_esc(title)}")
    if place is not None:
        drop |= set(_REPLACED["place"])
        if place:
            new.append(f"LOCATION:{_esc(place)}")
    if when is not None:
        drop |= set(_REPLACED["when"])
        new += time_lines(**when)
    if notes is not None:
        drop |= set(_REPLACED["notes"])
        if notes:
            new.append(f"DESCRIPTION:{_esc(notes)}")
    head, _, rest = ics.partition("BEGIN:VEVENT\n")
    body, _, tail = rest.partition("END:VEVENT")
    # Only the event's own lines change. Nested blocks (VALARM: an alert set
    # on a phone) have lines of their own, kept untouched and kept last, since
    # the event's properties must come before its sub-components.
    kept, nested, depth, sequence = [], [], 0, 0
    for line in body.splitlines():
        name = re.split(r"[;:]", line, maxsplit=1)[0].upper()
        if name == "BEGIN":
            depth += 1
        if depth:
            nested.append(line)
            depth -= name == "END"
            continue
        if name == "SEQUENCE":
            sequence = int(re.sub(r"\D", "", line.split(":", 1)[1]) or 0)
            continue
        if name in drop or name in ("DTSTAMP", "LAST-MODIFIED") or not line.strip():
            continue
        kept.append(line)
    kept += new + [f"SEQUENCE:{sequence + 1}", f"DTSTAMP:{_stamp()}",
                   f"LAST-MODIFIED:{_stamp()}"] + nested
    out = head + "BEGIN:VEVENT\n" + "\n".join(kept) + "\nEND:VEVENT" + tail
    out = "\r\n".join(_fold(l) for l in out.strip().split("\n")) + "\r\n"
    status, headers, text = _send(href, "PUT", out,
                                  {"Content-Type": "text/calendar; charset=utf-8",
                                   **({"If-Match": etag} if etag else {})})
    if status not in (200, 201, 204):
        raise RuntimeError(f"iCloud refused the change (HTTP {status}): {text[:200]}")
    return headers.get("ETag") or headers.get("Etag")


def delete_event(href, etag=None):
    """Remove an event. Already gone counts as done."""
    status, _, text = _send(href, "DELETE", headers={"If-Match": etag} if etag else None)
    if status not in (200, 204, 404):
        raise RuntimeError(f"iCloud refused the delete (HTTP {status}): {text[:200]}")


def fetch_feeds(days_ahead=30, days_back=1):
    """Published .ics share links from CALENDAR_ICS_URLS.

    Complementary to the CalDAV path, not a replacement: a published feed needs
    no password but covers exactly one calendar, so each calendar you want has
    to be published and listed here. CalDAV needs an app password but reads
    every calendar at once."""
    import ics

    urls = [u.strip() for u in
            os.environ.get("CALENDAR_ICS_URLS", "").split(",") if u.strip()]
    events = []
    for url in urls:
        try:
            events.extend(ics.fetch(url, days_ahead=days_ahead, days_back=days_back))
        except Exception as exc:                 # noqa: BLE001
            # One dead feed must not cost you the others, or the CalDAV events.
            print(f"  ! feed failed ({url[:48]}…): {exc}")
    return events


def sync(conn, days_ahead=30):
    """Both sources, merged. Either can be absent."""
    import db as _db

    events = fetch_feeds(days_ahead=days_ahead)
    feed_count = len(events)

    caldav_count = 0
    if os.environ.get("ICLOUD_APP_PASSWORD"):
        try:
            # A calendar already read from its published feed is skipped
            # here, or each of its events would show twice: the two sources
            # don't always agree on the start string the key is built from.
            fed = {e["calendar"] for e in events}
            caldav = [e for e in fetch(days_ahead=days_ahead) if e["calendar"] not in fed]
            caldav_count = len(caldav)
            events.extend(caldav)
        except Exception as exc:                 # noqa: BLE001
            print(f"  ! CalDAV failed: {exc}")

    if not events and not feed_count and not caldav_count:
        raise RuntimeError(
            "No calendar configured — set CALENDAR_ICS_URLS (a published share "
            "link) or ICLOUD_APP_PASSWORD (CalDAV, reads every calendar)."
        )

    unique = {e["uid"]: e for e in events}
    merged = sorted(unique.values(), key=lambda e: e["starts_at"])
    _db.replace_events(conn, merged)
    _db.write_log(conn, "calendar",
                  f"{len(merged)} events ({feed_count} from feeds, "
                  f"{caldav_count} from CalDAV)")
    return merged


if __name__ == "__main__":
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))
    print("Calendars found:")
    for name, url in discover_calendars():
        print(f"  · {name}")
    found = fetch()
    print(f"\n{len(found)} events in the next 30 days:")
    for e in found[:40]:
        when = e["starts_at"].replace("T", " ")
        print(f"  {when:16} {e['title']}  [{e['calendar']}]")
