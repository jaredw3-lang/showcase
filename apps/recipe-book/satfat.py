"""Saturated fat per serving, in grams.

For anyone trying to lower LDL cholesterol. Saturated fat
is the dietary lever that moves LDL most, far more than the cholesterol in food
itself, so it's the number worth putting on every recipe.

Same honesty rules as calories.py, and the same three sources:

  site       the publisher printed saturatedFatContent and we captured it
  estimated  a model read the ingredient list and worked it out
  manual     typed in by hand (read off a label, say) — never overwritten

Stored as a TOTAL for the whole recipe plus the serving count it was divided
by, so changing the yield on a recipe changes the per-serving figure without a
new estimate. Nothing here writes to the database; `db.set_satfat` does.
"""
import os
import re

import ai

# AHA guidance for people trying to lower LDL: under 5-6% of calories from
# saturated fat, about 13g a day on 2,000 calories. The page shows each serving
# against it, and flags a serving that uses half the day or more.
DAILY_TARGET_G = 13
HIGH_PER_SERVING_G = DAILY_TARGET_G / 2

# Accuracy tier, not the cheap one: this number steers a health goal, and the
# cheap model's itemized grams were off by 2-4x on cheese in testing.
MODEL = os.environ.get("SATFAT_MODEL", ai.EXTRACTION_MODEL)

PROMPT = """Estimate the SATURATED FAT in this dish from its ingredients, in grams.

{title}
{servings_line}

INGREDIENTS
{ingredients}

List every ingredient that contributes saturated fat, with the grams it adds to
the WHOLE recipe as written. The code adds them up and divides by the servings,
so do not total or divide yourself. Skip ingredients that add essentially none.

Read the ingredient lines exactly as written. A product named in the line is the
product used: "light coconut milk" is light (about 30g saturated fat per 13.5oz
can), not full-fat (about 60-75g per can); "nonfat yogurt" has none; "2% milk"
is not whole milk. Use standard values (USDA-style) for each ingredient at the
quantity given.

Rough reference values, to keep you calibrated:
- butter 7g per tablespoon; ghee 8g/tbsp; coconut oil 12g/tbsp
- olive oil 2g/tbsp; neutral oils (canola, avocado) about 1g/tbsp
- full-fat canned coconut milk about 15g per 1/3 cup
- heavy cream 3.5g/tbsp; sour cream 1.5g/tbsp; whole milk 4.5g/cup
- parmesan about 1g per tablespoon grated; cheddar/mozzarella 5-6g per ounce;
  soft goat cheese about 4g per ounce; feta about 4g per ounce
- 80/20 ground beef about 7g per 4oz raw; ribeye about 9g per 4oz;
  chicken thigh with skin 3g, skinless breast under 1g per 4oz
- salmon about 1.5g per 4oz; one egg 1.6g; avocado about 3g whole;
  most nuts 1-2g per ounce; beans, grains and vegetables near zero

Rules:
- Ingredients "to taste", "for garnish", or "optional ... for serving" count for
  little; include a modest drizzle of oil "for serving", not a cup.
- Frying oil and marinades: count only what ends up on the plate.
- A dressing, sauce or dip is served by the spoonful, a loaf or tray is 8-12
  servings; if you have to choose a yield, report it in servings_assumed.
- If an ingredient is vague ("1 bag kale"), assume a normal supermarket size.

`notes` is one short line naming the ingredient that contributes most of the
saturated fat — that's what tells the cook what to swap.
"""

SCHEMA = {
    "type": "object",
    "properties": {
        "items": {"type": "array", "items": {
            "type": "object",
            "properties": {"ingredient": {"type": "string"},
                           "sat_fat_g": {"type": "number"}},
            "required": ["ingredient", "sat_fat_g"],
            "additionalProperties": False}},
        "servings_assumed": {"type": "integer"},
        "confident": {"type": "boolean"},
        "notes": {"type": "string"},
    },
    "required": ["items", "servings_assumed", "confident", "notes"],
    "additionalProperties": False,
}


def estimate(recipe):
    """recipe dict -> {total, servings, per_serving, notes, confident}.

    Raises ai.AIError if it can't be done; a recipe with no ingredients has no
    honest figure, and saying so beats inventing one."""
    ingredients = recipe.get("ingredients") or []
    if not ingredients:
        raise ai.AIError("No ingredients on this recipe to estimate from.")

    servings = recipe.get("servings_count")
    servings_line = (f"It serves {servings}." if servings else
                     "The number of servings isn't recorded — judge a sensible "
                     "one from the quantities and report it in servings_assumed.")
    kind = recipe.get("meal_type")
    if kind == "component":
        servings_line += (" This is filed as an EXTRA — a dressing, sauce, rub or "
                          "dip. Portion it in spoonfuls.")
    elif kind == "side":
        servings_line += " This is a side dish, so portions are smaller than a main."
    elif kind == "dessert":
        servings_line += " This is a dessert — a loaf or tray is many servings."

    out = ai.extract_json(
        PROMPT.format(title=recipe.get("title") or "",
                      servings_line=servings_line,
                      ingredients="\n".join(f"- {i}" for i in ingredients)),
        SCHEMA, max_tokens=6000, model=MODEL)

    # The model itemizes; the code does the arithmetic. Asked for a total and a
    # per-serving figure directly, the cheap model contradicted itself (notes
    # saying 18.7g, answer 8g) — adding up a list can't.
    used = servings or out.get("servings_assumed") or 0
    items = [i for i in out.get("items") or []
             if isinstance(i.get("sat_fat_g"), (int, float)) and i["sat_fat_g"] >= 0]
    total = sum(i["sat_fat_g"] for i in items)
    if not used:
        raise ai.AIError("Couldn't work out a saturated fat figure.")
    notes = (out.get("notes") or "").strip()
    if items and total > 0:
        top = max(items, key=lambda i: i["sat_fat_g"])
        notes = (f"Mostly {top['ingredient']}: about {top['sat_fat_g']:g}g of the "
                 f"{total:.0f}g in the whole recipe.")
    return {"total": round(float(total), 1), "servings": used,
            "per_serving": round(float(total) / used, 1),
            "notes": notes,
            "confident": bool(out.get("confident"))}


def from_jsonld(node):
    """Saturated fat per serving (grams) from a schema.org Recipe node, or None.

    Sites write "3 g", "3.5g", "3 grams" or a bare number, per serving by
    convention. Unparseable or implausible values are dropped: the page shows a
    published figure as fact, so a wrong one is worse than none."""
    nutrition = node.get("nutrition") if isinstance(node, dict) else None
    if not isinstance(nutrition, dict):
        return None
    raw = nutrition.get("saturatedFatContent")
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
    else:
        text = str(raw).lower()
        if "mg" in text:
            return None
        m = re.search(r"(\d+(?:\.\d+)?)", text)
        if not m:
            return None
        value = float(m.group(1))
    if not (0 <= value <= 150):
        return None
    return round(value, 1)



DISH_PROMPT = """One person's dinner, described in a few words:

{text}

Estimate the saturated fat (grams) and calories in ONE person's typical
portion of exactly this. Read the words as given: "half a burrito" is half,
"a slice of pizza" is one slice, "salad with no cheese" has no cheese. A
restaurant portion is a restaurant portion. Use the reference values below.

- butter 7g sat fat/tbsp; cheese 5-6g/oz; cream 3.5g/tbsp
- burger with cheese (restaurant) 15-20g; plain burger 8-10g
- pizza slice (cheese) about 5g; pepperoni about 6-7g
- chicken burrito with cheese and sour cream 12-16g; no dairy 4-6g
- pad thai or fried rice (restaurant) 4-8g; sushi roll 1-3g
- steak 8oz 15-20g; salmon fillet 2-3g; grilled chicken breast 1-2g

`notes` is one short line naming what drives the figure."""

DISH_SCHEMA = {
    "type": "object",
    "properties": {"satfat_g": {"type": "number"}, "calories": {"type": "integer"},
                   "notes": {"type": "string"}},
    "required": ["satfat_g", "calories", "notes"],
    "additionalProperties": False,
}


def estimate_dish(text):
    """A dinner that isn't a recipe ("burrito out", "leftover pizza, 2 slices")
    -> {satfat_g, calories, notes} for one person. Raises ai.AIError."""
    text = (text or "").strip()
    if not text:
        raise ai.AIError("Nothing to estimate.")
    out = ai.extract_json(DISH_PROMPT.format(text=text), DISH_SCHEMA,
                          max_tokens=3000, model=MODEL)
    sf = out.get("satfat_g")
    if not isinstance(sf, (int, float)) or sf < 0:
        raise ai.AIError("Couldn't estimate that dish.")
    return {"satfat_g": round(float(sf), 1), "calories": out.get("calories") or None,
            "notes": (out.get("notes") or "").strip()}
