"""Command-line door into this app for your other agents (the Telegram bot,
Claude sessions on the Mac). They plan meals in conversation and need to act on
the library without the web UI. Everything goes through db.py, the same
functions the pages call, so the app's rules (calorie staleness, duplicate
tweaks, cook snapshots) hold no matter who made the change.

Runs from this directory with the app's venv. Prints one JSON object.

  python agent.py want 24 on|off
  python agent.py add            < {"title":..., "ingredients":[...], "steps":[...], ...}
  python agent.py edit 24        < {"notes": "...", "tags": "...", ...}
  python agent.py fork 33 "Salmon with harissa (olive oil)"
  python agent.py tweak 24 "use olive oil instead of butter"
  python agent.py cooked 24 --rating 4 --verdict "make again" --notes "..."
  python agent.py shopping 24 96 --extra "oat milk" --name "Week of Dec 7"
  python agent.py dinner add --recipe 176 [--date 2026-12-07] [--portion 1] [--leftovers]
  python agent.py dinner add --text "burritos out" [--out]
  python agent.py dinner add --none [--text "at the Smiths'"]   no dinner at home
  python agent.py dinner list [--days 7 | --start 2026-12-01 --end 2026-12-07]
  python agent.py dinner check [--days 3]     which recent days have no dinner logged
  python agent.py dinner remove 12

Deleting is deliberately not offered: that stays a tap in the app.
"""
import argparse
import datetime as dt
import json
import re
import sys

import ai
import convo
import cook as cook_ai
import db
import satfat
import shopping

ADD_FIELDS = {"title", "ingredients", "steps", "source_type", "source_name",
              "source_detail", "source_url", "servings", "total_time", "tags",
              "notes", "want_to_make", "meal_type", "occasion"}
EDIT_FIELDS = ADD_FIELDS - {"want_to_make"} | {"veggie_meal"}
TEXT_FIELDS = {"source_type", "source_name", "source_detail", "source_url",
               "servings", "total_time", "notes", "meal_type", "occasion"}
# Several ingredients glued into one line by a bad import: a letter (not the
# "x" of "x2" / "9x13") or ")" directly followed by a quantity and a word, as in
# "black pepper4 tablespoons butter". "1.5 cups" and "eggs x2" don't match.
GLUED = re.compile(r"(?:[^\W\dx_]|\))[0-9¼½¾⅓⅔⅛]+(?:[/⁄][0-9]+)?\s+[^\W\d_]")
OPEN_COOK_HOURS = 12   # an unfinished cook older than this isn't "tonight's"


def fail(msg):
    print(json.dumps({"ok": False, "error": msg}))
    sys.exit(1)


def lines(val, field):
    """List of strings, or one string with a line per item (the app's textarea
    rule: blanks and leading bullets/numbers dropped). Anything else is refused:
    a raw string stored here would break every page that shows the recipe."""
    if isinstance(val, str):
        val = val.splitlines()
    if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
        fail(f"{field} must be a list of strings")
    out = []
    for x in val:
        x = re.sub(r"^\s*(?:[-*•]|\d+[.)])\s+", "", x).strip()
        if x:
            out.append(x)
    return out


def clean(data, allowed, creating):
    extra = set(data) - allowed
    if extra:
        fail(f"unknown fields: {sorted(extra)}")
    out = {}
    for k, v in data.items():
        if k == "title":
            if not isinstance(v, str) or not v.strip():
                fail("title must be a non-empty string")
            v = v.strip()
        elif k in ("ingredients", "steps"):
            v = lines(v, k)
        elif k == "tags":
            if isinstance(v, list) and all(isinstance(x, str) for x in v):
                v = ",".join(x.strip() for x in v if x.strip())
            elif not isinstance(v, str):
                fail("tags must be a string or list of strings")
        elif k in ("want_to_make", "veggie_meal"):
            if v not in (True, False, 0, 1):
                fail(f"{k} must be true or false")
            v = 1 if v else 0
        elif k in TEXT_FIELDS:
            if v is not None and not isinstance(v, (str, int)):
                fail(f"{k} must be text")
            v = str(v).strip() if v is not None else None
            v = v or None
        out[k] = v
    if creating and "title" not in out:
        fail("title is required")
    if out.get("meal_type") and out["meal_type"] not in db.MEAL_LABELS:
        fail(f"meal_type must be one of {sorted(db.MEAL_LABELS)}")
    if out.get("occasion") and out["occasion"] not in db.OCCASION_LABELS:
        fail(f"occasion must be one of {sorted(db.OCCASION_LABELS)}")
    glued = [x for x in out.get("ingredients") or [] if GLUED.search(x)]
    if glued:
        fail(f"put one ingredient per line; this looks like several: {glued[0][:80]}")
    return out


def parse(ingredients):
    """Structured ingredients for the shopping list, index-aligned with the
    display lines, or [] (the app's rule: a misaligned parse is worse than
    none). Called BEFORE any write, so a slow model call never holds the
    database lock the web app is waiting on."""
    if not ingredients:
        return []
    try:
        structured = convo.parse_ingredients(ingredients)
    except ai.AIError:
        return []
    return structured if len(structured) == len(ingredients) else []


def need(conn, recipe_id):
    r = db.get_recipe(conn, recipe_id)
    if not r:
        fail(f"no recipe #{recipe_id}")
    return r


def read_stdin_json():
    try:
        data = json.load(sys.stdin)
    except ValueError as e:
        fail(f"stdin is not JSON: {e}")
    if not isinstance(data, dict):
        fail("stdin must be a JSON object")
    return data


def do_want(conn, a):
    need(conn, a.id)
    db.update_recipe(conn, a.id, want_to_make=1 if a.state == "on" else 0)
    return {"id": a.id, "want_to_make": a.state == "on"}


def do_add(conn, a):
    data = clean(read_stdin_json(), ADD_FIELDS, creating=True)
    structured = parse(data.get("ingredients"))
    rid = db.create_recipe(conn, ingredients_structured=structured, **data)
    return {"id": rid, "title": data["title"],
            "ingredients_parsed": bool(structured) or not data.get("ingredients")}


def do_edit(conn, a):
    old = need(conn, a.id)
    data = clean(read_stdin_json(), EDIT_FIELDS, creating=False)
    parsed = None
    if "ingredients" in data and data["ingredients"] != old["ingredients"]:
        data["ingredients_structured"] = parse(data["ingredients"])
        parsed = bool(data["ingredients_structured"]) or not data["ingredients"]
    db.update_recipe(conn, a.id, **data)
    return {"id": a.id, "changed": sorted(k for k in data if k != "ingredients_structured"),
            "ingredients_parsed": parsed}


def do_fork(conn, a):
    """Same as the app's 'make a variation' button."""
    o = need(conn, a.id)
    title = (a.title or "").strip() or f"{o['title']} (variation)"
    new_id = db.create_recipe(
        conn, title=title, ingredients=o["ingredients"],
        ingredients_structured=o["ingredients_structured"], steps=o["steps"],
        source_type=o["source_type"], source_name=o["source_name"],
        source_detail=o["source_detail"], source_url=o["source_url"],
        servings=o["servings"], total_time=o["total_time"],
        tags=", ".join(o["tags"]), notes=o["notes"],
        parent_recipe_id=a.id, want_to_make=1,
        meal_type=o.get("meal_type"), occasion=o.get("occasion"))
    for adj in db.list_adjustments(conn, a.id, status="confirmed"):
        db.add_adjustment(conn, new_id, adj["text"], kind=adj["kind"],
                          status="confirmed", source="manual")
    return {"id": new_id, "title": title, "parent": a.id}


def do_tweak(conn, a):
    """Prose change -> concrete edits applied to the recipe. Mirrors the app's
    manual adjustment box (app.add_adjustment): read the prose into structured
    changes, save each as confirmed, apply it. If nothing concrete comes out,
    it's kept as a note, and we say so rather than claiming the recipe changed."""
    recipe = need(conn, a.id)
    # An import that glued several ingredients into one line ("pepper4 tablespoons
    # butter4 garlic...") would lose ALL of them when a tweak removes one, since
    # removal works per line. Make the caller split the lines (edit) first.
    glued = [x for x in recipe["ingredients"] if GLUED.search(x)]
    if glued:
        fail("ingredient lines are run together, so a tweak could delete several "
             f"at once; split them with `edit` first: {glued[0][:80]}...")
    try:
        read = convo.structure_adjustment(recipe, a.text)
    except ai.AIError as e:
        # Like the app: never lose what was asked; keep it as a note.
        db.add_adjustment(conn, a.id, text=a.text, kind="technique", status="confirmed")
        return {"id": a.id, "applied": 0, "saved_as_note": True,
                "why": f"couldn't read the change: {e}"}
    applied = already = 0
    for c in read["changes"]:
        cid = db.add_adjustment(
            conn, a.id, text=c.get("text") or a.text, kind=c.get("kind") or "technique",
            ingredient_change=cook_ai._ingredient_change(c),
            step_index=(c.get("step_index") or 0) or None,
            step_revision=(c.get("step_revision") or "").strip() or None,
            status="confirmed")
        if not cid:
            continue
        if db.apply_adjustment(conn, cid):
            applied += 1
        else:
            prior = conn.execute("SELECT applied_at FROM adjustments WHERE id = ?",
                                 (cid,)).fetchone()
            if prior and prior["applied_at"]:
                already += 1
    if applied or already:
        return {"id": a.id, "applied": applied, "already_there": already}
    if read["understood"]:
        return {"id": a.id, "applied": 0, "already_reads_that_way": True}
    db.add_adjustment(conn, a.id, text=a.text, kind="technique", status="confirmed")
    return {"id": a.id, "applied": 0, "saved_as_note": True}


def do_cooked(conn, a):
    """Log that a recipe was made. Finishes a cook started in the app tonight
    (so its chat and photos stay attached); otherwise records a new one. An old
    abandoned-in-place cook is left alone rather than closed with a stale date."""
    need(conn, a.id)
    if a.rating is not None and not 1 <= a.rating <= 5:
        fail("rating must be 1-5")
    if a.date and not re.fullmatch(r"\d{4}-\d{2}-\d{2}", a.date):
        fail("date must be YYYY-MM-DD")
    open_ = None if a.date else db.open_cook_for(conn, a.id)
    if open_:
        age = conn.execute("SELECT (julianday('now') - julianday(?)) * 24",
                           (open_["cooked_at"],)).fetchone()[0]
        if age > OPEN_COOK_HOURS:
            open_ = None
    cid = open_["id"] if open_ else db.start_cook(conn, a.id)
    db.finish_cook(conn, cid, rating=a.rating, verdict=a.verdict, notes=a.notes)
    if a.date:
        conn.execute("UPDATE cooks SET cooked_at = ? WHERE id = ?", (a.date + " 19:00:00", cid))
    # Cooking it is having it for dinner that night (not for breakfasts,
    # desserts, sauces or drinks). --no-dinner when it was for another day.
    dinner = None if a.no_dinner else db.dinner_from_cook(
        conn, cid, day=a.date or dt.date.today().isoformat())
    return {"cook_id": cid, "recipe_id": a.id, "finished_open_cook": bool(open_),
            "dinner_logged": dinner}


def _day(text):
    if not text:
        return dt.date.today().isoformat()
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        fail("date must be YYYY-MM-DD")
    return text


def do_dinner(conn, a):
    """The dinner log. Figures are per person."""
    if a.action == "add" and a.none:
        # Answers the nightly check without counting as a dinner in the tally.
        day = _day(a.date)
        did = db.add_dinner(conn, day, text=(a.text or "").strip() or None, source="none")
        return {"dinner_id": did, "day": day, "dish": "no dinner at home"}
    if a.action == "add":
        if (a.recipe is None) == (not a.text):
            fail("give exactly one of --recipe ID or --text \"what it was\"")
        if a.portion <= 0 or a.portion > 5:
            fail("portion must be between 0 and 5 servings")
        day = _day(a.date)
        if a.recipe is not None:
            r = need(conn, a.recipe)
            did = db.add_dinner(conn, day, recipe_id=a.recipe, portion=a.portion,
                                leftovers=a.leftovers, source="told")
            row = conn.execute("SELECT satfat_g, calories FROM dinners WHERE id = ?",
                               (did,)).fetchone()
            return {"dinner_id": did, "day": day, "dish": r["title"],
                    "satfat_g": row["satfat_g"], "calories": row["calories"]}
        try:   # model call before the write, as everywhere in this file
            est = satfat.estimate_dish(a.text)
        except ai.AIError:
            est = {"satfat_g": None, "calories": None, "notes": "no estimate"}
        did = db.add_dinner(conn, day, text=a.text.strip(), portion=1,
                            leftovers=a.leftovers, source="out" if a.out else "told",
                            satfat_g=est["satfat_g"], calories=est["calories"])
        return {"dinner_id": did, "day": day, "dish": a.text.strip(),
                "satfat_g": est["satfat_g"], "calories": est["calories"],
                "estimate_notes": est["notes"]}

    if a.action == "remove":
        if a.id is None:
            fail("dinner remove needs the dinner id (from dinner list)")
        return {"removed": db.remove_dinner(conn, a.id)}

    today = dt.date.today()
    if a.action == "list":
        end = _day(a.end) if a.end else today.isoformat()
        start = _day(a.start) if a.start else \
            (dt.date.fromisoformat(end) - dt.timedelta(days=a.days - 1)).isoformat()
        rows = db.list_dinners(conn, start, end)
        days = {}
        for r in rows:
            days.setdefault(r["day"], []).append({
                "id": r["id"], "dish": r["recipe_title"] or r["text"],
                "recipe_id": r["recipe_id"], "portion": r["portion"],
                "leftovers": bool(r["leftovers"]), "satfat_g": r["satfat_g"],
                "calories": r["calories"], "source": r["source"]})
        out = []
        d = dt.date.fromisoformat(start)
        while d.isoformat() <= end:
            items = days.get(d.isoformat(), [])
            out.append({"day": d.isoformat(), "weekday": d.strftime("%a"),
                        "dishes": items,
                        "satfat_g": round(sum(i["satfat_g"] or 0 for i in items), 1)
                        if items else None})
            d += dt.timedelta(days=1)
        return {"start": start, "end": end, "per_person": True,
                "daily_satfat_target_g": satfat.DAILY_TARGET_G, "days": out}

    # check: recent days with nothing logged, newest first, each with a guess.
    # Never earlier than the first dinner ever logged: the log started then.
    first = conn.execute("SELECT MIN(day) FROM dinners").fetchone()[0] or today.isoformat()
    missing = []
    for back in range(a.days):
        day = (today - dt.timedelta(days=back)).isoformat()
        if day < first:
            break
        if conn.execute("SELECT 1 FROM dinners WHERE day = ?", (day,)).fetchone():
            continue
        missing.append({"day": day, "weekday": (today - dt.timedelta(days=back)).strftime("%a"),
                        "guess": db.leftover_guess(conn, day)})
    return {"missing": missing}


def do_shopping(conn, a):
    """Same as the app's 'make shopping list' button, plus extra items filed by
    aisle the way the list's add box does. Model calls happen before any write."""
    ids = list(dict.fromkeys(a.ids))
    recipes = [need(conn, i) for i in ids]
    for r in recipes:   # parsed for this list only; the recipe itself is untouched
        if r["ingredients"] and not r["ingredients_structured"]:
            r["ingredients_structured"] = parse(r["ingredients"])
    extras = []
    for text in a.extra or []:
        try:
            got = convo.parse_extras(text)
        except ai.AIError:
            got = []
        extras += [(i.get("item") or text,
                    " ".join(p for p in (i.get("qty"), i.get("unit")) if p),
                    i.get("category") or "other") for i in got] or [(text, "", "other")]
    built = shopping.build(recipes)
    items = [dict(i, category=aisle, source="recipe")
             for aisle, rows in built["aisles"].items() for i in rows]
    items += [{"name": u["text"], "quantity": "", "category": "other",
               "recipes": [u["recipe"]], "source": "recipe"} for u in built["unparsed"]]
    list_id = db.create_shopping_list(conn, ids, items, name=a.name)
    for name, qty, cat in extras:
        db.add_shopping_item(conn, list_id, name, quantity=qty, category=cat)
    return {"list_id": list_id, "path": f"/shopping/{list_id}",
            "items": [(i["category"], i["name"], i.get("quantity") or "") for i in items]
            + [(c, n, q) for n, q, c in extras]}


def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("want"); p.add_argument("id", type=int); p.add_argument("state", choices=["on", "off"])
    sub.add_parser("add")
    p = sub.add_parser("edit"); p.add_argument("id", type=int)
    p = sub.add_parser("fork"); p.add_argument("id", type=int); p.add_argument("title", nargs="?")
    p = sub.add_parser("tweak"); p.add_argument("id", type=int); p.add_argument("text")
    p = sub.add_parser("cooked"); p.add_argument("id", type=int)
    p.add_argument("--rating", type=int); p.add_argument("--verdict"); p.add_argument("--notes")
    p.add_argument("--date", help="YYYY-MM-DD if not today")
    p.add_argument("--no-dinner", action="store_true",
                   help="don't log it as that evening's dinner")
    p = sub.add_parser("dinner")
    p.add_argument("action", choices=["add", "list", "check", "remove"])
    p.add_argument("id", type=int, nargs="?", help="dinner id, for remove")
    p.add_argument("--recipe", type=int); p.add_argument("--text")
    p.add_argument("--date"); p.add_argument("--portion", type=float, default=1.0)
    p.add_argument("--leftovers", action="store_true")
    p.add_argument("--out", action="store_true", help="eaten out / takeout")
    p.add_argument("--none", action="store_true",
                   help="no dinner at home that night (not counted in the tally)")
    p.add_argument("--days", type=int, default=7)
    p.add_argument("--start"); p.add_argument("--end")
    p = sub.add_parser("shopping"); p.add_argument("ids", nargs="+", type=int)
    p.add_argument("--extra", action="append"); p.add_argument("--name")
    a = ap.parse_args()

    db.init()
    conn = db.connect()
    try:
        out = globals()["do_" + a.cmd](conn, a)
        conn.commit()
    except SystemExit:
        conn.rollback()
        raise
    except Exception as e:      # always answer in JSON, never a traceback
        conn.rollback()
        fail(f"{type(e).__name__}: {e}")
    finally:
        conn.close()
    print(json.dumps({"ok": True, **out}))


if __name__ == "__main__":
    main()
