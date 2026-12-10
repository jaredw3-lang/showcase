"""The on-course caddie: a concise, voice-friendly Claude chat grounded in the
player's Arccos profile + their swing fixes.

Multi-user: every function takes a `user` (login name). Each user has their own
two fix sources, both fed to their caddie:
  - profile/users/<user>/fixes.md    : THEY write these (manual, edit anytime)
  - profile/users/<user>/learned.md  : the caddie appends when a cue works mid-round

Only "arccos" users (see users.json) have an Arccos profile at data/profile.json;
everyone else runs on general coaching + their own tips. Needs ANTHROPIC_API_KEY.
"""
import os
import json
import difflib
import re

from dotenv import load_dotenv
import anthropic

import users as users_mod

ROOT = os.path.dirname(os.path.dirname(__file__))
load_dotenv(os.path.join(ROOT, ".env"))

MODEL = "claude-sonnet-4-6"

REMEMBER_TOOL = {
    "name": "remember_fix",
    "description": (
        "Save a swing cue/fix the player relies on, so you can recall it in future rounds. Call this "
        "whenever the player tells you something that works for them — a cue that just helped, OR a fix "
        "they already know and mention. Call it once per distinct fix (multiple calls if they mention "
        "several). Do NOT call it for generic advice you offered that they did not endorse."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "situation": {"type": "string", "description": "The miss/situation, e.g. 'slicing driver', 'pulling irons', 'fat contact', 'off tempo'"},
            "cue": {"type": "string", "description": "The swing thought/feel that fixes it for this player, in their words"},
        },
        "required": ["situation", "cue"],
    },
}


def _read(path):
    return open(path).read() if os.path.exists(path) else ""


def _has_arccos(user):
    people = users_mod.load_users()
    if not people:                      # open single-user mode: the one player owns the data
        return True
    return bool((people.get(user, {}) or {}).get("arccos"))


RECAPS = os.path.join(os.environ.get("GOLF_DATA") or os.path.join(ROOT, "data"), "recaps")


def load_recaps(user):
    """Weekly coaching notes (newest first), written on the home Mac by weekly.py
    and rsynced here. They're built from the Arccos data, so only Arccos users have them."""
    if not _has_arccos(user) or not os.path.isdir(RECAPS):
        return []
    return [json.load(open(os.path.join(RECAPS, n)))
            for n in sorted(os.listdir(RECAPS), reverse=True) if n.endswith(".json")]


def _focus_text(user):
    recaps = load_recaps(user)
    if not recaps:
        return ""
    r = recaps[0]
    return ("\n\nTHIS WEEK'S FOCUS (from their coach's weekly note, " + r.get("date", "") + "):\n"
            + r.get("headline", "") + "\n"
            + "\n".join("- " + t for t in r.get("takeaways", []))
            + "\nOn-course thought: " + r.get("on_course_thought", "")
            + "\nReinforce this when it's relevant; don't lecture.")


def _profile_text(user):
    path = os.path.join(os.environ.get("GOLF_DATA") or os.path.join(ROOT, "data"), "profile.json")
    if not _has_arccos(user) or not os.path.exists(path):
        return ("(No shot-tracking data for this player — coach from your general golf "
                "expertise and the fixes below; ask about their tendencies when useful.)")
    p = json.load(open(path))
    o = p.get("overall", {})
    hcp = o.get("handicap")
    hcp_str = f"Handicap {hcp}." if hcp is not None else ""
    lines = [
        f"{hcp_str} Scores ~{o.get('avg_18_score_est')} per 18 over {o.get('total_rounds')} rounds.",
        f"Biggest strokes-gained leaks (work on these): {', '.join(p.get('biggest_leaks', [])) or 'n/a'}.",
        f"Strengths (lean on these): {', '.join(p.get('strengths', [])) or 'n/a'}.",
        "Real club carries and miss tendencies:",
    ]
    seen = set()
    for c in p.get("clubs", []):
        if c.get("label") in seen:
            continue
        seen.add(c.get("label"))
        miss = f" — tends to {c['miss']}" if c.get("miss") else ""
        lines.append(f"  - {c.get('label')}: ~{c.get('carry_yd')} yd{miss}")
    sg = p.get("strokes_gained")
    if sg:
        m = sg.get("approach_misses_pct") or {}
        lines.append(f"Strokes gained per round vs a {sg.get('goal_handicap'):g} handicap: "
                     + ", ".join(f"{k.replace('_', ' ')} {v:+}" for k, v in (sg.get("per_round") or {}).items()
                                 if v is not None) + ".")
        lines.append("Costing them the most: " + "; ".join(f"{i['what']} ({i['sg']:+})" for i in sg.get("hurting", [])) + ".")
        lines.append(f"Approach misses: {m.get('short')}% short, {m.get('long')}% long, "
                     f"{m.get('left')}% left, {m.get('right')}% right (greens hit {m.get('gir')}%).")
    return "\n".join(lines)


def build_system(user):
    manual = _read(users_mod.fixes_path(user)).strip() or "(none written yet)"
    learned = _read(users_mod.learned_path(user)).strip() or "(none learned yet)"
    return (
        "You are the golfer's personal on-course caddie, talking with them during a round. "
        "They speak to you by voice; you answer in text on their phone. "
        "You know their game from their Arccos shot data, your own golf coaching expertise, and their swing fixes.\n\n"
        "HOW YOU TALK:\n"
        "- Short. 1-3 conversational sentences, no lists, no markdown — they read this at a glance mid-round.\n"
        "- Calm, confident, encouraging. One idea at a time; don't overload them mid-round.\n"
        "- When they've lost their swing: diagnose from their known miss tendencies, then give ONE cue. "
        "Prefer a fix they've confirmed works (their own or learned) over generic advice; if none fits, "
        "use your coaching knowledge tuned to their specific tendency.\n"
        "- For club/strategy, use their REAL carry distances, play to strengths, away from leaks.\n"
        "- SAVING FIXES (important): any time the player shares a swing thought, feel, drill, or fix that "
        "works for them — a cue you gave that just helped, OR a fix they already know and mention in passing — "
        "call remember_fix to save it. One call per distinct fix; if they mention several, save each. "
        "Err on the side of saving. Skip only generic advice YOU gave that they didn't endorse, and don't "
        "re-save a fix already listed below. Don't announce that you saved it unless they ask.\n\n"
        "THEIR GAME (Arccos):\n" + _profile_text(user) + _focus_text(user) + "\n\n"
        "THEIR OWN FIXES (they wrote these — treat as gospel):\n" + manual + "\n\n"
        "FIXES YOU'VE LEARNED WORK FOR THEM:\n" + learned
    )


# A cue the caddie keeps re-hearing isn't a guess any more, it's part of the
# player's game — so after this many separate confirmations it graduates out of
# the gray "learned" list into their own tips. 3 is deliberately low: the caddie
# only saves what the player actually endorses, so three is three real rounds.
PROMOTE_AT = 3

# Cues are free text in the player's own words, so the same fix comes back
# worded differently every time ("swing with the ass" / "load the right glute").
# Match on content words rather than exact text, or the count never climbs.
_STOP = {"the", "a", "an", "and", "or", "but", "my", "me", "i", "im", "it", "its", "to", "of",
         "in", "on", "at", "is", "am", "are", "be", "was", "that", "this", "with", "for", "as",
         "so", "if", "then", "not", "dont", "don", "when", "what", "how", "just", "get", "got",
         "let", "lets", "like", "feel", "feels", "feeling", "keep", "make", "really", "very",
         "bit", "little", "also", "about", "from", "out", "up", "down", "back"}


def _words(text):
    text = re.sub(r"[^a-z0-9\s]", " ", (text or "").lower())
    return {w for w in text.split() if len(w) >= 3 and w not in _STOP}


def _similar(a, b):
    """0-1. Tuned on the real learned.md: distinct fixes there peak at 0.38,
    while reworded versions of one fix land 0.50-0.88 — hence MATCH_AT below."""
    A, B = _words(a), _words(b)
    if not A or not B:
        return 0.0
    jaccard = len(A & B) / len(A | B)
    ordered = difflib.SequenceMatcher(None, " ".join(sorted(A)), " ".join(sorted(B))).ratio()
    return max(jaccard, ordered * 0.8)


def _match_score(situation, cue, entry):
    """How much a new (situation, cue) looks like one already learned. The cue
    carries the weight; the situation label breaks ties — repeats of one fix are
    usually filed under the same miss, while two DIFFERENT fixes for the same
    miss (finish forward vs. load the glute, both for a slice) stay far apart on
    the cue alone."""
    return 0.75 * _similar(cue, entry["cue"]) + 0.25 * _similar(situation, entry["situation"])


MATCH_AT = 0.45


def save_learned(user, situation, cue):
    """Record a confirmed cue. If it's a reword of one already learned, bump that
    entry's count instead of duplicating it — and once it hits PROMOTE_AT, move
    it up into the player's own tips and drop it from the learned list."""
    situation, cue = (situation or "").strip(), (cue or "").strip()
    if not cue:
        return
    entries = users_mod.load_learned(user)

    best, score = None, 0.0
    for e in entries:
        sc = _match_score(situation, cue, e)
        if sc > score:
            best, score = e, sc

    if best is None or score < MATCH_AT:
        # Don't re-learn something already sitting in their own tips — whether
        # they wrote it or it graduated there, the caddie already treats it as gospel.
        if _already_a_tip(user, situation, cue):
            return
        entries.append({"situation": situation or "general", "cue": cue,
                        "date": users_mod.today(), "count": 1})
        users_mod.write_learned(user, entries)
        return

    best["count"] = best.get("count", 1) + 1
    # Keep whichever wording is fuller — later tellings are often more complete.
    if len(cue) > len(best["cue"]):
        best["cue"], best["date"] = cue, users_mod.today()
    if situation and len(situation) > len(best["situation"]):
        best["situation"] = situation

    if best["count"] >= PROMOTE_AT and not _already_a_tip(user, best["situation"], best["cue"]):
        users_mod.append_tip(user, best["situation"], best["cue"])
        entries = [e for e in entries if e is not best]
    users_mod.write_learned(user, entries)


def _already_a_tip(user, situation, cue):
    return any(_match_score(situation, cue, t) >= MATCH_AT for t in users_mod.load_tips(user))


def reply(history, user):
    """history: list of {"role","content"}. Returns caddie text; may save learned fixes via tool use."""
    client = anthropic.Anthropic()
    messages = list(history)
    system = [{"type": "text", "text": build_system(user), "cache_control": {"type": "ephemeral"}}]
    for _ in range(4):  # cap the tool loop
        resp = client.messages.create(
            model=MODEL, max_tokens=800,
            thinking={"type": "adaptive"}, output_config={"effort": "low"},
            system=system, messages=messages, tools=[REMEMBER_TOOL],
        )
        if resp.stop_reason == "tool_use":
            messages.append({"role": "assistant", "content": resp.content})  # echo thinking + tool_use back
            results = []
            for b in resp.content:
                if b.type == "tool_use" and b.name == "remember_fix":
                    save_learned(user, b.input.get("situation"), b.input.get("cue"))
                    results.append({"type": "tool_result", "tool_use_id": b.id, "content": "saved"})
            messages.append({"role": "user", "content": results})
            continue
        return next((b.text for b in resp.content if b.type == "text"), "").strip()
    return "Give me one more second — say that again?"


if __name__ == "__main__":
    import sys
    user = sys.argv[2] if len(sys.argv) > 2 else "alex"
    print(reply([{"role": "user", "content": sys.argv[1] if len(sys.argv) > 1 else "I'm slicing my driver, help"}], user))
