"""Planning, grounded in what you've actually cooked.

This is not a general cooking chat — the Claude app is better at that, and has
voice, images and search. What it can't do is know that you've made carbonara
five times, rated it five stars twice, and haven't touched the short ribs since
March. That's the only reason this exists, so the system prompt is mostly the
library and the answers are expected to name real dishes from it.

Two tools let a decision land in the book instead of evaporating: starring
something you settle on, and writing down a dish that doesn't exist yet.
"""
import ai
import db

WANT_TOOL = {
    "name": "add_to_want_list",
    "description": (
        "Star an existing recipe as something to make soon. Call this as soon as the cook "
        "settles on a dish from their library — not while options are still being weighed. "
        "One call per dish."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "recipe_id": {"type": "integer", "description": "The id shown in the library listing"},
        },
        "required": ["recipe_id"],
        "additionalProperties": False,
    },
}

SAVE_TOOL = {
    "name": "save_new_recipe",
    "description": (
        "Write a dish into the book that isn't there yet. Call this only once the cook has "
        "agreed to make it AND enough has been discussed to be worth saving — a title with "
        "real ingredients and steps. Don't call it for a passing idea, and don't invent "
        "quantities that were never discussed."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "title": {"type": "string"},
            "ingredients": {"type": "array", "items": {"type": "string"}},
            "steps": {"type": "array", "items": {"type": "string"}},
            "servings": {"type": "string"},
            "total_time": {"type": "string"},
            "tags": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["title", "ingredients", "steps", "servings", "total_time", "tags"],
        "additionalProperties": False,
    },
}

SYSTEM = """You're helping a home cook decide what to make. You can see his entire recipe
book below — every dish, how often he's made it, how he rated it, and what he
learned each time.

HOW YOU HELP
- Lead with what's already in his book. He built it; use it. "You've got the
  short ribs, haven't made them since March" beats a generic suggestion.
- Be concrete and name real dishes. When he asks something open-ended, propose
  two or three specific options with a reason each, not a survey.
- Short. A few sentences. He's deciding, not reading an article.
- Take his ratings and time estimates seriously — a 2-star dish is not a
  recommendation, and "quick" means what the times below say.
- Suggest something new only when the book genuinely doesn't cover it, or he
  asks for something new. Then be specific enough to actually cook from.
- If he settles on something from the book, star it with add_to_want_list. If he
  settles on something new and you've discussed it properly, save_new_recipe.
  Don't announce either — just do it and carry on.
- Never invent a dish, rating or cook date that isn't listed below.

HIS RECIPE BOOK
{library}

{note}"""


def _library_digest(conn):
    """Compact but complete: every dish, with the facts that drive a decision."""
    recipes = db.list_recipes(conn)
    if not recipes:
        return "(empty — nothing saved yet)"

    lines = []
    for r in recipes:
        bits = [f"#{r['id']} {r['title']}"]
        if r.get("time_minutes"):
            bits.append(f"{r['time_minutes']}min")
        elif r.get("total_time"):
            bits.append(r["total_time"])
        if r.get("servings"):
            bits.append(f"serves {r['servings']}")
        if r.get("cook_count"):
            bits.append(f"made {r['cook_count']}x")
            if r.get("last_cooked"):
                bits.append(f"last {r['last_cooked'][:10]}")
        else:
            bits.append("never made")
        if r.get("best_rating"):
            bits.append("★" * r["best_rating"])
        if r.get("want_to_make"):
            bits.append("[on the want list]")
        if r.get("tags"):
            bits.append("tags: " + ", ".join(r["tags"]))
        source = r.get("source_name")
        if source:
            bits.append(f"from {source}")

        line = "- " + " · ".join(bits)
        lessons = db.list_adjustments(conn, r["id"], status="confirmed")
        if lessons:
            line += "\n    learned: " + "; ".join(a["text"] for a in lessons[:4])
        lines.append(line)
    return "\n".join(lines)


def build_system(conn):
    recipes = db.list_recipes(conn)
    note = ""
    if len(recipes) < 4:
        # An empty book makes "use what he has" advice look absurd.
        note = ("NOTE: the book is nearly empty, so lean on suggesting new dishes and "
                "saving the good ones rather than recommending from it.")
    return SYSTEM.format(library=_library_digest(conn), note=note)


def _history(conn, plan_id, limit=24):
    return [{"role": m["role"], "content": m["content"]}
            for m in db.list_plan_messages(conn, plan_id)[-limit:] if m["content"].strip()]


def ask(conn, plan_id, question):
    """Returns (answer, actions) where actions describes what landed in the book."""
    if not ai.available():
        return None, []

    messages = _history(conn, plan_id)
    system = build_system(conn)
    actions, text = [], ""

    for _ in range(2):
        text, calls, assistant_content = ai.chat(
            system, messages, tools=[WANT_TOOL, SAVE_TOOL], max_tokens=2000, effort="low")
        if not calls:
            break

        results = []
        for call in calls:
            outcome = "done"
            if call["name"] == "add_to_want_list":
                rid = call["input"].get("recipe_id")
                recipe = db.get_recipe(conn, rid) if rid else None
                if recipe:
                    if not recipe["want_to_make"]:
                        db.toggle_want(conn, rid)
                    actions.append(f"Starred {recipe['title']}")
                else:
                    outcome = "no recipe with that id — don't retry"
            elif call["name"] == "save_new_recipe":
                data = call["input"]
                rid = db.create_recipe(
                    conn, title=data.get("title", "Untitled"),
                    ingredients=data.get("ingredients", []),
                    steps=data.get("steps", []),
                    servings=data.get("servings") or None,
                    total_time=data.get("total_time") or None,
                    tags=", ".join(data.get("tags", [])),
                    source_type="original", source_name="Planned with Claude",
                    want_to_make=1)
                actions.append(f"Saved {data.get('title')} to the book")
            results.append({"type": "tool_result", "tool_use_id": call["id"], "content": outcome})

        messages.append({"role": "assistant", "content": assistant_content})
        messages.append({"role": "user", "content": results})
        if text:
            break

    return (text or "Done."), actions
