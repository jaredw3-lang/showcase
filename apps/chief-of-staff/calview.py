"""The Calendar tab's month grid, like the iPhone Calendar app: Sunday-first
weeks, each day with its first few events as coloured chips, events over
several days as one bar across them, and the chosen day's events listed in
full underneath.

It draws from the same mirror of the shared calendar as the Social tab
(social_events, kept fresh by social.sync_calendar), so it shows every entry,
not only the social ones: social plans in their Both / Sam / Alex colour,
everything else in grey. Plans that came from email or were typed in but
aren't on the calendar yet are drawn dashed.
"""
import calendar
import datetime

import db

CHIPS_PER_DAY = 3


def _d(iso):
    try:
        return datetime.date.fromisoformat((iso or "")[:10])
    except ValueError:
        return None


def chip_class(r):
    out = [f"who-{r['who']}" if r["social"] else "who-none"]
    if r["status"] == "cancelled":
        out.append("cancelled")
    if r["source"] != "calendar":
        out.append("off-calendar")
    return " ".join(out)


def _order(r):
    return (0 if not r["start_time"] else 1, r["start_time"] or "", r["title"])


def _spans(r):
    """True for an event over more than one day (a wedding weekend, Tahoe),
    drawn as one bar across the days like the iPhone does."""
    start, end = _d(r["start_date"]), _d(r["end_date"])
    return bool(start and end and end > start)


def _week_bars(week_start, rows, hide_before=None):
    """The multi-day events touching this week as bars: start column (1-7),
    span, and a lane (row) each, packed so bars that don't overlap share a
    lane. cont_left / cont_right mark a bar carried over from the week before
    or on into the next, drawn with square ends."""
    week_end = week_start + datetime.timedelta(days=6)
    first = max(week_start, hide_before or week_start)
    found = []
    for r in rows:
        start, end = _d(r["start_date"]), _d(r["end_date"])
        if end < first or start > week_end:
            continue
        a, b = max(start, first), min(end, week_end)
        found.append({"event": r, "col": (a - week_start).days + 1, "span": (b - a).days + 1,
                      "cont_left": start < a, "cont_right": end > week_end})
    found.sort(key=lambda x: (x["col"], -x["span"], x["event"]["title"]))
    lanes = []                                  # last column used, per lane
    for bar in found:
        for i, last in enumerate(lanes):
            if last < bar["col"]:
                bar["lane"], lanes[i] = i, bar["col"] + bar["span"] - 1
                break
        else:
            bar["lane"] = len(lanes)
            lanes.append(bar["col"] + bar["span"] - 1)
    return found, len(lanes)


WEEKS = 4


def sunday(day):
    return day - datetime.timedelta(days=(day.weekday() + 1) % 7)


def _grid(conn, grid_start, grid_end, today, selected, faded, hide_before=None):
    """Weeks of days from grid_start (a Sunday) to grid_end (a Saturday).
    faded(day) says which days to draw grey: other months in the month view,
    days already gone in the weeks view. Days before hide_before are drawn
    as blank cells, events and all."""
    by_day, multi = {}, []
    for r in db.list_social(conn, since=grid_start.isoformat()):
        start = _d(r["start_date"])
        if not start or start > grid_end:
            continue
        if _spans(r):
            multi.append(r)
        end = max(_d(r["end_date"]) or start, start)
        day = max(start, grid_start)
        while day <= min(end, grid_end):
            by_day.setdefault(day, []).append(r)
            day += datetime.timedelta(days=1)
    weeks, week_start = [], grid_start
    while week_start <= grid_end:
        bars, lanes = _week_bars(week_start, multi, hide_before)
        days = []
        for i in range(7):
            day = week_start + datetime.timedelta(days=i)
            if hide_before and day < hide_before:
                days.append({"date": day, "hidden": True, "events": [], "more": 0})
                continue
            singles = sorted((r for r in by_day.get(day, []) if not _spans(r)), key=_order)
            room = max(1, CHIPS_PER_DAY - lanes)
            days.append({"date": day, "in_month": not faded(day),
                         "today": day == today, "selected": day == selected,
                         "events": singles[:room], "more": max(0, len(singles) - room)})
        weeks.append({"days": days, "bars": bars, "lanes": lanes})
        week_start += datetime.timedelta(days=7)
    return weeks, sorted(by_day.get(selected, []), key=_order) if selected else []


def month(conn, year, month_, today, selected=None):
    first = datetime.date(year, month_, 1)
    last = first + datetime.timedelta(days=calendar.monthrange(year, month_)[1] - 1)
    grid_start = sunday(first)
    grid_end = last + datetime.timedelta(days=(5 - last.weekday()) % 7)
    weeks, day_events = _grid(conn, grid_start, grid_end, today, selected,
                              lambda d: d.month != month_)
    prev_month = (first - datetime.timedelta(days=1)).replace(day=1)
    next_month = last + datetime.timedelta(days=1)
    return {"weeks": weeks, "title": first.strftime("%B %Y"), "view": "month",
            "prev": {"month": prev_month.strftime("%Y-%m")},
            "next": {"month": next_month.strftime("%Y-%m")},
            "here": {"month": first.strftime("%Y-%m")}, "day_events": day_events}


def weeks(conn, start, today, selected=None, count=WEEKS, show_past=False):
    """The default view (Alex, 2026-10-19: "just current week and next 3
    weeks", and past days "not just faded but not visible by default"):
    `count` weeks from the Sunday on or before `start`. Days already gone are
    blank cells unless show_past, when they're drawn grey."""
    grid_start = sunday(start)
    grid_end = grid_start + datetime.timedelta(days=7 * count - 1)
    rows, day_events = _grid(conn, grid_start, grid_end, today, selected,
                             lambda d: d < today, None if show_past else today)
    step = datetime.timedelta(days=7 * count)
    if grid_start.year != grid_end.year:
        title = f"{grid_start:%-d %b %Y} – {grid_end:%-d %b %Y}"
    elif grid_start.month != grid_end.month:
        title = f"{grid_start:%-d %b} – {grid_end:%-d %b %Y}"
    else:
        title = f"{grid_start:%-d} – {grid_end:%-d %b %Y}"
    past = {"past": 1} if show_past else {}
    return {"weeks": rows, "title": title, "view": "weeks", "show_past": show_past,
            "has_past": grid_start < today,
            "prev": {"start": (grid_start - step).isoformat(), "past": 1},
            "next": {"start": (grid_start + step).isoformat(), **past},
            "here": {"start": grid_start.isoformat(), **past}, "day_events": day_events}


def start_for(day, today, count=WEEKS):
    """Where the weeks view starts when it opens on `day` (after an edit, say):
    this week if `day` is within the next `count` weeks, else `day`'s week."""
    this = sunday(today)
    if this <= day <= this + datetime.timedelta(days=7 * count - 1):
        return this
    return sunday(day)
