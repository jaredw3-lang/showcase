"""The one place free text becomes a task.

Every channel that can create a task goes through here: the web add box, the
iOS Shortcut endpoint, the Telegram agent, and an accepted email suggestion.
There is exactly one date parser in this app and it lives in this file. A
second one appearing anywhere else is a bug, because the two will disagree and
you will only find out when a bill is a week late.

Two rules shape everything below.

**Nothing is silent.** The parser this replaced accepted five words and ISO
dates and returned None for everything else, so "pay rent friday" quietly
became a task with no due date at all. A capture now reports what it `read`
(stated outright), what it `guessed` (inferred), and what it could not resolve.
The caller is expected to show that back. Losing a date is survivable; losing
one without saying so is not, because the whole point of the app is that you
trust the list.

**The deterministic pass is the fast path, and it is free.** Rules run first and
handle everything in the grammar below. The model in `ai.py` is consulted only
when a capture contains date-shaped text the rules could not turn into a date,
which on ordinary input is never. That ordering is deliberate: adding a task is
the single most latency-sensitive thing this app does, and it must not depend on
an API key, a network, or a few cents.

The grammar, all of which is stripped from the title once it has been read:

    friday, next tuesday, tomorrow, in 3 days, sep 20, 20 sep, 9/20,
    2026-09-20, weekend, next week, eom, tonight     -> due_date
    by friday, due sep 20                            -> due_date, hard
    at 3pm, 3:30pm, @1500                            -> due_time
    #money, or a trailing bare area word             -> area
    ~20m, ~1h, ~90                                   -> est_minutes
    a standalone ! or !!                             -> priority
    everything after //                              -> notes
    what is left                                     -> title
"""
import datetime
import re
import sys

import db

# ------------------------------------------------------------------ vocabulary

WEEKDAYS = {
    "monday": 0, "mon": 0,
    "tuesday": 1, "tue": 1, "tues": 1,
    "wednesday": 2, "wed": 2, "weds": 2,
    "thursday": 3, "thu": 3, "thur": 3, "thurs": 3,
    "friday": 4, "fri": 4,
    "saturday": 5, "sat": 5,
    "sunday": 6, "sun": 6,
}

MONTHS = {}
for _i, _name in enumerate(
        ["january", "february", "march", "april", "may", "june", "july",
         "august", "september", "october", "november", "december"], start=1):
    MONTHS[_name] = _i
    MONTHS[_name[:3]] = _i
MONTHS["sept"] = 9

# The five words the quick-date buttons post. Their arithmetic is reproduced
# EXACTLY as app._parse_due had it, including "weekend" meaning next Saturday
# rather than today when today is a Saturday. These are a wire format between
# the templates and the server; changing what they mean would silently move
# dates the buttons have always set.
BUTTON_WORDS = {
    "today": lambda d: d,
    "tomorrow": lambda d: d + datetime.timedelta(days=1),
    "weekend": lambda d: d + datetime.timedelta(days=(5 - d.weekday()) % 7 or 7),
    "week": lambda d: d + datetime.timedelta(days=7),
    "month": lambda d: d + datetime.timedelta(days=30),
}

# Words that mean a date is being talked about. If one of these survives the
# whole deterministic pass unconsumed, the rules did not understand something
# that was meant as a date -- which is the signal to ask the model, and failing
# that to say so out loud rather than shrug and file it under Someday.
# Month names are deliberately absent: "March the kids to the dentist" and
# "May needs a reply" are ordinary English, and treating them as a failed date
# would spend a model call on every one of them. A misspelled month is the
# accepted cost -- the confirmation still reads "someday", so it is visible.
DATEISH = (set(WEEKDAYS) | {
    "next", "last", "tonight", "tmrw", "asap", "soon", "later", "sometime",
    "eod", "eow", "eom", "midweek", "fortnight", "weekday",
    "overmorrow", "urgently", "immediately",
})

# Date shapes rather than date words: "by the 20th" and a 13/20 that is not a
# real month/day both mean a date was intended and missed.
DATE_SHAPED = [
    re.compile(r"\b\d{1,2}(?:st|nd|rd|th)\b", re.I),
    re.compile(r"\b\d{1,2}/\d{1,2}\b"),
]

# Openers that describe an intention rather than an action. A task starting
# with one of these is almost always a project: there is no single thing you
# could do next, which is exactly why it gets pushed six times.
VAGUE_OPENERS = (
    "sort out", "sort through", "sort", "look into", "look at", "deal with",
    "figure out", "work out", "think about", "do something about",
    "get going on", "make progress on", "make a start on", "tackle",
    "research", "organise", "organize", "handle", "chase up on",
)

ARTICLES = {"the", "a", "an", "my", "our", "some", "that", "this"}


class Capture:
    """Parsed fields, plus an account of how confident each one is.

    `read` is what the text said outright. `guessed` is what was inferred from
    it. `unresolved` is date-shaped text that could not be turned into a date.
    Callers must surface at least `guessed` and `unresolved`; a capture that
    reports neither is one you can trust without looking.
    """

    def __init__(self, text=""):
        self.source_text = text
        self.title = ""
        # One date. `hard` marks it a real deadline ("by friday") rather than
        # a day he means to do it ("friday"); see the note at the top of db.py.
        self.due_date = None
        self.hard = False
        self.due_time = None
        self.area = None
        self.priority = 0
        self.est_minutes = None
        self.notes = None
        self.read = []
        self.guessed = []
        self.unresolved = []
        self.project_hint = None
        # Set when this capture turned out to already be on the list, so the
        # caller can say that ONE thing instead of also reporting fields it
        # parsed for a task it did not create.
        self.duplicate_of = None
        # Why the model could not be consulted. Logged, never shown: he can do
        # nothing with "RuntimeError", and the unresolved words already tell
        # him the part that matters -- that the date did not land.
        self.model_error = None

    def fields(self):
        """The subset that goes to db.add_task."""
        return {
            "title": self.title,
            "notes": self.notes,
            "area": self.area,
            "due_date": self.due_date,
            "hard": self.hard,
            "due_time": self.due_time,
            "priority": self.priority,
            "est_minutes": self.est_minutes,
        }

    def describe(self):
        """One line saying what was understood, for the confirmation.

        A hard deadline is said as "due Friday", a soft day as plain "Friday",
        so the confirmation shows which one the parser heard.
        """
        bits = []
        if self.due_date and self.hard:
            bits.append(f"due {pretty_date(self.due_date)}")
        elif self.due_date:
            bits.append(pretty_date(self.due_date))
        else:
            bits.append("no date")
        if self.due_time:
            bits.append(self.due_time)
        if self.area:
            bits.append(self.area)
        if self.est_minutes:
            bits.append(_pretty_minutes(self.est_minutes))
        if self.priority:
            bits.append("must happen today")
        return " · ".join(bits)

    def __repr__(self):
        return f"<Capture {self.title!r} {self.describe()}>"


def pretty_date(iso):
    day = datetime.date.fromisoformat(iso)
    today = datetime.date.today()
    if day == today:
        return "today"
    if day == today + datetime.timedelta(days=1):
        return "tomorrow"
    return day.strftime("%a %-d %b")


def _pretty_minutes(mins):
    if mins >= 60 and mins % 60 == 0:
        return f"{mins // 60}h"
    if mins >= 60:
        return f"{mins // 60}h{mins % 60:02d}"
    return f"{mins} min"


# ------------------------------------------------------------------- scanning

def _take(text, pattern, on_match, limit=1):
    """Remove up to `limit` matches of `pattern`, handing each to `on_match`.

    `on_match` returning False rejects that particular match and leaves it in
    the text -- which is how a rule declines a match it can see is wrong (a
    trailing area word after a preposition, say) without disabling the rule.
    """
    pieces, last, hits = [], 0, 0
    for match in re.finditer(pattern, text, re.I):
        if hits >= limit or match.start() < last:
            continue
        if on_match(match) is False:
            continue
        pieces.append(text[last:match.start()])
        pieces.append(" ")
        last = match.end()
        hits += 1
    pieces.append(text[last:])
    return "".join(pieces), hits


# "Remind me to X tonight 7pm" is a to-do called X: the time on it is what
# makes the reminder (cos notify pings at it), so the phrase is not the title.
_REMIND_ME = re.compile(
    r"^\s*(?:please\s+)?(?:remind\s+me\s+(?:to\s+|about\s+|that\s+|i\s+need\s+to\s+)?"
    r"|reminder\s*(?:to\s+|[:\-]\s*)?)", re.I)


def strip_remind_me(text):
    return _REMIND_ME.sub("", text or "", count=1)


def _tidy(text):
    text = re.sub(r"\s+", " ", text).strip()
    # Punctuation stranded by a removal: "pay bill , money" -> "pay bill"
    text = re.sub(r"\s+([,;:.])", r"\1", text)
    return text.strip(" ,;:-·").strip()


# ---------------------------------------------------------------------- dates

def _weekday_on_or_after(today, wanted, at_least_a_week=False):
    """'friday' is the next Friday, or today if today IS Friday.

    'next friday' means the one at least seven days out. English does not
    actually agree on this, so the app picks a rule and says which in the
    README rather than guessing differently on different days.
    """
    ahead = (wanted - today.weekday()) % 7
    if at_least_a_week:
        ahead += 7
    return today + datetime.timedelta(days=ahead)


def _month_day(today, month, day):
    """A bare 'sep 20' means the next one. If it has already gone, next year."""
    try:
        when = datetime.date(today.year, month, day)
    except ValueError:
        return None
    if when < today:
        try:
            when = datetime.date(today.year + 1, month, day)
        except ValueError:
            return None
    return when


# What marks a DEADLINE rather than a plan. "pay the bill friday" is a day he
# intends to spend on it; "pay the bill by friday" is the day the world stops
# waiting. Two different promises, and until now the app could only store one.
DEADLINE_MARKER = re.compile(r"\b(?:by|due(?:\s+(?:on|by))?|deadline(?:\s+is)?)\s+", re.I)

# The date has to be what FOLLOWS the marker, not merely something later in the
# sentence: "by friday" is a deadline, "by hand on tuesday" is a tuesday you
# plan to do something by hand. So the words after the marker are tried
# shortest-first and only accepted when they are ENTIRELY a date, give or take
# these joining words.
DEADLINE_WINDOW_WORDS = 5
DEADLINE_FILLER = {"the", "a", "an", "of", "on", "at", "end", "close", "cob", "eod"}


def _extract_date(text, today, cap, label="plan"):
    """Pull the first date out of `text`. Returns (remaining_text, date|None)."""
    found = []

    def keep(day, phrase, guessed=False):
        if day is None:
            return False
        found.append(day)
        said = "due" if label == "due" else "for"
        (cap.guessed if guessed else cap.read).append(
            f"{phrase.strip()} → {said} {pretty_date(day.isoformat())}")
        return True

    # Ordered most specific first. "end of month" has to beat "month", and
    # "next tuesday" has to beat "tuesday", or the looser rule eats the phrase.
    rules = [
        # ISO, unambiguous, always wins.
        (r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b",
         lambda m: keep(_safe_date(int(m[1]), int(m[2]), int(m[3])), m[0])),

        (r"\b(?:eod|end of (?:the )?day|tonight)\b", lambda m: keep(today, m[0])),
        (r"\b(?:eow|end of (?:the )?week)\b",
         lambda m: keep(_weekday_on_or_after(today, 4), m[0])),
        (r"\b(?:eom|end of (?:the )?month)\b", lambda m: keep(_end_of_month(today), m[0])),

        (r"\btoday\b", lambda m: keep(today, m[0])),
        (r"\b(?:tomorrow|tmrw|tmr)\b",
         lambda m: keep(today + datetime.timedelta(days=1), m[0])),
        (r"\b(?:this |next )?weekend\b",
         lambda m: keep(BUTTON_WORDS["weekend"](today), m[0])),

        (r"\bin (\d{1,3}) (day|days|week|weeks|month|months)\b",
         lambda m: keep(_in_n(today, int(m[1]), m[2].lower()), m[0])),

        (r"\bnext (week|month|year)\b", lambda m: keep(_next_unit(today, m[1].lower()), m[0])),
        (r"\bthis (week|month)\b", lambda m: keep(_end_of_this(today, m[1].lower()), m[0])),

        # "next friday" / "this friday" / "friday"
        (r"\b(next |this |on )?(" + "|".join(sorted(WEEKDAYS, key=len, reverse=True)) + r")\b",
         lambda m: keep(_weekday_on_or_after(
             today, WEEKDAYS[m[2].lower()],
             at_least_a_week=bool(m[1]) and m[1].strip().lower() == "next"), m[0])),

        # "sep 20", "20 sep", with or without an ordinal suffix.
        (r"\b(" + "|".join(sorted(MONTHS, key=len, reverse=True)) +
         r")\.? (\d{1,2})(?:st|nd|rd|th)?\b",
         lambda m: keep(_month_day(today, MONTHS[m[1].lower()], int(m[2])), m[0])),
        (r"\b(\d{1,2})(?:st|nd|rd|th)? (?:of )?(" +
         "|".join(sorted(MONTHS, key=len, reverse=True)) + r")\.?\b",
         lambda m: keep(_month_day(today, MONTHS[m[2].lower()], int(m[1])), m[0])),

        # 9/20 and 9/20/26. Month first -- this is a US household.
        (r"\b(\d{1,2})/(\d{1,2})(?:/(\d{2,4}))?\b",
         lambda m: keep(_slash_date(today, m), m[0])),
    ]

    for pattern, handler in rules:
        text, hits = _take(text, pattern, handler)
        if hits:
            break
    return text, (found[0] if found else None)


def _extract_deadline(text, today, cap):
    """Find a `by <date>` / `due <date>` phrase and read it as the DEADLINE.

    Only the few words after the marker are searched, so "by hand on tuesday"
    keeps its tuesday as a plan instead of inventing a deadline out of an
    idiom. A marker with no date after it is left alone entirely -- "by the
    way" and "by the pool" are not deadlines.
    """
    for marker in DEADLINE_MARKER.finditer(text):
        words = text[marker.end():].split()
        for count in range(1, DEADLINE_WINDOW_WORDS + 1):
            window = " ".join(words[:count])
            if not window:
                break
            probe = Capture()
            leftover, day = _extract_date(window, today, probe, label="due")
            if day is None:
                continue
            if any(w.lower() not in DEADLINE_FILLER
                   for w in re.findall(r"[a-z0-9]+", leftover, re.I)):
                # The window held a date AND something else, so the date was not
                # what the "by" was pointing at. Leave the whole phrase alone.
                break
            cap.read.extend(probe.read)
            rest = text[marker.end() + len(window):]
            return f"{text[:marker.start()]} {rest}", day
    return text, None


def _safe_date(year, month, day):
    try:
        return datetime.date(year, month, day)
    except ValueError:
        return None


def _end_of_month(today):
    if today.month == 12:
        return datetime.date(today.year, 12, 31)
    return datetime.date(today.year, today.month + 1, 1) - datetime.timedelta(days=1)


def _in_n(today, count, unit):
    if unit.startswith("day"):
        return today + datetime.timedelta(days=count)
    if unit.startswith("week"):
        return today + datetime.timedelta(days=7 * count)
    # A month is 30 days here, the same convention the "month" button has
    # always used. Calendar-exact month arithmetic would disagree with the
    # button, and one of them has to be authoritative.
    return today + datetime.timedelta(days=30 * count)


def _next_unit(today, unit):
    if unit == "week":
        return today + datetime.timedelta(days=7)
    if unit == "month":
        return today + datetime.timedelta(days=30)
    return today + datetime.timedelta(days=365)


def _end_of_this(today, unit):
    if unit == "week":
        return _weekday_on_or_after(today, 4)
    return _end_of_month(today)


def _slash_date(today, match):
    month, day = int(match[1]), int(match[2])
    if match[3]:
        year = int(match[3])
        year += 2000 if year < 100 else 0
        return _safe_date(year, month, day)
    return _month_day(today, month, day)


# ---------------------------------------------------------------------- times

def _extract_time(text, cap):
    found = []

    def keep(stamp, phrase):
        if stamp is None:
            return False
        found.append(stamp)
        cap.read.append(f"{phrase} → {stamp}")
        return True

    rules = [
        # 3pm, 3:30pm, at 3 pm
        (r"\b(?:at |@)?(\d{1,2})(?::(\d{2}))?\s?(am|pm)\b",
         lambda m: keep(_clock(int(m[1]), int(m[2] or 0), m[3].lower()), m[0])),
        # at 15:00, @15:00 -- the "at" is required so a bare 15:00 in a title
        # is not silently eaten.
        (r"\b(?:at |@)(\d{1,2}):(\d{2})\b",
         lambda m: keep(_clock(int(m[1]), int(m[2]), None), m[0])),
        # @1500
        (r"@(\d{2})(\d{2})\b", lambda m: keep(_clock(int(m[1]), int(m[2]), None), m[0])),
        # "at 3" with nothing else -- assume the waking hours, and say it guessed.
        (r"\bat (\d{1,2})\b(?!\s*(?:min|mins|minutes|hour|hours|days|weeks))",
         lambda m: keep(_clock(int(m[1]) + (12 if 1 <= int(m[1]) <= 7 else 0), 0, None),
                        m[0])),
    ]
    for pattern, handler in rules:
        text, hits = _take(text, pattern, handler)
        if hits:
            break
    return text, (found[0] if found else None)


def _clock(hour, minute, meridiem):
    if meridiem == "pm" and hour != 12:
        hour += 12
    elif meridiem == "am" and hour == 12:
        hour = 0
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        return None
    return f"{hour:02d}:{minute:02d}"


# -------------------------------------------------------- the rest of the tags

def _extract_size(text, cap):
    found = []

    def keep(match):
        count = int(match[1])
        unit = (match[2] or "m").lower()
        minutes = count * 60 if unit.startswith("h") else count
        if not 1 <= minutes <= 60 * 24:
            return False
        found.append(minutes)
        cap.read.append(f"{match[0]} → {_pretty_minutes(minutes)}")
        return True

    text, _ = _take(text, r"~\s?(\d{1,4})\s?(m|min|mins|minutes|h|hr|hrs|hour|hours)?\b", keep)
    return text, (found[0] if found else None)


def _extract_area(text, cap):
    """`#money` is explicit and always wins. A bare trailing area word is a
    guess, and a narrow one: it must end the text, must leave a title of at
    least two words, and must not follow a preposition -- otherwise "call
    about work" loses its object and becomes "call about"."""
    lookup = {a.lower(): a for a in db.AREAS}
    found = []

    def tagged(match):
        name = lookup.get(match[1].lower())
        if not name:
            return False
        found.append(name)
        cap.read.append(f"#{match[1]} → {name}")
        return True

    text, hits = _take(text, r"#(\w+)", tagged)
    if hits:
        return text, found[0]

    def bare(match):
        name = lookup.get(match[2].lower())
        if not name:
            return False
        before = text[:match.start()].strip()
        if re.search(r"\b(about|at|for|to|with|on|in|from|of|into)$", before, re.I):
            return False
        if len(before.split()) < 2:
            return False
        found.append(name)
        cap.guessed.append(f"{match[2]} → area {name}")
        return True

    text, _ = _take(text, r"(,\s*|\s)(\w+)\s*$", bare)
    return text, (found[0] if found else None)


def _extract_priority(text, cap):
    found = []

    def keep(match):
        found.append(1)
        cap.read.append(f"{match[0].strip()} → must happen today")
        return True

    # A standalone !, not the one at the end of "Call the vet!". Requiring
    # whitespace in front is the whole difference, and it keeps ordinary
    # punctuation out of the priority flag.
    text, _ = _take(text, r"(?:^|\s)(!{1,2})(?=\s|$)", keep)
    return text, (1 if found else 0)


# ----------------------------------------------------------------- the parser

def parse(text, today=None, use_model=True):
    """Free text -> Capture. Never raises; a hopeless string still yields a
    title, because losing the capture is worse than losing its fields."""
    today = today or datetime.date.today()
    cap = Capture(text or "")
    rest = (text or "").strip()
    if not rest:
        return cap

    # Notes come off first and are never parsed -- "// ring after 5pm" is a
    # note about the task, not a due time for it.
    if "//" in rest:
        rest, _, note = rest.partition("//")
        note = note.strip()
        if note:
            cap.notes = note
            cap.read.append("// → notes")

    rest = strip_remind_me(rest)
    rest, cap.priority = _extract_priority(rest, cap)
    rest, cap.est_minutes = _extract_size(rest, cap)
    rest, cap.due_time = _extract_time(rest, cap)

    # The deadline is looked for FIRST, so that in "pay the bill by friday" the
    # friday is claimed as a deadline before the bare-date rule can take it as
    # a soft day. A task has one date, so when the text gives both ("tuesday
    # by friday") the deadline wins -- it is the one with a consequence -- and
    # the other day is still taken out of the title and said back.
    rest, deadline = _extract_deadline(rest, today, cap)
    rest, planned = _extract_date(rest, today, cap)
    if deadline:
        cap.due_date, cap.hard = deadline.isoformat(), True
        if planned and planned != deadline:
            cap.guessed.append(
                f"one date per task: kept the deadline {pretty_date(cap.due_date)}, "
                f"not {pretty_date(planned.isoformat())}")
    elif planned:
        cap.due_date = planned.isoformat()

    rest, cap.area = _extract_area(rest, cap)

    cap.title = _tidy(rest)

    # Anything date-shaped still sitting in the title means a date was meant
    # and not understood. Record it whatever happens; only escalate to the
    # model when we came away with no date at all.
    leftovers = [w for w in re.findall(r"[a-z]+", cap.title.lower()) if w in DATEISH]
    for shape in DATE_SHAPED:
        leftovers += shape.findall(cap.title)
    if leftovers:
        cap.unresolved = sorted(set(leftovers))
        if cap.due_date is None and use_model:
            _ask_model(cap, today)

    if not cap.title:
        # Everything was tags. Keep the raw text rather than saving a blank row.
        cap.title = _tidy(re.sub(r"\s+", " ", cap.source_text)) or "(untitled)"

    cap.project_hint = looks_like_project(cap.title)
    return cap


def _ask_model(cap, today):
    """Last resort, and only for what the rules could not read.

    Isolated behind a bare except on purpose: this runs inside adding a task.
    No missing API key, network blip or provider change is allowed to stop a
    capture being saved -- the worst acceptable outcome is a task with no date
    and a note saying so.
    """
    try:
        import ai
        guess = ai.parse_capture(cap.title, today.isoformat())
    except Exception as exc:                                   # noqa: BLE001
        cap.model_error = f"{type(exc).__name__}: {exc}"
        return
    if not guess:
        return
    if guess.get("due_date"):
        # The model is not asked whether the date is a hard deadline -- that is
        # carried by words the rules already handle -- so the marker in the
        # original text decides. Absent one, soft is the safe reading: a wrong
        # soft date just rolls forward, while a wrong hard one would make
        # something look overdue that is not.
        cap.due_date = guess["due_date"]
        if DEADLINE_MARKER.search(cap.source_text or ""):
            cap.hard = True
            said = "due"
        else:
            said = "for"
        cap.guessed.append(
            f"read by the model → {said} {pretty_date(guess['due_date'])}")
        cap.unresolved = []
    if guess.get("due_time") and not cap.due_time:
        import social
        cap.due_time = social.pad_clock(guess["due_time"])
        cap.guessed.append(f"read by the model → {guess['due_time']}")
    if guess.get("title"):
        cap.title = guess["title"].strip() or cap.title


def parse_date(value, today=None):
    """Replaces app._parse_due. A date input, a quick-date button word, or
    anything else a person might type."""
    if not value:
        return None
    value = value.strip()
    lowered = value.lower()
    today = today or datetime.date.today()

    # Exact button words first, so their arithmetic cannot drift.
    if lowered in BUTTON_WORDS:
        return BUTTON_WORDS[lowered](today).isoformat()
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except ValueError:
        pass
    _, day = _extract_date(lowered, today, Capture(value))
    return day.isoformat() if day else None


# --------------------------------------------------------------------- shaping

def looks_like_project(title):
    """Why this task is likely to be pushed forever, or None if it looks fine.

    Advisory only. It never blocks a save -- the point of the add box is that
    it is fast -- it just gives the confirmation something useful to offer.
    """
    lowered = title.lower().strip()
    for opener in VAGUE_OPENERS:
        if lowered.startswith(opener + " ") or lowered == opener:
            return f"“{opener}” is an intention, not something you can sit down and do"
    if re.search(r"\b(and then|then|and)\b", lowered) and len(lowered.split()) > 4:
        return "this reads like more than one action"
    return None


# ---------------------------------------------------------------- the commits

def _normalise(title):
    words = re.findall(r"[a-z0-9]+", title.lower())
    return " ".join(w for w in words if w not in ARTICLES)


def _duplicate_of(conn, title):
    """The open task that already says this, or None.

    Matching is on the words that carry meaning -- case, punctuation and
    articles dropped -- so "Pay the water bill" and "pay water bill" are one
    task. It only ever looks at OPEN tasks: adding the same errand again a
    month after finishing it is a new errand, not a duplicate.
    """
    key = _normalise(title)
    if not key:
        return None
    return db.find_open_task(conn, lambda other: _normalise(other) == key)


def duplicate_elsewhere(conn, task_id):
    """Another open task that says the same thing as `task_id`, or None.

    For the paths that must not refuse a write -- accepting a suggestion is an
    explicit decision, so it always goes through -- but where saying "you
    already have this" is worth more than silence.
    """
    row = db.get_task(conn, task_id) if task_id else None
    if not row:
        return None
    key = _normalise(row["title"])
    if not key:
        return None
    return db.find_open_task(
        conn, lambda other: _normalise(other) == key, exclude_id=task_id)


def commit(conn, text, source="manual", today=None, use_model=True, parent_id=None):
    """Free text -> a row in tasks. Returns (task_id, Capture, note).

    `note` is the sentence to show back. It is not decoration: it is the only
    moment a misread date is cheap to correct.
    """
    cap = parse(text, today=today, use_model=use_model)
    if cap.model_error:
        db.write_log(conn, "capture-model", cap.model_error)

    existing = _duplicate_of(conn, cap.title)
    if existing:
        cap.duplicate_of = existing["id"]
        return existing["id"], cap, f"Already on your list: “{existing['title']}”. Nothing added."

    task_id = db.add_task(
        conn, cap.title, source=source, parent_id=parent_id,
        **{k: v for k, v in cap.fields().items() if k != "title"})
    return task_id, cap, f"Added “{cap.title}” — {cap.describe()}."


# What makes a piece of text look like more than one errand. Same rules-first
# ordering as the date fallback and for the same reason: a one-line add must
# never pay for a model call, so the splitter is only woken by text that
# actually looks like a dump.
# A bare "and" is included even though it fires on plenty of single errands.
# The asymmetry is the reason: a false positive costs one cheap call and the
# splitter is told to return a single item when the text is a single errand, so
# the ANSWER is still right. A miss costs a wrong task he has to notice and fix.
_SEVERAL = re.compile(
    r"\n|;|\band\b|\balso\b|\bthen\b|\bplus\b|\boh\b", re.I)


def looks_like_several(text):
    text = (text or "").strip()
    return bool(text) and (len(text) > 80 or bool(_SEVERAL.search(text)))


def commit_many(conn, text, source="manual", today=None, use_model=True):
    """A brain dump -> one task per errand. Returns [(task_id, Capture, note)].

    The model only ever CUTS the text; every piece then goes through commit()
    like anything typed by hand, so dedupe, the project hint and the one date
    parser all still apply to each. When the split fails -- no key, no network,
    a refusal -- the whole dump is saved as a single task, which is visibly
    wrong and one edit away from right, rather than silently lost.
    """
    text = (text or "").strip()
    if not text:
        return []

    pieces = [text]
    if use_model and looks_like_several(text):
        try:
            import ai
            got = ai.split_capture(text, (today or datetime.date.today()).isoformat())
            if got:
                pieces = got
        except Exception as exc:                               # noqa: BLE001
            db.write_log(conn, "capture-split", f"{type(exc).__name__}: {exc}")

    results = []
    for piece in pieces:
        if piece.strip():
            results.append(commit(conn, piece, source=source, today=today,
                                  use_model=use_model))
    return results


def commit_fields(conn, title, source="manual", **fields):
    """For callers that already have structured fields -- the agent.

    Returns (task_id, note, created). `created` is False both when there was
    nothing to add and when it was already on the list, so a caller cannot
    report a duplicate as if it had written something.

    There is nothing to parse here; what this shares with commit() is the
    duplicate check. The same commitment reaching the list by two routes used
    to make two rows, and the second one is the one that gets pushed forever,
    because it looks new.
    """
    title = (title or "").strip()
    if not title:
        return None, "No title given; nothing added.", False
    existing = _duplicate_of(conn, title)
    if existing:
        return (existing["id"],
                f"Already on the list: #{existing['id']} “{existing['title']}”. "
                "Nothing added.", False)
    fields = {k: v for k, v in fields.items() if v not in ("", None)}
    task_id = db.add_task(conn, title, source=source, **fields)
    return task_id, f"Added #{task_id}: {title}", True


# ------------------------------------------------------------------------ CLI

SELFTEST = [
    # (text, plan offset, deadline offset, time, area, mins, priority, title)
    # Offsets are days from a fixed Tuesday. A BARE date is a plan; a date
    # behind "by" or "due" is a deadline. That distinction is the whole point
    # of the two columns, so most of these exist to hold it in place.
    ("pay the water bill", None, None, None, None, None, 0, "pay the water bill"),
    ("pay water bill friday", 3, None, None, None, None, 0, "pay water bill"),
    ("pay water bill by friday", None, 3, None, None, None, 0, "pay water bill"),
    ("pay water bill due friday", None, 3, None, None, None, 0, "pay water bill"),
    ("pay water bill tuesday by friday", 0, 3, None, None, None, 0, "pay water bill"),
    ("submit it by end of month", None, 22, None, None, None, 0, "submit it"),
    ("pay it by next friday", None, 10, None, None, None, 0, "pay it"),
    ("post it by 9/20", None, 12, None, None, None, 0, "post it"),
    # "by" that is not a deadline: the date must be what the "by" points at.
    ("call the vet by hand on tuesday", 0, None, None, None, None, 0,
     "call the vet by hand"),
    ("drop it by the pool", None, None, None, None, None, 0, "drop it by the pool"),

    ("pay water bill next friday", 10, None, None, None, None, 0, "pay water bill"),
    ("call the vet tomorrow", 1, None, None, None, None, 0, "call the vet"),
    ("call the vet today", 0, None, None, None, None, 0, "call the vet"),
    ("renew passport in 3 days", 3, None, None, None, None, 0, "renew passport"),
    ("renew passport in 2 weeks", 14, None, None, None, None, 0, "renew passport"),
    ("file taxes 2026-09-20", 12, None, None, None, None, 0, "file taxes"),
    ("file taxes sep 20", 12, None, None, None, None, 0, "file taxes"),
    ("file taxes 20 sep", 12, None, None, None, None, 0, "file taxes"),
    ("file taxes 20th september", 12, None, None, None, None, 0, "file taxes"),
    ("file taxes 9/20", 12, None, None, None, None, 0, "file taxes"),
    ("book the car in next week", 7, None, None, None, None, 0, "book the car in"),
    ("dentist tuesday", 0, None, None, None, None, 0, "dentist"),
    ("dentist wednesday", 1, None, None, None, None, 0, "dentist"),
    ("mow the lawn weekend", 4, None, None, None, None, 0, "mow the lawn"),
    ("call mum at 3pm", None, None, "15:00", None, None, 0, "call mum"),
    ("call mum tomorrow at 3:30pm", 1, None, "15:30", None, None, 0, "call mum"),
    ("call mum tomorrow 9am", 1, None, "09:00", None, None, 0, "call mum"),
    ("standup @0915", None, None, "09:15", None, None, 0, "standup"),
    ("standup at 15:45", None, None, "15:45", None, None, 0, "standup"),
    ("pay rent #money", None, None, None, "Money", None, 0, "pay rent"),
    ("pay rent #MONEY", None, None, None, "Money", None, 0, "pay rent"),
    ("book a tee time golf", None, None, None, "Golf", None, 0, "book a tee time"),
    ("ask the office about work", None, None, None, None, None, 0,
     "ask the office about work"),
    ("email the school ~20m", None, None, None, None, 20, 0, "email the school"),
    ("clear the garage ~2h", None, None, None, None, 120, 0, "clear the garage"),
    ("post the forms !", None, None, None, None, None, 1, "post the forms"),
    ("call the vet!", None, None, None, None, None, 0, "call the vet!"),
    ("pay water bill friday 3pm #money ~20m !", 3, None, "15:00", "Money", 20, 1,
     "pay water bill"),
    ("chase the invoice tuesday by friday #money ~10m", 0, 3, None, "Money", 10, 0,
     "chase the invoice"),
    ("ring the bank // ask for the arrears team", None, None, None, None, None, 0,
     "ring the bank"),
    ("submit the form eom", 22, None, None, None, None, 0, "submit the form"),
    ("submit the form end of month", 22, None, None, None, None, 0, "submit the form"),
    ("tidy up eow", 3, None, None, None, None, 0, "tidy up"),
]


def _selftest():
    # A fixed Tuesday, so "friday" and "next friday" have stable answers.
    today = datetime.date(2026, 9, 8)
    failures = 0
    for text, plan, deadline, time_, area, mins, prio, title in SELFTEST:
        cap = parse(text, today=today, use_model=False)
        offset = lambda n: ((today + datetime.timedelta(days=n)).isoformat()
                            if n is not None else None)
        problems = []
        # One date: the deadline when there is one (and then it is hard),
        # otherwise the bare day.
        want = offset(deadline if deadline is not None else plan)
        if cap.due_date != want:
            problems.append(f"due_date {cap.due_date!r} != {want!r}")
        if cap.hard != (deadline is not None):
            problems.append(f"hard {cap.hard!r} != {deadline is not None!r}")
        if cap.due_time != time_:
            problems.append(f"due_time {cap.due_time!r} != {time_!r}")
        if cap.area != area:
            problems.append(f"area {cap.area!r} != {area!r}")
        if cap.est_minutes != mins:
            problems.append(f"est_minutes {cap.est_minutes!r} != {mins!r}")
        if cap.priority != prio:
            problems.append(f"priority {cap.priority!r} != {prio!r}")
        if cap.title != title:
            problems.append(f"title {cap.title!r} != {title!r}")
        if problems:
            failures += 1
            print(f"FAIL  {text!r}")
            for problem in problems:
                print(f"        {problem}")

    # The notes case and the unresolved case are about behaviour, not fields.
    cap = parse("ring the bank // ask for the arrears team", today=today, use_model=False)
    if cap.notes != "ask for the arrears team":
        failures += 1
        print(f"FAIL  notes not split: {cap.notes!r}")

    cap = parse("pay the bill asap", today=today, use_model=False)
    if not cap.unresolved:
        failures += 1
        print("FAIL  'asap' should be reported as an unresolved date")

    cap = parse("sort out the insurance", today=today, use_model=False)
    if not cap.project_hint:
        failures += 1
        print("FAIL  'sort out ...' should be flagged as a project")

    cap = parse("call the vet", today=today, use_model=False)
    if cap.project_hint:
        failures += 1
        print(f"FAIL  'call the vet' should not be flagged: {cap.project_hint}")

    cap = parse("file taxes friday by tuesday", today=today, use_model=False)
    if not any("kept the deadline" in g for g in cap.guessed):
        failures += 1
        print("FAIL  a second day that was dropped should be said back")

    # The button words are a wire format. They must not drift.
    for word, expected in [("today", 0), ("tomorrow", 1), ("week", 7), ("month", 30),
                           ("weekend", 4)]:
        got = parse_date(word, today=today)
        want = (today + datetime.timedelta(days=expected)).isoformat()
        if got != want:
            failures += 1
            print(f"FAIL  button word {word!r} gave {got}, wanted {want}")

    total = len(SELFTEST) + 10
    if failures:
        print(f"\n{failures} of {total} failed.")
        return 1
    print(f"{total} cases passed.")
    return 0


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__)
        print("usage: python3 -m capture 'pay water bill friday 3pm #money ~20m'")
        print("       python3 -m capture --selftest")
        return 0
    if args[0] == "--selftest":
        return _selftest()

    cap = parse(" ".join(args), use_model=True)
    print(f"title       {cap.title}")
    print(f"due_date    {cap.due_date}")
    print(f"hard        {cap.hard}")
    print(f"due_time    {cap.due_time}")
    print(f"area        {cap.area}")
    print(f"est_minutes {cap.est_minutes}")
    print(f"priority    {cap.priority}")
    print(f"notes       {cap.notes}")
    print(f"read        {cap.read}")
    print(f"guessed     {cap.guessed}")
    print(f"unresolved  {cap.unresolved}")
    print(f"project     {cap.project_hint}")
    print(f"\n{cap.describe()}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
