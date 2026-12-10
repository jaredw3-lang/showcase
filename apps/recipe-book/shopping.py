"""Turn a set of recipes into one shopping list.

Deliberately dumb about arithmetic. Quantities are summed when the units agree,
converted within a single system (g↔kg, oz↔lb, tsp↔tbsp↔cup), and shown side by
side when they don't — "400 g + 1 lb" rather than a single number implying a
precision that would be wrong. You're standing in a shop, not doing chemistry,
and a list you can't trust is worse than one that makes you do one sum.

Two things that would otherwise make the list useless:

  COMPONENT RECIPES. Making pizza means dough, sauce and two pizzas, and the
  pizza's ingredients include "1 dough ball". A list telling you to buy pizza
  dough while you're making it from scratch two recipes over is nonsense, so
  anything naming another selected recipe is dropped.

  UNSTRUCTURED RECIPES. Anything typed by hand has display strings but no parsed
  quantities. Those are listed verbatim under their own heading rather than
  silently dropped — an unparsed line you can still read beats a missing one.
"""
import re

# Store-walk order, roughly perimeter-first.
AISLES = ["produce", "bakery", "meat", "seafood", "dairy", "frozen",
          "pantry", "spices", "other"]

# Within a family, everything converts to the base unit. Across families it
# doesn't convert at all — that's the point.
FAMILIES = {
    "metric_mass":   {"g": 1, "gram": 1, "grams": 1, "kg": 1000, "kilogram": 1000, "kilograms": 1000},
    "imperial_mass": {"oz": 1, "ounce": 1, "ounces": 1, "lb": 16, "lbs": 16, "pound": 16, "pounds": 16},
    "metric_volume": {"ml": 1, "milliliter": 1, "milliliters": 1, "l": 1000, "liter": 1000, "liters": 1000},
    "imperial_volume": {"tsp": 1, "teaspoon": 1, "teaspoons": 1,
                        "tbsp": 3, "tablespoon": 3, "tablespoons": 3,
                        "cup": 48, "cups": 48},
}
BASE_UNIT = {"metric_mass": "g", "imperial_mass": "oz",
             "metric_volume": "ml", "imperial_volume": "tsp"}
# Reported back in friendlier units once the total is big enough.
ROLLUP = {
    "metric_mass":   [(1000, "kg")],
    "imperial_mass": [(16, "lb")],
    "metric_volume": [(1000, "l")],
    "imperial_volume": [(48, "cup"), (3, "tbsp")],
}


def _family(unit):
    unit = (unit or "").strip().lower().rstrip(".")
    for name, table in FAMILIES.items():
        if unit in table:
            return name, table[unit]
    return None, None


def _number(qty):
    """'1 1/2' or '0.5' or '2' -> float. None when it isn't a number at all."""
    text = (qty or "").strip()
    if not text:
        return None
    text = (text.replace("½", " 1/2").replace("¼", " 1/4").replace("¾", " 3/4")
                .replace("⅓", " 1/3").replace("⅔", " 2/3"))
    total, found = 0.0, False
    for token in text.split():
        if re.fullmatch(r"\d+/\d+", token):
            num, den = token.split("/")
            total += int(num) / int(den); found = True
        elif re.fullmatch(r"\d+(?:\.\d+)?", token):
            total += float(token); found = True
    return total if found else None


def _tidy(value):
    if abs(value - round(value)) < 0.01:
        return str(int(round(value)))
    return f"{value:.2f}".rstrip("0").rstrip(".")


def _render(family, amount, unit):
    """Base-unit total -> the friendliest way to say it."""
    if family is None:
        return f"{_tidy(amount)} {unit}".strip()
    for factor, label in ROLLUP.get(family, []):
        if amount >= factor and abs(amount / factor - round(amount / factor, 2)) < 0.5:
            return f"{_tidy(amount / factor)} {label}"
    return f"{_tidy(amount)} {BASE_UNIT[family]}"


def _key(item):
    """Normalised name for grouping. 'Yellow Onions' and 'yellow onion' are one line."""
    text = (item or "").strip().lower()
    text = re.sub(r"[^a-z0-9 ]", "", text)
    text = re.sub(r"\s+", " ", text).strip()
    if text.endswith("es") and len(text) > 4:
        text = text[:-2]
    elif text.endswith("s") and not text.endswith("ss") and len(text) > 3:
        text = text[:-1]
    return text


def build(recipes, extras=()):
    """`extras` are ad-hoc items you added yourself. They're merged into the same
    aisles rather than parked in a separate block — you walk the shop once, and a
    list that makes you check two places for the dairy aisle isn't a list."""
    titles = {_key(r["title"]) for r in recipes}
    # Also match the head noun, so "Pizza Dough (4 balls)" catches "pizza dough".
    title_words = {t for t in titles}

    groups, unparsed = {}, []

    for recipe in recipes:
        display = recipe.get("ingredients") or []
        parsed = recipe.get("ingredients_structured") or []

        if len(parsed) != len(display) or not parsed:
            for line in display:
                unparsed.append({"text": line, "recipe": recipe["title"]})
            continue

        for line, struct in zip(display, parsed):
            item = (struct.get("item") or "").strip()
            if not item:
                unparsed.append({"text": line, "recipe": recipe["title"]})
                continue

            key = _key(item)
            # Drop components made from another recipe on this list.
            if key in title_words or any(key in t or t in key for t in title_words if len(t) > 6):
                continue

            entry = groups.setdefault(key, {
                "name": item, "category": struct.get("category") or "other",
                "totals": {}, "loose": [], "recipes": set(),
            })
            entry["recipes"].add(recipe["title"])

            amount = _number(struct.get("qty"))
            unit = (struct.get("unit") or "").strip()
            if amount is None:
                entry["loose"].append(line if not unit else f"{unit}".strip())
                continue

            family, factor = _family(unit)
            bucket = family or f"count:{unit.lower()}"
            entry["totals"][bucket] = entry["totals"].get(bucket, 0.0) + amount * (factor or 1)
            if family is None:
                entry.setdefault("units", {})[bucket] = unit

    aisles = {}
    for entry in groups.values():
        parts = []
        for bucket, amount in entry["totals"].items():
            if bucket.startswith("count:"):
                parts.append(_render(None, amount, entry.get("units", {}).get(bucket, "")))
            else:
                parts.append(_render(bucket, amount, None))
        # More than one part means incompatible units — show them rather than
        # inventing a conversion between systems.
        quantity = " + ".join(parts)
        if not quantity and entry["loose"]:
            quantity = "as needed"

        aisles.setdefault(entry["category"], []).append({
            "name": entry["name"],
            "quantity": quantity,
            "recipes": sorted(entry["recipes"]),
            "split": len(parts) > 1,
        })

    # ad-hoc items, kept whole — they were typed, not derived
    for extra in extras or ():
        aisles.setdefault(extra.get("category") or "other", []).append({
            "name": extra.get("item") or extra["text"],
            "quantity": " ".join(p for p in (extra.get("qty"), extra.get("unit")) if p),
            "recipes": [],
            "split": False,
            "extra_id": extra["id"],
            "done": bool(extra.get("done")),
            "text": extra["text"],
        })

    ordered = {}
    for aisle in AISLES:
        if aisle in aisles:
            ordered[aisle] = sorted(aisles[aisle],
                                    key=lambda x: (x.get("done", False), x["name"].lower()))
    for aisle in aisles:                       # anything with an unexpected category
        if aisle not in ordered:
            ordered[aisle] = sorted(aisles[aisle],
                                    key=lambda x: (x.get("done", False), x["name"].lower()))

    return {
        "aisles": ordered,
        "unparsed": unparsed,
        "recipes": [r["title"] for r in recipes],
        "count": sum(len(v) for v in ordered.values()),
    }


def as_text(title, aisles, recipes=()):
    """The saved list as one block of plain text, for pasting somewhere else.

    Plain text and not a file download or a link: the destinations people
    actually want are Messages, Notes, and an email to whoever is doing the shop
    instead of you, and all three take a paste. A .csv would open a spreadsheet
    on a phone, and a link would need this instance to be reachable from
    wherever they read it, which it deliberately isn't.

    Ticks travel as [ ] / [x] rather than being dropped or filtered out. Half a
    list is a different list, and someone continuing your shop needs to know
    what's already in the trolley. Aisle order is the on-screen order, which is
    the order you walk the shop — so a paste is still a route, not an inventory.
    """
    lines = [title]
    if recipes:
        lines.append(", ".join(recipes))

    for aisle, items in aisles.items():
        lines.append("")
        lines.append(aisle.upper())
        for item in items:
            box = "[x]" if item.get("done") else "[ ]"
            said = " ".join(p for p in (item.get("quantity"), item.get("name")) if p)
            # Which dishes wanted it, which is the whole value of sending this to
            # someone else. Manual items say "added by you" on screen to tell
            # them apart from recipe ones; in a paste that distinction is noise.
            if item.get("source") != "manual" and item.get("for_recipes"):
                said += f" ({item['for_recipes']})"
            lines.append(f"{box} {said}")

    return "\n".join(lines)
