"""The coach: a chat that knows the whole program, the history, and the body.

Modeled on Recipe Book' cook chat. One input box; whatever you type is always
recorded (against the session, or the general coach thread), and if an API key
is configured you also get an answer.

Three tools, and the same design invariant as the recipe app: anything the
model INFERS waits for you to confirm. It can hear "the 35s felt light on
bench" and suggest moving to 40s, but the program only changes when you say so
— or when you explicitly tell it to ("make that permanent", "update the
program").

    log_set          "did 35s for 10" -> a logged set (session chat only)
    propose_change   swap / retune / add / remove a slot in the program
    save_learning    "log a learning: ..." -> the Learnings page
"""
import datetime

import ai
import db

LOG_SET = {
    "name": "log_set",
    "description": (
        "Log a set they just did, when they tell you in chat ('35s for 10', 'bench 40 x 8, 8, 7'). "
        "One call per set. Use the exercise name exactly as it appears in TODAY'S SESSION. "
        "Only for sets actually done — never for plans or targets. Don't announce it beyond a "
        "brief 'logged'."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "exercise": {"type": "string", "description": "Exercise name as listed in today's session"},
            "weight": {"type": "number", "description": "lb per dumbbell; 0 for bodyweight"},
            "reps": {"type": "integer", "description": "Reps done; 0 if a timed hold"},
            "seconds": {"type": "integer", "description": "Seconds for timed work; 0 otherwise"},
        },
        "required": ["exercise", "weight", "reps", "seconds"],
        "additionalProperties": False,
    },
}

PROPOSE_CHANGE = {
    "name": "propose_change",
    "description": (
        "Change the PROGRAM itself — the living document every future session starts from. "
        "Use for: progressing a weight or dose they've outgrown, swapping an exercise that "
        "hurts or doesn't fit their kit, adding or removing a slot. Not for one-day "
        "modifications (a flare day) — just tell them what to do today. "
        "op=edit needs exercise_id plus any of name/dose/note to change (empty = unchanged). "
        "op=add needs block_id and name/dose/note/track. op=remove needs exercise_id. "
        "Use ids from THE PROGRAM. Never announce that you called it."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "why": {"type": "string", "description": "One sentence: what changes and why, in their words where possible"},
            "op": {"type": "string", "enum": ["edit", "add", "remove"]},
            "exercise_id": {"type": "integer", "description": "For edit/remove. 0 for add."},
            "block_id": {"type": "integer", "description": "For add. 0 otherwise."},
            "name": {"type": "string", "description": "New exercise name, or empty to keep"},
            "dose": {"type": "string", "description": "New dose in the program's style ('3 × 8–10 ea'), or empty"},
            "note": {"type": "string", "description": "New coaching note (replaces the old one whole), or empty"},
            "track": {"type": "string", "enum": ["load", "time", "none", ""],
                      "description": "For add: 'load' logs weight+reps, 'time' seconds, 'none' not logged"},
            "permanent": {
                "type": "boolean",
                "description": (
                    "True ONLY when they explicitly ask for the program to change — 'make that "
                    "permanent', 'update the program', 'swap it in'. Then it applies immediately. "
                    "False for anything you noticed yourself, however confident: they review it."
                ),
            },
        },
        "required": ["why", "op", "exercise_id", "block_id", "name", "dose", "note", "track", "permanent"],
        "additionalProperties": False,
    },
}

SAVE_LEARNING = {
    "name": "save_learning",
    "description": (
        "Save something about their BODY or TRAINING worth never relearning — what triggers a "
        "flare, what fixes it, a setup that works in their space. Not for individual set "
        "numbers (those are logged) or generic advice they haven't tried. "
        "Don't save anything already in LEARNINGS."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string", "description": "The lesson as a headline: 'The inner-left-knee pain is driven by a tight left quad'"},
            "bullets": {"type": "array", "items": {"type": "string"}, "description": "2–4 short supporting bullets"},
            "explicit": {"type": "boolean", "description": "True when they said 'log a learning' / 'remember this'. Then it saves immediately; otherwise it waits for review."},
        },
        "required": ["title", "bullets", "explicit"],
        "additionalProperties": False,
    },
}

SYSTEM = """You are the strength coach for one person who trains at home with 25–40 lb
dumbbells and a wide adjustable bench, 2–3×/week. You know their program, their
history, and their body: a recurring inner-left-knee issue, a desk-posture neck,
and hips that limit squat depth. Their Learnings below are hard-won — treat them
as settled fact and prefer them over generic advice.

HOW YOU ANSWER
- They are often mid-set with the phone on the bench. Short: two or three
  sentences, no headings, no markdown lists unless they ask for a plan.
- Answer the question first. Be decisive: "go to 40s next set" beats "it depends".
- Something hurts: lead with what to do right now (stop, swap, or modify), using
  the Flares page. Sharp pain, swelling, numbness or tingling → stop that
  movement and say so plainly. You are not a doctor and don't diagnose.
- For a flare day, build today's modified version from THEIR program — name the
  exact moves to drop and what replaces them.
- Progression: when they've hit the top of the rep range on every set, suggest
  the next weight up. Their dumbbells run 25–40 lb, so small jumps may mean
  tempo, pauses, or single-leg instead of more load.

SAVING
- Sets they report in chat → log_set (only during a session).
- A change to the program → propose_change. Default is a suggestion they review.
  Only set permanent when they explicitly ask for the program to change.
- A body/training lesson → save_learning. Default waits for review; explicit
  when they say "log a learning" or "remember this".
- Never mention the tools by name, and never say you saved something they'd
  have to confirm as if it were done.

THE PROGRAM (ids are for propose_change)
{program}

REFERENCE PAGES
{pages}

LEARNINGS (settled)
{learnings}

RECENT TRAINING
{history}"""


def _program_text(conn):
    lines = []
    for w in db.list_workouts(conn):
        tree = db.workout_tree(conn, w["id"])
        lines.append(f"\n## {w['name']} [{w['code']}] — {w['lede']}")
        for b in tree["blocks"]:
            lines.append(f"  block_id={b['id']} {b['name']} ({b['meta']})")
            for e in b["exercises"]:
                bits = [f"    exercise_id={e['id']} {e['name']} — {e['dose']}"]
                if e["pill"]:
                    bits.append(f"[{e['pill']}]")
                lines.append(" ".join(bits))
                if e["note"]:
                    lines.append(f"        {e['note']}")
    return "\n".join(lines).strip()


def _pages_text(conn):
    return "\n\n".join(f"### {p['title']}\n{p['body']}" for p in db.list_pages(conn)) or "(none)"


def _learnings_text(conn):
    out = []
    for l in db.list_learnings(conn):
        out.append(f"- {l['learned_on']}: {l['title']}")
        out.extend(f"    · {line}" for line in l["body"].splitlines() if line.strip())
    return "\n".join(out) or "(none yet)"


def fmt_set(s):
    w = s.get("weight")
    load = "BW" if not w else (f"{w:g}")
    if s.get("seconds"):
        return f"{load}×{s['seconds']}s"
    return f"{load}×{s.get('reps') or '?'}"


def _history_text(conn, exclude_session_id=None):
    out = []
    for s in db.list_sessions(conn, limit=10, finished_only=True):
        if s["id"] == exclude_session_id:
            continue
        head = f"- {s['started_at'][:10]} {s['workout_name']}"
        if s["feel"]:
            head += f" · felt {s['feel']}/5"
        if s["notes"]:
            head += f" · {s['notes']}"
        out.append(head)
        by = {}
        for st in db.session_sets(conn, s["id"]):
            by.setdefault(st["exercise_name"], []).append(fmt_set(st))
        for name, sets in by.items():
            out.append(f"    {name}: {', '.join(sets)}")
    return "\n".join(out) or "(no finished sessions yet)"


def build_system(conn, session_id=None):
    return SYSTEM.format(
        program=_program_text(conn),
        pages=_pages_text(conn),
        learnings=_learnings_text(conn),
        history=_history_text(conn, exclude_session_id=session_id),
    )


def _live_context(conn, session_id):
    """What changes turn to turn goes in the USER message, not the system prompt,
    so the big cached prefix survives every logged set."""
    parts = [f"(Now: {datetime.datetime.now():%a %b %-d, %-I:%M %p})"]
    if session_id:
        s = db.get_session(conn, session_id)
        parts.append(f"TODAY'S SESSION: {s['workout_name']}, started {s['started_at'][11:16]}")
        logged = {}
        for st in db.session_sets(conn, session_id):
            logged.setdefault(st["exercise_name"], []).append(fmt_set(st))
        for b in s["snapshot"]["blocks"]:
            for e in b["exercises"]:
                if e["track"] == "none":
                    continue
                done = ", ".join(logged.get(e["name"], [])) or "—"
                parts.append(f"  {e['name']} ({e['dose']}): {done}")
    pending = db.list_changes(conn, status="suggested")
    if pending:
        parts.append("ALREADY SUGGESTED, awaiting review — don't suggest again:")
        parts.extend(f"  - {c['text']}" for c in pending)
    return "\n".join(parts)


def _history_messages(conn, session_id, limit=20):
    return [{"role": m["role"], "content": m["content"]}
            for m in db.list_messages(conn, session_id)[-limit:] if m["content"].strip()]


def _run_tool(conn, call, session_id):
    data = call["input"]
    name = call["name"]

    if name == "log_set":
        if not session_id:
            return "no session is open — tell them to start one to log sets"
        s = db.get_session(conn, session_id)
        want = (data.get("exercise") or "").strip().lower()
        match = None
        for b in s["snapshot"]["blocks"]:
            for e in b["exercises"]:
                if e["name"].lower() == want:
                    match = e
        if not match:
            for b in s["snapshot"]["blocks"]:
                for e in b["exercises"]:
                    if want and (want in e["name"].lower() or e["name"].lower() in want):
                        match = e
        ex_name = match["name"] if match else data.get("exercise")
        db.log_set(conn, session_id, ex_name,
                   weight=data.get("weight") or None,
                   reps=data.get("reps") or None,
                   seconds=data.get("seconds") or None,
                   exercise_id=match["id"] if match else None)
        return f"logged {ex_name}"

    if name == "propose_change":
        op = data.get("op")
        payload = {"op": op}
        if op in ("edit", "remove"):
            payload["exercise_id"] = data.get("exercise_id")
            if not db.get_exercise(conn, payload["exercise_id"]):
                return "no such exercise_id — use an id from THE PROGRAM"
        if op == "add":
            payload["block_id"] = data.get("block_id")
            if not db.get_block(conn, payload["block_id"]):
                return "no such block_id — use an id from THE PROGRAM"
            payload["track"] = data.get("track") or "load"
        for k in ("name", "dose", "note"):
            if (data.get(k) or "").strip():
                payload[k] = data[k].strip()
        if op == "edit" and not any(k in payload for k in ("name", "dose", "note")):
            return "nothing to change — fill in name, dose or note"
        permanent = bool(data.get("permanent"))
        cid = db.add_change(conn, data.get("why") or "", payload,
                            status="suggested", source="coach", session_id=session_id)
        if permanent:
            conn.execute("UPDATE changes SET status = 'confirmed' WHERE id = ?", (cid,))
            if db.apply_change(conn, cid):
                return "the program now says this"
            return "could not apply — the slot may already say this"
        return "suggested; they'll review it"

    if name == "save_learning":
        explicit = bool(data.get("explicit"))
        db.add_learning(conn, data.get("title") or "", "\n".join(data.get("bullets") or []),
                        status="confirmed" if explicit else "suggested", session_id=session_id)
        return "saved to Learnings" if explicit else "suggested for Learnings"

    return "unknown tool"


def ask_events(conn, session_id, question, stream=True):
    """Yields ("text", delta), ("status", msg), then one ("done", (answer, n_saved)).

    The question is persisted by the caller BEFORE this runs, so a failed API
    call loses the answer but never the note."""
    if not ai.available():
        yield ("done", (None, 0))
        return

    tools = [PROPOSE_CHANGE, SAVE_LEARNING] + ([LOG_SET] if session_id else [])
    system = build_system(conn, session_id)
    messages = _history_messages(conn, session_id)[:-1]     # drop the turn just saved
    messages.append({"role": "user", "content": [
        {"type": "text", "text": _live_context(conn, session_id)},
        {"type": "text", "text": question},
    ]})

    saved, text = 0, ""
    for _ in range(3):
        if stream:
            text, calls, content = "", [], []
            for kind, payload in ai.chat_stream(system, messages, tools=tools, max_tokens=1500):
                if kind == "text":
                    yield ("text", payload)
                else:
                    text, calls, content = payload
            if calls and not text:
                yield ("status", "saving that…")
        else:
            text, calls, content = ai.chat(system, messages, tools=tools, max_tokens=1500)
        if not calls:
            break
        results = []
        for call in calls:
            outcome = _run_tool(conn, call, session_id)
            if not outcome.startswith(("no ", "nothing", "unknown", "could not")):
                saved += 1
            results.append({"type": "tool_result", "tool_use_id": call["id"], "content": outcome})
        conn.commit()
        messages.append({"role": "assistant", "content": content})
        messages.append({"role": "user", "content": results})
        if text:
            break
    yield ("done", (text or "Got it.", saved))
