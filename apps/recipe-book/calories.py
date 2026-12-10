"""Calories per serving.

Two sources, kept apart on purpose:

  site       the publisher printed a figure and we captured it verbatim
  estimated  a model read the ingredient list and worked it out

The second is worth roughly ±20-30%, which is useful for "is this a 400 or an
800 calorie dinner" and useless for anything stricter. The UI labels them
differently for that reason — mixing a printed figure with a guess and showing
both as plain numbers would make the honest one untrustworthy too.

Nothing here writes to the database; `db.set_calories` does, so the two sources
land in exactly the same shape.
"""
import json

import ai

PROMPT = """Estimate the calories in this dish from its ingredients.

{title}
{servings_line}

INGREDIENTS
{ingredients}

Work out the TOTAL calories for the whole recipe as written, then divide by a
sensible number of servings.

WHAT A SERVING IS. This is where these go wrong, so be careful:
- A dressing, vinaigrette, sauce, dip, marinade, rub or spice mix is served in
  spoonfuls, not bowls. A serving is about 2 tablespoons of dressing or sauce,
  1/4 cup of a dip like hummus. A cup of olive oil in a vinaigrette recipe is
  around 2000 calories of DRESSING, which is perhaps 8-10 servings — never one.
- A loaf, cake, tray or pan of something is 8-12 servings, not one.
- A marinade is mostly left in the bowl. Count roughly a third of it as eaten.
- If the recipe plainly makes a batch to keep, say so with servings_assumed and
  divide by it.
A per-serving figure above about 1200 calories is nearly always this mistake —
if you land there, check whether you've divided by the right thing.

How to be useful here:
- Use standard values for what's actually listed, and read the quantities as
  given — "1/4 cup olive oil" is about 480 calories and dominates a salad.
- Ingredients listed "to taste", "for garnish", or "for serving" contribute
  little; don't inflate the total with them.
- Where something is a marinade, a dredge, or a frying medium, only a fraction
  is eaten. Count what ends up on the plate, not what went in the pan.
- If an ingredient is vague ("1 bag kale"), assume a normal supermarket size.
- Ignore anything that isn't food (cheesecloth, parchment, skewers).

Return whole numbers. `notes` is one short line naming whatever dominates the
count or whatever you had to assume — that's what makes the estimate checkable.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "total_calories": {"type": "integer"},
        "per_serving": {"type": "integer"},
        "servings_assumed": {"type": "integer"},
        "confident": {"type": "boolean"},
        "notes": {"type": "string"},
    },
    "required": ["total_calories", "per_serving", "servings_assumed",
                 "confident", "notes"],
    "additionalProperties": False,
}


def estimate(recipe):
    """recipe dict -> {total, per_serving, servings, notes, confident}.

    Raises ai.AIError if it can't be done. A recipe with no ingredients can't be
    estimated at all, and saying so beats inventing a number."""
    ingredients = recipe.get("ingredients") or []
    if not ingredients:
        raise ai.AIError("No ingredients on this recipe to estimate from.")

    servings = recipe.get("servings_count")
    servings_line = (f"It serves {servings}." if servings else
                     "The number of servings isn't recorded — judge a sensible "
                     "one from the quantities and report it in servings_assumed.")
    # The library already knows a dressing from a dinner. Telling the model saves
    # it inferring that from the title, which is where the batch-as-one-serving
    # mistake comes from.
    kind = recipe.get("meal_type")
    if kind == "component":
        servings_line += (" This is filed as an EXTRA — a dressing, sauce, rub or "
                          "dip that goes on other food. Portion it in spoonfuls.")
    elif kind == "side":
        servings_line += " This is a side dish, so portions are smaller than a main."
    elif kind == "dessert":
        servings_line += " This is a dessert — a loaf or tray is many servings."

    out = ai.extract_json(
        PROMPT.format(title=recipe.get("title") or "",
                      servings_line=servings_line,
                      ingredients="\n".join(f"- {i}" for i in ingredients)),
        SCHEMA, max_tokens=3000, model=ai.CHEAP_MODEL)

    per = out.get("per_serving") or 0
    total = out.get("total_calories") or 0
    used = servings or out.get("servings_assumed") or 0
    if not per and total and used:
        per = round(total / used)
    if not total and per and used:
        total = per * used
    if not per:
        raise ai.AIError("Couldn't work out a per-serving figure.")
    return {"total": total or None, "per_serving": per,
            "servings": used or None, "notes": (out.get("notes") or "").strip(),
            "confident": bool(out.get("confident"))}


def from_jsonld(node):
    """Pull a published calorie figure out of a schema.org Recipe node.

    Sites write it as "431 kcal", "431 calories", or a bare number, and it is
    per serving by convention. Returns None rather than guessing when the field
    is missing or unparseable — a wrong published figure is worse than none,
    because the UI presents it as fact."""
    import re
    nutrition = node.get("nutrition") if isinstance(node, dict) else None
    if not isinstance(nutrition, dict):
        return None
    raw = nutrition.get("calories")
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        value = int(raw)
    else:
        m = re.search(r"(\d[\d,]*)", str(raw))
        if not m:
            return None
        value = int(m.group(1).replace(",", ""))
    # Per-serving figures live in the low hundreds to low thousands. Anything
    # outside that is a whole-recipe total mislabelled, or a parse of the wrong
    # number entirely.
    if not (10 <= value <= 5000):
        return None
    return value
