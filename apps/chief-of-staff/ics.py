"""Read published .ics calendar feeds (webcal:// share links).

The CalDAV path in cal.py asks iCloud to expand recurring events server-side.
A published feed can't do that — it hands over the raw VEVENTs and leaves RRULE
expansion to the client. So that's what this module is: a small, deliberately
bounded RRULE expander plus an ICS parser.

Two traps this file exists to avoid:

  * **VTIMEZONE blocks contain RRULEs too** — daylight-saving transition rules
    like FREQ=YEARLY;BYMONTH=4;BYDAY=-1SU dating back to 1883. In the real feed
    this was written against, 31 of the 36 RRULEs were these. Only VEVENT bodies
    are ever parsed here, so they can't be mistaken for events.
  * **RECURRENCE-ID overrides.** A VEVENT carrying RECURRENCE-ID replaces one
    instance of the series sharing its UID (a moved or edited occurrence). The
    master's expansion must skip that date or you get the event twice, once at
    the old time and once at the new.
"""
import datetime
import re
import urllib.request

TIMEOUT = 30
MAX_ITER = 2000          # hard stop; a malformed rule must not spin forever

WEEKDAYS = {"MO": 0, "TU": 1, "WE": 2, "TH": 3, "FR": 4, "SA": 5, "SU": 6}


# ------------------------------------------------------------------ parsing

def unfold(text):
    """ICS folds long lines with a leading space/tab on the continuation."""
    return re.sub(r"\r?\n[ \t]", "", text)


def _properties(block):
    """Body text -> {NAME: [(params, value), ...]}."""
    fields = {}
    for line in block.strip().splitlines():
        if ":" not in line:
            continue
        head, _, value = line.partition(":")
        name, _, params = head.partition(";")
        fields.setdefault(name.upper().strip(), []).append((params, value))
    return fields


def _first(fields, name):
    got = fields.get(name)
    return got[0] if got else None


def unescape(value):
    """ICS TEXT values escape commas, semicolons and newlines. Without this a
    multi-line address arrives with a literal backslash-n in the middle of it."""
    if not value:
        return value
    out, i = [], 0
    while i < len(value):
        char = value[i]
        if char == "\\" and i + 1 < len(value):
            nxt = value[i + 1]
            out.append({"n": "\n", "N": "\n", ",": ",", ";": ";", "\\": "\\"}.get(nxt, nxt))
            i += 2
        else:
            out.append(char)
            i += 1
    return "".join(out)


def parse_dt(value, params=""):
    """-> (datetime|date, is_all_day). Dates stay dates; a date has no time, and
    inventing midnight would sort all-day events among real appointments."""
    value = value.strip()
    if "VALUE=DATE" in params or re.fullmatch(r"\d{8}", value):
        return datetime.datetime.strptime(value[:8], "%Y%m%d").date(), True
    if value.endswith("Z"):
        utc = datetime.datetime.strptime(value, "%Y%m%dT%H%M%SZ").replace(
            tzinfo=datetime.timezone.utc)
        return utc.astimezone().replace(tzinfo=None), False
    # Floating or TZID-qualified. iCloud sends the wall-clock time we want to
    # display, so take it at face value rather than pulling in a tz database.
    return datetime.datetime.strptime(value[:15], "%Y%m%dT%H%M%S"), False


def _as_date(value):
    return value if isinstance(value, datetime.date) and not isinstance(
        value, datetime.datetime) else value.date()


# -------------------------------------------------------------- rrule logic

def parse_rrule(value):
    rule = {}
    for part in value.split(";"):
        key, _, val = part.partition("=")
        rule[key.upper().strip()] = val.strip()
    return rule


def _nth_weekday(year, month, weekday, ordinal):
    """ordinal 1 = first such weekday of the month, -1 = last."""
    if ordinal > 0:
        first = datetime.date(year, month, 1)
        offset = (weekday - first.weekday()) % 7
        day = 1 + offset + (ordinal - 1) * 7
        try:
            return datetime.date(year, month, day)
        except ValueError:
            return None
    last_day = (datetime.date(year + (month == 12), (month % 12) + 1, 1)
                - datetime.timedelta(days=1))
    offset = (last_day.weekday() - weekday) % 7
    day = last_day.day - offset + (ordinal + 1) * 7
    if day < 1:
        return None
    return datetime.date(year, month, day)


def _add_months(date, count):
    month = date.month - 1 + count
    year = date.year + month // 12
    month = month % 12 + 1
    # Clamp: the 31st of a 30-day month is the 30th, not a skipped occurrence.
    import calendar
    day = min(date.day, calendar.monthrange(year, month)[1])
    return datetime.date(year, month, day)


def expand(start, rule, window_start, window_end, exdates=()):
    """Occurrence START DATES of one recurring event, clipped to the window.

    COUNT is counted from the series start (not the window), so iteration begins
    at DTSTART — but stops as soon as it passes window_end."""
    freq = rule.get("FREQ", "").upper()
    interval = max(1, int(rule.get("INTERVAL", 1) or 1))
    count = int(rule["COUNT"]) if rule.get("COUNT") else None
    until = None
    if rule.get("UNTIL"):
        until = _as_date(parse_dt(rule["UNTIL"])[0])

    bydays = []
    for token in filter(None, rule.get("BYDAY", "").split(",")):
        match = re.fullmatch(r"([+-]?\d+)?([A-Z]{2})", token.strip())
        if match and match.group(2) in WEEKDAYS:
            bydays.append((int(match.group(1)) if match.group(1) else 0,
                           WEEKDAYS[match.group(2)]))
    bymonth = [int(m) for m in filter(None, rule.get("BYMONTH", "").split(","))]
    bymonthday = [int(d) for d in filter(None, rule.get("BYMONTHDAY", "").split(","))]

    origin = _as_date(start)
    results, emitted, cursor = [], 0, origin

    for _ in range(MAX_ITER):
        if cursor > window_end and freq:
            break

        candidates = []
        if freq == "DAILY":
            candidates = [cursor]
        elif freq == "WEEKLY":
            if bydays:
                monday = cursor - datetime.timedelta(days=cursor.weekday())
                candidates = [monday + datetime.timedelta(days=wd) for _, wd in bydays]
            else:
                candidates = [cursor]
        elif freq == "MONTHLY":
            if bydays:
                candidates = [d for ordinal, wd in bydays
                              for d in [_nth_weekday(cursor.year, cursor.month, wd,
                                                     ordinal or 1)] if d]
            elif bymonthday:
                for day in bymonthday:
                    try:
                        candidates.append(datetime.date(cursor.year, cursor.month, day))
                    except ValueError:
                        pass
            else:
                candidates = [cursor]
        elif freq == "YEARLY":
            months = bymonth or [origin.month]
            for month in months:
                if bydays:
                    candidates += [d for ordinal, wd in bydays
                                   for d in [_nth_weekday(cursor.year, month, wd,
                                                          ordinal or 1)] if d]
                else:
                    day = bymonthday[0] if bymonthday else origin.day
                    try:
                        candidates.append(datetime.date(cursor.year, month, day))
                    except ValueError:
                        pass
        else:
            break

        for candidate in sorted(candidates):
            if candidate < origin:
                continue
            if until and candidate > until:
                return results
            if count is not None and emitted >= count:
                return results
            emitted += 1
            if candidate in exdates:
                continue
            if window_start <= candidate <= window_end:
                results.append(candidate)

        if freq == "DAILY":
            cursor += datetime.timedelta(days=interval)
        elif freq == "WEEKLY":
            cursor += datetime.timedelta(weeks=interval)
        elif freq == "MONTHLY":
            cursor = _add_months(cursor, interval)
        elif freq == "YEARLY":
            try:
                cursor = cursor.replace(year=cursor.year + interval)
            except ValueError:                     # 29 Feb on a non-leap year
                cursor = cursor.replace(year=cursor.year + interval, day=28)

    return results


# ---------------------------------------------------------------- the feed

def fetch(url, calendar_name=None, days_ahead=30, days_back=1, today=None):
    """A published .ics feed -> the same event dicts cal.py produces."""
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]

    request = urllib.request.Request(url, headers={"User-Agent": "life-admin/1.0"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
        raw = response.read().decode("utf-8", "replace")

    return parse(raw, calendar_name=calendar_name, days_ahead=days_ahead,
                 days_back=days_back, today=today)


def parse(raw, calendar_name=None, days_ahead=30, days_back=1, today=None):
    text = unfold(raw)
    today = today or datetime.date.today()
    window_start = today - datetime.timedelta(days=days_back)
    window_end = today + datetime.timedelta(days=days_ahead)

    if not calendar_name:
        found = re.search(r"^X-WR-CALNAME:(.*)$", text, re.M)
        calendar_name = found.group(1).strip() if found else "Calendar"

    blocks = re.findall(r"BEGIN:VEVENT(.*?)END:VEVENT", text, re.S)

    # Pass 1: index the RECURRENCE-ID overrides by (uid, original date).
    overrides = {}
    for block in blocks:
        fields = _properties(block)
        rid = _first(fields, "RECURRENCE-ID")
        uid = _first(fields, "UID")
        if rid and uid:
            overrides[(uid[1].strip(), _as_date(parse_dt(rid[1], rid[0])[0]))] = True

    events = []
    for block in blocks:
        fields = _properties(block)
        status = _first(fields, "STATUS")
        if status and status[1].strip().upper() == "CANCELLED":
            continue
        dtstart = _first(fields, "DTSTART")
        if not dtstart:
            continue

        start, all_day = parse_dt(dtstart[1], dtstart[0])
        uid = (_first(fields, "UID") or ("", ""))[1].strip()
        summary = unescape((_first(fields, "SUMMARY") or ("", "(untitled)"))[1].strip())
        location = unescape((_first(fields, "LOCATION") or ("", None))[1])
        rrule = _first(fields, "RRULE")
        is_override = _first(fields, "RECURRENCE-ID") is not None

        def emit(day):
            when = (day.isoformat() if all_day
                    else datetime.datetime.combine(day, start.time())
                    .isoformat(timespec="minutes"))
            events.append({
                # One UID repeats across every instance of a series, so the
                # start has to be part of the key or a weekly meeting collapses
                # into a single row.
                "uid": f"{uid}@{when}",
                "calendar": calendar_name,
                "title": summary,
                "starts_at": when,
                "ends_at": None,
                "all_day": all_day,
                "location": location,
            })

        if rrule and not is_override:
            exdates = set()
            for params, value in fields.get("EXDATE", []):
                for piece in value.split(","):
                    exdates.add(_as_date(parse_dt(piece, params)[0]))
            for day in expand(start, parse_rrule(rrule[1]),
                              window_start, window_end, exdates):
                if (uid, day) in overrides:
                    continue          # a moved instance; the override emits it
                emit(day)
        else:
            day = _as_date(start)
            if window_start <= day <= window_end:
                emit(day)

    unique = {e["uid"]: e for e in events}
    return sorted(unique.values(), key=lambda e: e["starts_at"])


if __name__ == "__main__":
    import os
    import sys
    from dotenv import load_dotenv
    load_dotenv(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env"))

    urls = sys.argv[1:] or [u.strip() for u in
                            os.environ.get("CALENDAR_ICS_URLS", "").split(",") if u.strip()]
    if not urls:
        print("usage: python3 ics.py <webcal-or-https-url>   (or set CALENDAR_ICS_URLS)")
        raise SystemExit(1)
    for url in urls:
        found = fetch(url)
        print(f"\n{len(found)} events in the next 30 days:")
        for e in found:
            print(f"  {e['starts_at'].replace('T', ' '):16}  {e['title']}"
                  f"{'  @ ' + e['location'].splitlines()[0] if e['location'] else ''}")
