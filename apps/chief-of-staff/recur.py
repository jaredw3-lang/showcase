"""Recurring obligations — the stuff you shouldn't have to remember to remember.

A template describes a rule ("the 1st of every month", "every 90 days"). Running
`spawn_due()` materialises the next occurrence as a real task once it's within
the template's lead time. Two rules the whole module exists to enforce:

  1. ONE task per occurrence. Spawning is idempotent — the cron can run hourly,
     twice, or catch up after a week of downtime and you still get one "pay rent"
     for August, not eight.
  2. NO backlog of missed occurrences. If the box was off for two months you get
     the NEXT rent task, not two angry overdue ones for months already past.
     A list that punishes you for its own downtime is one you stop opening.
"""
import calendar
import datetime

import db

DOW_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _clamp_day(year, month, day):
    """The 31st of February is the 28th (or 29th). Monthly rules on the 29th-31st
    would otherwise silently skip the short months."""
    return min(day, calendar.monthrange(year, month)[1])


def next_occurrence(template, after):
    """First occurrence strictly after `after` (a date). Returns a date or None."""
    kind = template["rule_kind"]

    if kind == "days":
        n = max(1, template["rule_n"] or 1)
        anchor = datetime.date.fromisoformat(template["anchor_date"] or db.today())
        if anchor > after:
            return anchor
        # Jump straight to the next multiple rather than looping day by day.
        elapsed = (after - anchor).days
        return anchor + datetime.timedelta(days=((elapsed // n) + 1) * n)

    if kind == "weekly":
        dow = template["rule_dow"] if template["rule_dow"] is not None else 0
        ahead = (dow - after.weekday()) % 7
        return after + datetime.timedelta(days=ahead or 7)

    if kind == "monthly":
        # rule_n months apart (3 = quarterly), counted from anchor_date's month,
        # so "every 3 months from March" is Mar, Jun, Sep, Dec.
        day = template["rule_day"] or 1
        n = max(1, template["rule_n"] or 1)
        anchor = datetime.date.fromisoformat(template["anchor_date"] or db.today())
        start = max(after, anchor - datetime.timedelta(days=1)) if n > 1 else after
        year, month = start.year, start.month
        for _ in range(12 * n + 2):
            if (year * 12 + month - (anchor.year * 12 + anchor.month)) % n == 0:
                candidate = datetime.date(year, month, _clamp_day(year, month, day))
                # Nothing before the start: "quarterly from March 2027" must not
                # also fire in December 2026, which is in step with it.
                if candidate > after and (n == 1 or candidate >= anchor):
                    return candidate
            month += 1
            if month > 12:
                month, year = 1, year + 1
        return None

    if kind == "yearly":
        month = template["rule_month"] or 1
        day = template["rule_day"] or 1
        candidate = datetime.date(after.year, month, _clamp_day(after.year, month, day))
        if candidate <= after:
            candidate = datetime.date(after.year + 1, month,
                                      _clamp_day(after.year + 1, month, day))
        return candidate

    return None


def upcoming(template, count=3, today=None):
    """Preview the next few dates — shown on the recurring page so a rule you
    just typed can be checked before you trust it for a year."""
    today = today or datetime.date.today()
    dates, cursor = [], today - datetime.timedelta(days=1)
    for _ in range(count):
        nxt = next_occurrence(template, cursor)
        if not nxt:
            break
        dates.append(nxt)
        cursor = nxt
    return dates


def spawn_due(conn, today=None):
    """Create tasks for every active template whose next occurrence is within
    its lead window. Returns the list of (template, due_date) it created."""
    today = today or datetime.date.today()
    created = []

    for template in db.list_templates(conn, active_only=True):
        if template["agent"]:
            continue                      # bot jobs run via jobs.fire_due, not as to-dos
        # Start from the last date we already spawned, so we never re-issue it.
        # Falling back to yesterday means a brand-new template can fire today.
        last = template["last_due"]
        cursor = datetime.date.fromisoformat(last) if last else today - datetime.timedelta(days=1)

        # Downtime catch-up: skip past anything already in the past rather than
        # spawning a pile of overdue tasks for occurrences nobody saw.
        occurrence = next_occurrence(template, cursor)
        while occurrence and occurrence < today:
            db.set_template_last_due(conn, template["id"], occurrence.isoformat())
            occurrence = next_occurrence(template, occurrence)

        if not occurrence:
            continue

        lead = template["lead_days"] or 0
        if (occurrence - today).days > lead:
            continue                      # not close enough to bother you yet

        due = occurrence.isoformat()
        if db.template_has_task_for(conn, template["id"], due):
            db.set_template_last_due(conn, template["id"], due)
            continue

        # A recurring bill is a real deadline, so the task is hard and dated
        # the occurrence. lead_days only decides how early it appears.
        db.add_task(
            conn,
            title=template["title"],
            notes=template["notes"],
            area=template["area"],
            due_date=due,
            hard=True,
            template_id=template["id"],
            source="template",
        )
        db.set_template_last_due(conn, template["id"], due)
        created.append((template, due))

    if created:
        db.write_log(conn, "recur", "; ".join(f"{t['title']} → {d}" for t, d in created))
    return created


def describe(template):
    """Human-readable rule, for the UI."""
    kind = template["rule_kind"]
    if kind == "days":
        n = template["rule_n"] or 1
        return "every day" if n == 1 else f"every {n} days"
    if kind == "weekly":
        return f"every {DOW_NAMES[template['rule_dow'] or 0]}"
    if kind == "monthly":
        n = template["rule_n"] or 1
        day = _ordinal(template["rule_day"] or 1)
        if n == 1:
            return f"monthly on the {day}"
        anchor = datetime.date.fromisoformat(template["anchor_date"] or db.today())
        months = sorted({(anchor.month - 1 + k * n) % 12 for k in range(12 // n or 1)})
        names = ", ".join(calendar.month_abbr[m + 1] for m in months)
        label = "quarterly" if n == 3 else f"every {n} months"
        return f"{label} on the {day} ({names})" if 12 % n == 0 else f"{label} on the {day}"
    if kind == "yearly":
        month = calendar.month_name[template["rule_month"] or 1]
        return f"every {month} {_ordinal(template['rule_day'] or 1)}"
    return kind


def _ordinal(n):
    if 10 <= n % 100 <= 20:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"
