"""Turn a pasted Claude conversation into recipes and lessons.

Runs in both directions, because the same paste box serves both:

  FORWARD  — a planning chat ("tonight we're doing a pizza party") becomes one or
             more NEW original recipes. One conversation routinely yields several
             dishes: dough, sauce, two pizzas, a salad. The review screen splits
             them and you pick which to keep.

  BACKWARD — a past cooking chat becomes questions and SUGGESTED adjustments
             against an existing recipe. This is the backfill that motivated the
             whole app.

The single most important thing in this file is the negative-result rule in the
prompt. "I tried less salt and it was worse" must never become an instruction to
use less salt. A repository that confidently states the wrong thing is worse than
one that stays quiet, so every extracted lesson carries a verbatim quote as
evidence and lands as status='suggested' regardless.
"""
import ai
import db

CATEGORIES = ["produce", "dairy", "meat", "seafood", "pantry", "spices",
              "bakery", "frozen", "other"]

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": ["planning", "cooking", "mixed"]},
        "summary": {"type": "string"},
        "recipes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string"},
                    "servings": {"type": "string"},
                    "total_time": {"type": "string"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                    "ingredients": {"type": "array", "items": {"type": "string"}},
                    "ingredients_structured": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "qty": {"type": "string"},
                                "unit": {"type": "string"},
                                "item": {"type": "string"},
                                "category": {"type": "string", "enum": CATEGORIES},
                            },
                            "required": ["qty", "unit", "item", "category"],
                            "additionalProperties": False,
                        },
                    },
                    "steps": {"type": "array", "items": {"type": "string"}},
                    "notes": {"type": "string"},
                },
                "required": ["title", "servings", "total_time", "tags", "ingredients",
                             "ingredients_structured", "steps", "notes"],
                "additionalProperties": False,
            },
        },
        "adjustments": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "kind": {"type": "string",
                             "enum": ["substitution", "technique", "timing",
                                      "seasoning", "equipment"]},
                    "dish": {"type": "string"},
                    "evidence": {"type": "string"},
                },
                "required": ["text", "kind", "dish", "evidence"],
                "additionalProperties": False,
            },
        },
        "questions": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "answer": {"type": "string"},
                },
                "required": ["question", "answer"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["kind", "summary", "recipes", "adjustments", "questions"],
    "additionalProperties": False,
}

PROMPT = """Below is a conversation between a home cook and an AI assistant. Pull out
what belongs in his permanent recipe book.

CLASSIFY the conversation:
- "planning" — deciding what to make. Produces new recipes.
- "cooking"  — cooking something and troubleshooting. Produces lessons.
- "mixed"    — both.

RECIPES. Include a recipe for every distinct dish the conversation settles on
making. A single planning conversation often yields several — dough, sauce, two
toppings, a salad are FOUR recipes, not one. Split them. Only include a dish that
was actually decided on; skip ideas that were floated and dropped.
- `ingredients` is the display list, one line each, as a cook would write it.
- `ingredients_structured` is index-aligned with it: split each line into qty,
  unit, item and a shopping category. Use "" for qty/unit when there isn't one
  ("salt to taste" -> qty:"", unit:"", item:"salt"). This feeds a shopping list,
  so `item` should be what you'd look for in a store: "yellow onion", not
  "onion, finely diced".
- Leave "" for servings/total_time/notes if the conversation doesn't say. Never
  invent quantities or times that weren't discussed — an empty field is fine, a
  fabricated one is not.

ADJUSTMENTS — the lessons worth keeping. This is where care matters most.

Record something ONLY when the conversation shows it WORKED or is a stated
preference. For each one, `evidence` must be a short VERBATIM quote from the
conversation that supports it. If you cannot quote support, do not record it.

Critically: a NEGATIVE result is not an instruction.
  "I tried less salt and it was worse"  -> do NOT record "use less salt".
     Record "don't cut the salt" ONLY if he actually concludes that; otherwise
     record nothing.
  "Should I use bread flour?" "You could"  -> record nothing. That's a
     suggestion neither tried nor adopted.
  "Bread flour made the crust much better" -> record "use bread flour".

Advice the assistant offered but the cook never endorsed or tried is NOT an
adjustment. When in doubt, leave it out — he reviews these before any is applied,
and a short accurate list is worth far more than a long speculative one.

`dish` names which dish each lesson belongs to, matching a recipe title above
when it's one of them.

QUESTIONS — the things he actually asked, each with a one-or-two-sentence version
of the answer he got. Skip pleasantries and anything he didn't ask.

CONVERSATION:
---
{text}
---"""


def extract(text):
    """Pasted conversation -> structured result. Raises ai.AIError on failure."""
    text = (text or "").strip()
    if not text:
        raise ai.AIError("Nothing pasted.")
    # Long conversations are fine — Opus 5 has a 1M context window — but a
    # runaway paste is more likely a mistake than a genuine transcript.
    if len(text) > 400_000:
        raise ai.AIError("That's enormous — paste one conversation at a time.")

    result = ai.extract_json(PROMPT.format(text=text), SCHEMA, max_tokens=16000)
    return _clean(result)


INGREDIENT_SCHEMA = {
    "type": "object",
    "properties": {
        "ingredients": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "qty": {"type": "string"},
                    "unit": {"type": "string"},
                    "item": {"type": "string"},
                    "category": {"type": "string", "enum": CATEGORIES},
                },
                "required": ["qty", "unit", "item", "category"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["ingredients"],
    "additionalProperties": False,
}

INGREDIENT_PROMPT = """Split each ingredient line into quantity, unit, item and shopping
category. Return exactly one object per line, in the same order — the result is
index-aligned with the input, so never merge, split, reorder or skip a line.

Use "" for qty and unit when there isn't one ("salt to taste" -> qty:"", unit:"",
item:"salt"). `item` should be what you'd look for in a shop: "yellow onion",
not "onion, finely diced". Keep brand or variety when it matters for buying
("San Marzano tomatoes", "bread flour").

LINES:
{lines}"""


def parse_ingredients(lines):
    """Display strings -> structured parts, index-aligned. Used to make a
    hand-typed recipe shopping-list-ready for about a cent."""
    lines = [l for l in (lines or []) if l.strip()]
    if not lines:
        return []
    numbered = "\n".join(f"{i+1}. {l}" for i, l in enumerate(lines))
    result = ai.extract_json(INGREDIENT_PROMPT.format(lines=numbered),
                            INGREDIENT_SCHEMA, max_tokens=4000, model=ai.CHEAP_MODEL)
    parsed = result.get("ingredients", [])
    # Alignment is the whole contract — if it drifted, the data is useless and
    # a wrong pairing is worse than none.
    if len(parsed) != len(lines):
        raise ai.AIError(
            f"Parsed {len(parsed)} ingredients from {len(lines)} lines — skipping "
            "rather than pairing them up wrongly.")
    return parsed


def _clean(result):
    """Drop empties and anything unsupported by evidence. Belt and braces: the
    prompt already asks for this, but a schema can't enforce judgement."""
    result.setdefault("recipes", [])
    result.setdefault("adjustments", [])
    result.setdefault("questions", [])

    result["recipes"] = [r for r in result["recipes"] if (r.get("title") or "").strip()]
    for r in result["recipes"]:
        r["ingredients"] = [i for i in r.get("ingredients", []) if i.strip()]
        r["steps"] = [s for s in r.get("steps", []) if s.strip()]
        r["tags"] = [t for t in r.get("tags", []) if t.strip()]
        # Keep the two ingredient lists aligned; drop the structure if they drifted.
        if len(r.get("ingredients_structured", [])) != len(r["ingredients"]):
            r["ingredients_structured"] = []

    result["adjustments"] = [
        a for a in result["adjustments"]
        if (a.get("text") or "").strip() and (a.get("evidence") or "").strip()
    ]
    result["questions"] = [
        q for q in result["questions"] if (q.get("question") or "").strip()
    ]
    return result


EXTRAS_PROMPT = """A shopping list. Split this into individual items — it may be one thing or
a dozen, comma-separated, on separate lines, or written as a sentence.

For each: `qty` and `unit` if given (else ""), `item` as you'd look for it in a
shop, and a `category` for which part of the shop it's in. Non-food is fine and
common on a list like this — paper towels, foil, bin bags, batteries — put those
in "other". Keep brands and specifics if given ("Diet Coke", not "soda").

Don't invent quantities that aren't there, and don't merge two different things
into one item.

LIST:
{text}"""


def parse_extras(text):
    """Free text -> [{qty, unit, item, category}]. Raises ai.AIError on failure."""
    text = (text or "").strip()
    if not text:
        return []
    return ai.extract_json(EXTRAS_PROMPT.format(text=text),
                           INGREDIENT_SCHEMA, max_tokens=3000, model=ai.CHEAP_MODEL).get("ingredients", [])


# ------------------------------------------------- free-text amendments

ADJUST_SCHEMA = {
    "type": "object",
    "properties": {
        "understood": {"type": "boolean"},
        "changes": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "text": {"type": "string"},
                    "kind": {"type": "string", "enum": db.ADJUSTMENT_KINDS},
                    "removes": {"type": "string"},
                    "adds_item": {"type": "string"},
                    "adds_qty": {"type": "string"},
                    "adds_unit": {"type": "string"},
                    "adds_category": {"type": "string", "enum": CATEGORIES},
                    "step_index": {"type": "integer"},
                    "step_revision": {"type": "string"},
                },
                "required": ["text", "kind", "removes", "adds_item", "adds_qty",
                             "adds_unit", "adds_category", "step_index",
                             "step_revision"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["understood", "changes"],
    "additionalProperties": False,
}

ADJUST_PROMPT = """Someone typed a change they want made to a recipe they own. Turn it into
structured edits this app can apply.

THE RECIPE
{recipe}

WHAT THEY WROTE
{text}

Rules:
- ONE entry in `changes` per ingredient added or removed. "Add carrots and
  celery" is TWO entries, because each edits the ingredient list separately.
- A step rewrite is its own entry. `step_index` is the step's number as listed
  above (1-based); `step_revision` must be the COMPLETE new text of that step,
  not just the added clause, because it replaces the step wholesale. Keep every
  instruction the original step had and weave the change in where it belongs.
- Use "" for any field that doesn't apply, and 0 for step_index when the entry
  isn't a step rewrite. Never invent a quantity they didn't give.
- `text` is a short human description of that one edit, for the change log.
- If you cannot tell what they want changed, set understood=false and return no
  changes. A wrong edit to someone's recipe is worse than none."""


def structure_adjustment(recipe, text):
    """Free text -> {"understood": bool, "changes": [change dicts]}.

    The manual note box takes prose, but `apply_adjustment` needs structure —
    an ingredient_change or a step revision — and silently does nothing without
    it. That gap is what let "add 2 carrots and 2 celery" be confirmed, reported
    as done, and never touch the recipe.

    `understood` and an empty `changes` are DIFFERENT states and the caller must
    tell them apart: the first means the recipe already reads that way (asking
    twice), the second means the request couldn't be read as a concrete edit.
    Collapsing them is how "already done" gets reported as a failure.
    """
    lines = "\n".join(f"{i}. {s}" for i, s in enumerate(recipe.get("steps") or [], 1))
    body = ("Ingredients:\n" + "\n".join(f"- {i}" for i in recipe.get("ingredients") or [])
            + "\n\nSteps:\n" + lines)
    result = ai.extract_json(
        ADJUST_PROMPT.format(recipe=body, text=text.strip()),
        ADJUST_SCHEMA, max_tokens=4000)
    understood = bool(result.get("understood"))
    out = []
    for c in result.get("changes") or []:
        if not isinstance(c, dict):
            continue
        # Drop anything that carries no actual edit — an entry with neither an
        # ingredient nor a step revision is exactly the sticky note this exists
        # to prevent.
        has_ingredient = (c.get("removes") or "").strip() or (c.get("adds_item") or "").strip()
        idx = c.get("step_index") or 0
        has_step = idx and (c.get("step_revision") or "").strip()
        if has_ingredient or has_step:
            out.append(c)
    return {"understood": understood, "changes": out if understood else []}
