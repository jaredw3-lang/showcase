"""The small generative half of email scanning.

Four jobs, all narrow, and the app works without any of them available:

  find_commitments — reads a batch of email headers/snippets and says which
                     imply something you actually have to DO.
  find_completions — finds direct email evidence that an open task is done.
  parse_capture    — reads a date out of one line he typed, and ONLY when the
                     rules in capture.py could not. Ordinary input never gets
                     here, so adding a task stays free and instant.
  split_capture    — cuts a spoken brain dump into separate task lines.

Everything else is deterministic. A to-do list should not need a model to add a
task, which is why capture.py does the parsing and this file is its last resort
rather than its first move.

Costs are small because the input is subject lines and short snippets rather
than full message bodies, because the two email classifiers run on Haiku (see
CLASSIFY_MODEL), and because scheduled scans remember every reviewed message
instead of paying to classify the same window again.

The `cache_control` markers below are very likely NO-OPS and are left only for
the day a prompt grows past the threshold. Claude Opus 5 will not cache a
prefix shorter than 512 tokens and Haiku 4.5 will not cache one shorter than
4096; every system prompt in this file is 200-400 tokens, so nothing caches and
there is no error to tell you so. The README used to claim a 0.1x rate here.
It was wrong. `response.usage.cache_read_input_tokens` is the only way to know:
if it is 0 across repeated calls, nothing is being cached.

For new commitments, triage.py first uses Jev to reject ordinary mail. Haiku
therefore sees only the small uncertain/positive set that needs generated
titles, dates, areas, and rationales.
"""
import json
import os

import anthropic

import db

CAPTURE_MODEL = os.environ.get("LIFE_CAPTURE_MODEL", "claude-haiku-4-5")

# The two email classifiers run on Haiku, and that is a deliberate trade rather
# than a blanket cost cut. Both are bounded classification over short text --
# subject lines and 400-character snippets against a fixed rubric -- which is
# the shape Haiku is for, at a fifth of Opus's price. Haiku 4.5 does NOT accept
# the effort parameter; structured format is the only output_config below.
#
# The trade is real and worth watching: the thing that makes the Inbox usable
# is that it does NOT fill with "your statement is ready", and a weaker model
# is likelier to offer those. What protects it is not the model, it is
# dismissed_examples -- twenty examples of him saying no beat any amount of
# abstract instruction, and that feedback loop works the same on Haiku. If
# junk starts appearing, raise CLASSIFY_MODEL before rewriting the prompts.
CLASSIFY_MODEL = os.environ.get("LIFE_CLASSIFY_MODEL", "claude-haiku-4-5")

# Deliberately conservative. A to-do list that fills with "Your statement is
# ready" is worse than one that misses a few things — you stop reading it.
SYSTEM = """You read a batch of email summaries and identify genuine COMMITMENTS \
— things the person must actually do, that have a consequence if missed.

A commitment is something like: a bill with a due date, an appointment to attend \
or confirm, a form or document to return, an RSVP, a renewal or expiry, a \
delivery needing action, a reply someone is explicitly waiting on.

NOT commitments (never return these):
- marketing, newsletters, promotions, sales, "last chance", digests
- receipts and order confirmations with nothing left to do
- notifications that something already happened (payment posted, package delivered)
- social media, app notifications, automated reports
- anything where the only "action" is reading it

Rules:
- If a due date is stated or clearly implied, give it as YYYY-MM-DD. Otherwise null.
- Never invent a date. "Soon" is not a date.
- Write the title as an imperative the person would write themselves: \
"Pay Chase card", "Renew car registration", "RSVP to Dana's party".
- rationale: one short clause quoting what in the email implies the obligation.
- area: one of {areas}.
- Return an empty list if nothing qualifies. That is a normal, common answer."""\
    .replace("{areas}", ", ".join(db.AREAS))

SCHEMA = {
    "type": "object",
    "properties": {
        "commitments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string",
                            "description": "The id of the source email, copied exactly."},
                    "title": {"type": "string"},
                    "due_date": {"type": ["string", "null"]},
                    "area": {"type": "string", "enum": db.AREAS},
                    "rationale": {"type": "string"},
                },
                "required": ["ref", "title", "due_date", "area", "rationale"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["commitments"],
    "additionalProperties": False,
}


def _client():
    if not os.environ.get("ANTHROPIC_API_KEY"):
        raise RuntimeError("ANTHROPIC_API_KEY not set — email scanning is off.")
    return anthropic.Anthropic()


def find_commitments(emails, today, rejected=None, accepted=None, existing=None):
    """emails: [{id, from, subject, date, snippet}] → list of commitment dicts.

    The whole batch goes in one request: the model can tell a real bill from the
    third marketing email of the day partly by seeing them side by side.

    `rejected` and `accepted` are what he has actually decided before, and they
    matter more than the abstract definition above: the first six suggestions
    this ever produced were all declined. A rule cannot capture "not that kind of
    thing" as well as twenty examples of him saying no to it. `existing` stops
    the same commitment being offered twice when it arrives in two emails."""
    if not emails:
        return []

    lines = [f"Today is {today}."]
    if rejected:
        lines += ["", "HE DECLINED these — do not offer this kind of thing again:"]
        lines += [f"- {r['title']}" + (f"  ({r['source_desc']})" if r["source_desc"] else "")
                  for r in rejected]
    if accepted:
        lines += ["", "He ACCEPTED these — this is what he actually wants:"]
        lines += [f"- {r['title']}" for r in accepted]
    if existing:
        lines += ["", "Already on his list or awaiting his answer — do not repeat:"]
        lines += [f"- {t}" for t in existing]
    lines += ["", "EMAILS:"]
    for mail in emails:
        lines.append(f"---\nid: {mail['id']}\nfrom: {mail['from']}\n"
                     f"date: {mail['date']}\nsubject: {mail['subject']}\n"
                     f"snippet: {mail['snippet'][:400]}")

    response = _client().messages.create(
        model=CLASSIFY_MODEL,
        max_tokens=8000,
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
        system=[{"type": "text", "text": SYSTEM, "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": "\n".join(lines)}],
    )

    if response.stop_reason == "refusal":
        return []
    text = next((b.text for b in response.content if b.type == "text"), "")
    if not text:
        return []
    return json.loads(text).get("commitments", [])


# =====================================================================
# The second job: reading a date out of a capture that capture.py's rules
# could not. It runs ONLY on that residue -- an ordinary "pay rent friday"
# never reaches here -- so adding a task stays free, instant, and possible
# with no API key at all. See the ordering argument in capture.py.
# =====================================================================

CAPTURE_SYSTEM = """You are given one line a person typed to add a to-do, on a \
date you are told. Deterministic rules already tried and failed to read a date \
out of it, so your only job is the date, the time, and a cleaned-up title.

Rules:
- Never invent a date. If the line does not actually say when, return null. \
"Soon", "at some point" and "when I get a chance" are NOT dates. Returning null \
is a normal, common, correct answer.
- due_date is YYYY-MM-DD. due_time is HH:MM, 24-hour, and only if a time was stated.
- title: the same task with the date and time words removed, and nothing else \
changed. Keep his wording and his capitalisation. Do not make it more formal, \
do not expand abbreviations, do not add words.
- If you cannot improve on the line as a title, return it unchanged."""

CAPTURE_SCHEMA = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "due_date": {"type": ["string", "null"]},
        "due_time": {"type": ["string", "null"]},
    },
    "required": ["title", "due_date", "due_time"],
    "additionalProperties": False,
}


def parse_capture(text, today):
    """One line -> {title, due_date, due_time}, or {} if nothing could be read.

    Raises RuntimeError with no API key, like the rest of this file. The caller
    in capture.py catches everything: a capture must be saveable when the model
    is unreachable, so a failure here degrades to a task with no due date and a
    note saying which words were not understood.
    """
    if not (text or "").strip():
        return {}
    response = _client().messages.create(
        model=CAPTURE_MODEL,
        max_tokens=500,
        # Haiku 4.5 does not accept `effort`. Reading a date out of one short
        # line is exactly the cheap, bounded extraction it is for.
        output_config={"format": {"type": "json_schema", "schema": CAPTURE_SCHEMA}},
        system=[{"type": "text", "text": CAPTURE_SYSTEM,
                 "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": f"Today is {today}.\n\n{text}"}],
    )
    if response.stop_reason == "refusal":
        return {}
    body = next((b.text for b in response.content if b.type == "text"), "")
    return json.loads(body) if body else {}


# =====================================================================
# The third job: cutting one spoken brain dump into separate to-dos.
#
# It splits and nothing else. It does not read dates, areas or sizes -- each
# line it returns goes through capture.parse() exactly like anything typed by
# hand, so there is still one parser and one set of rules. That matters when it
# gets the split wrong: the failure is one task with a long title, which he can
# see and fix, rather than three tasks with dates nobody chose.
# =====================================================================

SPLIT_SYSTEM = """You are given one block of text a person spoke or typed while \
emptying their head. Cut it into separate to-dos.

Rules:
- Return each to-do in HIS OWN WORDS, including any "friday", "by the 20th", \
"at 3pm", "#money" or "~20m" that belongs to it. Something else parses those, \
so do not remove them and do not convert them into dates.
- Do not reword, do not make it more formal, do not expand abbreviations, do \
not add a verb that is not there. Copy his phrasing.
- One errand per item. "Call the vet and book a slot" is ONE item if it is one \
errand, TWO if they are plainly separate jobs.
- Keep a piece of context attached to the item it belongs to: "call the school, \
the number is on the fridge" stays together.
- If the whole text is a single to-do, return it as ONE item, unchanged.
- Never invent a to-do that is not there. Filler like "um", "ok so", "let me \
think" is not a task -- drop it."""

SPLIT_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "items": {"type": "string"}}},
    "required": ["items"],
    "additionalProperties": False,
}


def split_capture(text, today):
    """One dump -> ["call the vet friday", "pay the water bill by the 20th"].

    Returns [] when there is nothing useful to say, which the caller treats as
    "leave it as one task". Like parse_capture, this raises without an API key
    and the caller in capture.py catches everything -- a dump must still be
    saveable when the model is unreachable.
    """
    if not (text or "").strip():
        return []
    response = _client().messages.create(
        model=CAPTURE_MODEL,
        max_tokens=2000,
        # Haiku 4.5 does not accept `effort`. Cutting text at its seams is a
        # cheap classification job on the capture latency path.
        output_config={"format": {"type": "json_schema", "schema": SPLIT_SCHEMA}},
        system=[{"type": "text", "text": SPLIT_SYSTEM,
                 "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": f"Today is {today}.\n\n{text}"}],
    )
    if response.stop_reason == "refusal":
        return []
    body = next((b.text for b in response.content if b.type == "text"), "")
    if not body:
        return []
    items = json.loads(body).get("items", [])
    return [i.strip() for i in items if isinstance(i, str) and i.strip()]


# =====================================================================
# The fourth job: noticing that an email PROVES something on the list is
# already done. "Your payment of $84.20 to City Water has posted" means
# "Pay the water bill" can come off.
#
# It proposes and never writes. That asymmetry is deliberate and is the whole
# argument: a wrong new-task suggestion is noise sitting in an inbox, visible,
# one tap from gone. A wrong tick-off REMOVES something he still owes from the
# only screen he checks, and he never finds out it happened. The second is the
# exact failure this app exists to prevent, so the bar here is direct evidence
# about a SPECIFIC task, and silence otherwise.
# =====================================================================

COMPLETION_SYSTEM = """You are given a person's open to-do list and a batch of \
recent emails. Find the cases where an email is direct evidence that one of \
those specific to-dos is ALREADY DONE.

Only these count:
- a payment confirmation or receipt for the thing the task is about
- a booking, appointment or reservation confirmation for it
- a form, application or document confirmed as received or processed
- an explicit "we have completed / actioned / cancelled / renewed this"
- a reply from the person the task was to contact, showing contact was made

These do NOT count, and returning nothing is the normal, common, correct answer:
- a reminder, a due notice, a statement being ready, "action required"
- marketing that merely mentions the same company
- a payment SCHEDULED, pending, or set up but not taken
- anything about a DIFFERENT period, account or item than the task
- a vague or partial match on wording alone

Rules:
- task_id must be one of the ids you were given. Never invent one.
- If two tasks could match, return neither. Ambiguity is a reason to stay quiet.
- rationale: one short clause quoting the words in the email that prove it, so \
he can judge your reasoning without opening the email.
- Being wrong here removes real work from his list. When in any doubt, say \
nothing."""

COMPLETION_SCHEMA = {
    "type": "object",
    "properties": {
        "completed": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "ref": {"type": "string",
                            "description": "The id of the source email, copied exactly."},
                    "task_id": {"type": "integer",
                                "description": "The id of the open task it proves is done."},
                    "rationale": {"type": "string"},
                },
                "required": ["ref", "task_id", "rationale"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["completed"],
    "additionalProperties": False,
}


def find_completions(emails, open_tasks, today, rejected=None):
    """emails + [{id, title, area, due_date}] -> [{ref, task_id, rationale}].

    `rejected` is the completions he has said "not done" to before, which is the
    same lesson loop find_commitments uses and matters for the same reason: the
    abstract rules above cannot capture "a shipping notice is not me having done
    anything" as well as him saying no to one twice.
    """
    if not emails or not open_tasks:
        return []

    lines = [f"Today is {today}.", "", "HIS OPEN TO-DO LIST:"]
    for task in open_tasks:
        line = f"- id {task['id']}: {task['title']}"
        if task["area"]:
            line += f"  [{task['area']}]"
        if task["due_date"]:
            line += f"  (due {task['due_date']})"
        lines.append(line)

    if rejected:
        lines += ["", "He said these were NOT done — do not offer this kind again:"]
        lines += [f"- {r['title']}" + (f"  ({r['source_desc']})" if r["source_desc"] else "")
                  for r in rejected]

    lines += ["", "EMAILS:"]
    for mail in emails:
        lines.append(f"---\nid: {mail['id']}\nfrom: {mail['from']}\n"
                     f"date: {mail['date']}\nsubject: {mail['subject']}\n"
                     f"snippet: {mail['snippet'][:400]}")

    response = _client().messages.create(
        model=CLASSIFY_MODEL,
        max_tokens=4000,
        output_config={"format": {"type": "json_schema", "schema": COMPLETION_SCHEMA}},
        system=[{"type": "text", "text": COMPLETION_SYSTEM,
                 "cache_control": {"type": "ephemeral"}}],
        messages=[{"role": "user", "content": "\n".join(lines)}],
    )
    if response.stop_reason == "refusal":
        return []
    body = next((b.text for b in response.content if b.type == "text"), "")
    return json.loads(body).get("completed", []) if body else []
