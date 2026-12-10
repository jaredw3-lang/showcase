"""Bring in more training docs — Claude artifacts, Claude Project files, notes.

    python3 importer.py path/to/file.md [--save]     # CLI; prints what it found
    /import                                           # the same thing in the app

Artifacts come out as HTML even when they read like markdown, and Project files
are usually markdown, so both are accepted: HTML is flattened to text first.

A model sorts the content into the three things this app holds:
  pages      reference material (a Mobility or Flares tab) — kept as markdown
  workouts   a routine with blocks and dosed exercises — becomes a new program
             workout you can start and log, same as A and B
  learnings  dated lessons about your body

Nothing is written until you review it. Importing never EDITS the existing A/B
program — a doc that changes A or B comes in as a page, and the coach can turn
it into reviewed changes. That keeps the change history the only way the
program moves.

Without an API key, a markdown file still imports — as one page, verbatim.
"""
import datetime
import json
import os
import re
import sys
from html.parser import HTMLParser

import ai
import db

SCHEMA = {
    "type": "object",
    "properties": {
        "summary": {"type": "string", "description": "One sentence: what this document is"},
        "pages": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "body": {"type": "string", "description": "Markdown: ## / ### headings, - bullets, 1. lists, **bold**. Keep ALL the substance; drop only UI chrome."},
            },
            "required": ["title", "body"], "additionalProperties": False}},
        "workouts": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "code": {"type": "string", "description": "Short code, 1–4 chars, e.g. 'C', 'BACK', 'RUN'"},
                "name": {"type": "string"},
                "lede": {"type": "string"},
                "blocks": {"type": "array", "items": {
                    "type": "object",
                    "properties": {
                        "name": {"type": "string"},
                        "meta": {"type": "string", "description": "e.g. '~6 min' or '3 rounds · rest 90s'"},
                        "exercises": {"type": "array", "items": {
                            "type": "object",
                            "properties": {
                                "name": {"type": "string"},
                                "dose": {"type": "string", "description": "As written, in the style '3 × 8–10 ea', '45 sec', '30s / side'"},
                                "note": {"type": "string"},
                                "tag": {"type": "string", "enum": ["", "prev", "atg"], "description": "prev = injury-prevention/mobility work folded in; atg = loaded end-range (KneesOverToes) work"},
                                "pill": {"type": "string", "description": "Body-area tag like 'knee', 'neck', 'hip', 'ATG', or empty"},
                                "track": {"type": "string", "enum": ["load", "time", "none"], "description": "load = log weight+reps (strength sets, incl. bodyweight sets); time = timed WORK only (carries, planks, dips for time); none = warm-ups, stretches and mobility holds — anything not worth logging"},
                            },
                            "required": ["name", "dose", "note", "tag", "pill", "track"],
                            "additionalProperties": False}},
                    },
                    "required": ["name", "meta", "exercises"], "additionalProperties": False}},
            },
            "required": ["code", "name", "lede", "blocks"], "additionalProperties": False}},
        "learnings": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "learned_on": {"type": "string", "description": "YYYY-MM-DD if dated, else empty"},
                "title": {"type": "string"},
                "bullets": {"type": "array", "items": {"type": "string"}},
            },
            "required": ["learned_on", "title", "bullets"], "additionalProperties": False}},
    },
    "required": ["summary", "pages", "workouts", "learnings"],
    "additionalProperties": False,
}

PROMPT = """This is a training document someone saved from a Claude conversation or project.
Sort its content into the structure given.

- A WORKOUT is a routine meant to be performed: ordered blocks of exercises with doses.
  Only make one when the document actually lays out a session to do. A one-off
  modified session (e.g. "back-friendly session for today") is still a workout.
- A PAGE is reference material: explanations, principles, what to do in a flare,
  mobility notes. A tabbed document may yield several pages — one per topic.
- A LEARNING is a dated or clearly personal lesson ("X causes Y, Z fixes it").
- Every piece of substance should land somewhere exactly once. Don't invent content.

ALREADY IN THE APP (don't duplicate these — skip content that is only a copy of them):
{existing}

Source file: {name}

---
{text}
"""


class _Text(HTMLParser):
    """HTML -> readable text. Keeps block structure so headings and list items
    survive as lines; drops <style>/<script> entirely."""
    BLOCK = {"p", "div", "section", "li", "h1", "h2", "h3", "h4", "tr", "br", "summary", "details", "ul", "ol", "header"}

    def __init__(self):
        super().__init__()
        self.out, self.skip = [], 0

    def handle_starttag(self, tag, attrs):
        if tag in ("style", "script", "head"):
            self.skip += 1
        elif tag in self.BLOCK:
            self.out.append("\n")
            if tag in ("h1", "h2", "h3", "h4"):
                self.out.append("#" * int(tag[1]) + " ")
            elif tag == "li":
                self.out.append("- ")

    def handle_endtag(self, tag):
        if tag in ("style", "script", "head"):
            self.skip = max(0, self.skip - 1)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)


def to_text(raw, name=""):
    if name.lower().endswith((".html", ".htm")) or re.search(r"<(html|body|div|section)\b", raw[:5000], re.I):
        p = _Text()
        p.feed(raw)
        text = "".join(p.out)
        text = re.sub(r"[ \t]+", " ", text)
        text = re.sub(r"\n\s*\n\s*(\n\s*)+", "\n\n", text)
        return text.strip()
    return raw.strip()


def _existing(conn):
    lines = [f"- workout {w['code']}: {w['name']}" for w in db.list_workouts(conn)]
    lines += [f"- page: {p['title']}" for p in db.list_pages(conn)]
    lines += [f"- learning: {l['title']}" for l in db.list_learnings(conn)]
    return "\n".join(lines) or "(nothing)"


def extract(conn, raw, name=""):
    """-> result dict matching SCHEMA. Falls back to one verbatim page with no key."""
    text = to_text(raw, name)
    if not ai.available():
        title = os.path.splitext(os.path.basename(name))[0].replace("-", " ").replace("_", " ").title() or "Imported"
        return {"summary": "Imported verbatim (no API key, so it wasn't sorted).",
                "pages": [{"title": title, "body": text}], "workouts": [], "learnings": []}
    return ai.extract_json(PROMPT.format(existing=_existing(conn), name=name or "(pasted)",
                                         text=text[:150000]), SCHEMA)


def _slug(title):
    return re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:40] or "page"


def _code(conn, want):
    base = re.sub(r"[^A-Z0-9]", "", (want or "").upper())[:6] or "W"
    code, n = base, 2
    while db.get_workout(conn, code=code):
        code, n = f"{base}{n}", n + 1
    return code


def save(conn, result, pick=None, source=""):
    """Write the chosen parts. `pick` is a set like {"page:0", "workout:1"}; None = all.
    Returns a list of human-readable lines saying what was created."""
    def chosen(kind, i):
        return pick is None or f"{kind}:{i}" in pick

    made = []
    for i, p in enumerate(result.get("pages", [])):
        if not chosen("page", i):
            continue
        slug, n = _slug(p["title"]), 2
        base = slug
        while db.get_page(conn, slug):
            slug, n = f"{base}-{n}", n + 1
        pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS n FROM pages").fetchone()["n"]
        db.save_page(conn, slug, p["title"], p["body"], position=pos)
        made.append(f"Page: {p['title']}")

    for i, w in enumerate(result.get("workouts", [])):
        if not chosen("workout", i):
            continue
        code = _code(conn, w.get("code"))
        pos = conn.execute("SELECT COALESCE(MAX(position), 0) + 1 AS n FROM workouts").fetchone()["n"]
        wid = conn.execute("INSERT INTO workouts (code, name, lede, rotation, position) VALUES (?, ?, ?, 0, ?)",
                           (code, w["name"], w.get("lede", ""), pos)).lastrowid
        for bpos, b in enumerate(w.get("blocks", [])):
            bid = conn.execute("INSERT INTO blocks (workout_id, position, name, meta) VALUES (?, ?, ?, ?)",
                               (wid, bpos, b["name"], b.get("meta", ""))).lastrowid
            for epos, e in enumerate(b.get("exercises", [])):
                conn.execute(
                    "INSERT INTO exercises (block_id, position, name, dose, note, tag, pill, track) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (bid, epos, e["name"], e.get("dose", ""), e.get("note", ""), e.get("tag", ""),
                     e.get("pill", ""), e.get("track") or "none"))
        made.append(f"Workout {code}: {w['name']}")

    for i, l in enumerate(result.get("learnings", [])):
        if not chosen("learning", i):
            continue
        db.add_learning(conn, l["title"], "\n".join(l.get("bullets", [])),
                        learned_on=l.get("learned_on") or datetime.date.today().isoformat())
        made.append(f"Learning: {l['title']}")
    return made


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python3 importer.py FILE [--save]")
    path = sys.argv[1]
    with open(path, encoding="utf-8", errors="replace") as fh:
        raw = fh.read()
    conn = db.connect()
    result = extract(conn, raw, os.path.basename(path))
    print(json.dumps(result, indent=2, ensure_ascii=False))
    if "--save" in sys.argv:
        for line in save(conn, result, source=os.path.basename(path)):
            print("saved:", line)
        conn.commit()
