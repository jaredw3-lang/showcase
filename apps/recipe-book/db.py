"""SQLite storage for the recipe book.

Every query lives here, so the shape of the data stays readable in one place.
No ORM — sqlite3 is stdlib and the schema is small enough to hold in your head.

Two invariants worth knowing before you change anything:

  1. THE RECIPE IS A LIVING DOCUMENT; ADJUSTMENTS ARE ITS AMENDMENTS.
     Confirming an adjustment REWRITES the recipe's ingredients or steps, so what
     you read is always your current best version — you never cook from an
     original you've since improved on, with corrections in the margin.
     Each adjustment keeps the text it replaced (`applied_before`), so the
     amendment history is a real diff and any change can be reverted.
     This is safe because a finished cook freezes its own copy of what it
     followed (`cooks.snapshot_*`), so an old rating still means what it meant.

  2. CONFIRMED != CAPTURED.
     Anything a model inferred lands as status='suggested'. Only what you
     confirm reaches "how I make it now". A model can easily hear "I tried less
     salt and it was worse" and log *use less salt* — a repository that
     confidently states the wrong thing is worse than one that stays quiet.
"""
import json
import os
import re
import sqlite3

ROOT = os.path.dirname(os.path.abspath(__file__))
DATA = os.environ.get("RECIPE_DATA") or os.path.join(ROOT, "data")
MEDIA = os.path.join(DATA, "media")
DB_PATH = os.path.join(DATA, "recipes.db")

SCHEMA = """
CREATE TABLE IF NOT EXISTS recipes (
    id            INTEGER PRIMARY KEY,
    title         TEXT NOT NULL,
    servings      TEXT,
    total_time    TEXT,             -- as written: "about 35 minutes"
    time_minutes  INTEGER,          -- parsed from the above, for "under 30 min"
    -- provenance: book | url | card | screenshot | conversation | original
    source_type   TEXT NOT NULL DEFAULT 'original',
    source_name   TEXT,             -- "Essentials of Classic Italian Cooking" / "NYT Cooking"
    source_detail TEXT,             -- "p.204" / "Marcella Hazan" / "Grandma, 2019"
    source_url    TEXT,
    ingredients   TEXT NOT NULL DEFAULT '[]',  -- JSON array of display strings
    -- Parallel JSON array of {qty, unit, item, note}, index-aligned with
    -- `ingredients`, filled in only when a model extracted the recipe. Manual
    -- entries leave it empty and degrade gracefully. Storing it now is cheap;
    -- backfilling it later would mean re-photographing shelved cookbooks.
    ingredients_structured TEXT NOT NULL DEFAULT '[]',
    steps         TEXT NOT NULL DEFAULT '[]',  -- JSON array of strings
    tags          TEXT NOT NULL DEFAULT '',
    notes         TEXT,
    want_to_make  INTEGER NOT NULL DEFAULT 0,
    parent_recipe_id INTEGER REFERENCES recipes(id) ON DELETE SET NULL,
    created_at    TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS cooks (
    id         INTEGER PRIMARY KEY,
    recipe_id  INTEGER NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
    cooked_at  TEXT NOT NULL DEFAULT (datetime('now')),
    finished   INTEGER NOT NULL DEFAULT 0,
    rating     INTEGER,
    verdict    TEXT,
    notes      TEXT,
    -- Frozen at finish time: exactly what was followed that day. Without this,
    -- an old rating is uninterpretable once the recipe has moved on.
    snapshot_ingredients TEXT,
    snapshot_steps       TEXT,
    snapshot_adjustments TEXT
);

CREATE TABLE IF NOT EXISTS adjustments (
    id         INTEGER PRIMARY KEY,
    recipe_id  INTEGER NOT NULL REFERENCES recipes(id) ON DELETE CASCADE,
    cook_id    INTEGER REFERENCES cooks(id) ON DELETE SET NULL,
    kind       TEXT NOT NULL DEFAULT 'technique',
    text       TEXT NOT NULL,
    status     TEXT NOT NULL DEFAULT 'confirmed',  -- suggested | confirmed | rejected
    source     TEXT NOT NULL DEFAULT 'manual',     -- manual | cook_chat | conversation_import
    -- When an adjustment actually changes what you BUY, this holds the change in
    -- a form the shopping list can act on:
    --   {"removes": "parmesan", "adds": {qty,unit,item,category}}   substitution
    --   {"removes": "anchovies"}                                     drop it
    --   {"adds": {...}}                                              extra thing
    -- The recipe's own ingredient list is never rewritten — see the module
    -- docstring. `effective_ingredients()` layers these on top instead.
    ingredient_change TEXT,
    -- 1-based step this lesson amends, plus the rewritten text for it. On
    -- confirmation the step is replaced outright — that's what makes the recipe
    -- the current version rather than the original plus footnotes.
    step_index INTEGER,
    step_revision TEXT,
    -- What this amendment replaced, captured at apply time so the history shows
    -- a real before/after and can be reverted.
    applied_before TEXT,
    applied_at TEXT,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY,
    cook_id    INTEGER NOT NULL REFERENCES cooks(id) ON DELETE CASCADE,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    media_id   INTEGER REFERENCES media(id),
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS media (
    id          INTEGER PRIMARY KEY,
    recipe_id   INTEGER REFERENCES recipes(id) ON DELETE CASCADE,
    cook_id     INTEGER REFERENCES cooks(id) ON DELETE CASCADE,
    kind        TEXT NOT NULL,      -- source_page | progress | final
    storage_key TEXT NOT NULL,      -- server-generated uuid4 + ext; user
                                    -- filenames never touch the filesystem
    mime_type   TEXT NOT NULL DEFAULT 'image/jpeg',
    position    INTEGER NOT NULL DEFAULT 0,   -- orders multi-page cookbook scans
    width       INTEGER,
    height      INTEGER,
    bytes       INTEGER,
    caption     TEXT,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS imports (
    id         INTEGER PRIMARY KEY,
    recipe_id  INTEGER REFERENCES recipes(id) ON DELETE CASCADE,
    kind       TEXT NOT NULL DEFAULT 'conversation',
    raw_text   TEXT NOT NULL,       -- archived so re-extraction is possible later
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- Planning conversations, grounded in the library. Separate from `messages`,
-- which belong to a cook: a plan exists before any dish is chosen, so it has no
-- recipe to hang off.
CREATE TABLE IF NOT EXISTS plans (
    id         INTEGER PRIMARY KEY,
    title      TEXT NOT NULL DEFAULT 'Planning',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS plan_messages (
    id         INTEGER PRIMARY KEY,
    plan_id    INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
    role       TEXT NOT NULL,
    content    TEXT NOT NULL,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

-- A shopping list is a SAVED record, not a view recomputed from a URL. Its items
-- are snapshotted at creation, so ticks survive walking to the library and back,
-- and an old list still shows what you actually shopped for even after the
-- recipes behind it have changed.
CREATE TABLE IF NOT EXISTS shopping_lists (
    id         INTEGER PRIMARY KEY,
    name       TEXT,                -- defaults to the date
    recipe_ids TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS shopping_items (
    id        INTEGER PRIMARY KEY,
    list_id   INTEGER NOT NULL REFERENCES shopping_lists(id) ON DELETE CASCADE,
    name      TEXT NOT NULL,
    quantity  TEXT,
    category  TEXT NOT NULL DEFAULT 'other',
    for_recipes TEXT,               -- which dishes wanted it, display only
    source    TEXT NOT NULL DEFAULT 'recipe',   -- recipe | manual
    split     INTEGER NOT NULL DEFAULT 0,       -- units that wouldn't combine
    done      INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_shop_items ON shopping_items(list_id, done);

-- What the household had for dinner, one row per dish (soup + salad = two rows).
-- Logged by the Telegram bot from what he tells it, or automatically when a
-- recipe is marked cooked. Figures are PER PERSON and frozen at logging, so a
-- later edit to the recipe doesn't rewrite what was actually eaten.
CREATE TABLE IF NOT EXISTS dinners (
    id         INTEGER PRIMARY KEY,
    day        TEXT NOT NULL,                 -- YYYY-MM-DD
    recipe_id  INTEGER REFERENCES recipes(id) ON DELETE SET NULL,
    text       TEXT,                          -- the dish, when it isn't a recipe
    portion    REAL NOT NULL DEFAULT 1,       -- servings each person ate
    leftovers  INTEGER NOT NULL DEFAULT 0,    -- from a pot cooked on an earlier day
    satfat_g   REAL,                          -- per person
    calories   INTEGER,                       -- per person
    source     TEXT NOT NULL DEFAULT 'told',  -- told | cooked | out | none (no dinner at home)
    cook_id    INTEGER,
    created_at TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE INDEX IF NOT EXISTS idx_dinners_day ON dinners(day);

CREATE INDEX IF NOT EXISTS idx_plan_messages ON plan_messages(plan_id);
CREATE INDEX IF NOT EXISTS idx_cooks_recipe  ON cooks(recipe_id);
CREATE INDEX IF NOT EXISTS idx_messages_cook ON messages(cook_id);
CREATE INDEX IF NOT EXISTS idx_adj_recipe    ON adjustments(recipe_id, status);
CREATE INDEX IF NOT EXISTS idx_media_recipe  ON media(recipe_id, position);
CREATE INDEX IF NOT EXISTS idx_media_cook    ON media(cook_id, position);
"""

SOURCE_TYPES = ["book", "url", "card", "screenshot", "conversation", "original"]

# What meal this is, which is how the library is navigated. The last three
# aren't meals: a SIDE is a dish you eat next to a main, an EXTRA is something
# you put ON food (dressing, rub, marinade, dip). Both would otherwise clutter
# the dinner list, and they're separated because you shop for them differently.
# What KIND OF DISH it is, which is how the library is navigated. This replaced
# meal-of-day tabs (Dinner/Lunch/Breakfast) on 2026-08-10: Dinner alone held 75
# of 150 recipes, so it narrowed nothing, and the same salads and bowls get
# eaten at both meals — the distinction was real for a calendar and useless for
# a cookbook. The owner's own tags already thought in dish form: "salad" was his
# most-used tag by a wide margin.
#
# The db column is still `meal_type` so no data migration was needed. Read it as
# "category".
MEAL_TYPES = [
    ("salad",    "Salads"),
    ("main",     "Mains"),
    ("pasta",    "Pasta & grains"),
    ("soup",     "Soups & stews"),
    ("handheld", "Handheld"),
    # Kept even though it is small: breakfast food is a real kind of dish, and
    # pancakes filed under Mains is wrong in a way no one will tolerate.
    ("breakfast", "Breakfast"),
    ("side",     "Sides"),
    ("component", "Sauces & extras"),
    ("drink",    "Drinks"),
]
MEAL_LABELS = dict(MEAL_TYPES)

# Only meaningful for dinner: whether it's a Tuesday-night dish or a project.
OCCASIONS = [("weeknight", "Weeknight"), ("weekend", "Weekend")]
OCCASION_LABELS = dict(OCCASIONS)
ADJUSTMENT_KINDS = ["substitution", "technique", "timing", "seasoning", "equipment"]
MEDIA_KINDS = ["source_page", "progress", "final"]


def connect():
    os.makedirs(MEDIA, exist_ok=True)
    # timeout: wait for a busy database rather than failing instantly. The app
    # makes 30-second API calls, and the default 5s gave up mid-import.
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    # WAL lets reads continue while a write is in flight. Without it, one slow
    # request blocks every other page in the app — which is what "database is
    # locked" actually looked like from the outside.
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init():
    with connect() as conn:
        conn.executescript(SCHEMA)
        _migrate(conn)


def _migrate(conn):
    """CREATE TABLE IF NOT EXISTS won't add columns to a table that already
    exists, so new columns land here. Additive only — never drops."""
    have = {r[1] for r in conn.execute("PRAGMA table_info(adjustments)")}
    if "ingredient_change" not in have:
        conn.execute("ALTER TABLE adjustments ADD COLUMN ingredient_change TEXT")
    for col, decl in (("step_index", "INTEGER"), ("step_revision", "TEXT"),
                      ("applied_before", "TEXT"), ("applied_at", "TEXT")):
        if col not in have:
            conn.execute(f"ALTER TABLE adjustments ADD COLUMN {col} {decl}")

    have = {r[1] for r in conn.execute("PRAGMA table_info(recipes)")}
    for col, decl in (
        ("meal_type", "TEXT"), ("occasion", "TEXT"),
        # `servings` stays as written ("4 servings", "Serves 4-6"); this is the
        # number parsed out of it, and is NULL when the text doesn't name one.
        # Per-serving maths needs an integer, but rewriting his text would lose
        # what the source actually said.
        ("servings_count", "INTEGER"),
        ("calories_total", "INTEGER"),
        ("calories_per_serving", "INTEGER"),
        # site | estimated | manual — never conflated in the UI. A figure the
        # publisher printed and a figure a model guessed from an ingredient list
        # are different kinds of thing, and showing them identically would make
        # the honest one untrustworthy too.
        ("calories_source", "TEXT"),
        # Set the moment an amendment rewrites the ingredients, because a stored
        # figure silently stops being true the instant the recipe changes.
        ("calories_stale", "INTEGER NOT NULL DEFAULT 0"),
        ("calories_at", "TEXT"),
        # Who sent this recipe over from their own library, if anyone. NULL for
        # everything you added yourself. Drives the provenance line, so a shared
        # recipe says where it came from on the card and on the page.
        ("shared_from", "TEXT"),
        # Cross-cutting, unlike meal_type: a veggie meal keeps its own category
        # (a veggie curry is still a Main) and ALSO shows under Veggie meals.
        # Deliberately narrower than "vegetarian" — it means a meatless dish you
        # would eat as dinner, so sides, dressings, drinks and smoothies are out
        # however meatless they are.
        ("veggie_meal", "INTEGER NOT NULL DEFAULT 0"),
        # Saturated fat (see satfat.py). Stored as grams for the WHOLE recipe
        # plus the serving count it was divided by when the recipe had none, so
        # a changed yield moves the per-serving figure without a new estimate.
        # Source, staleness and timestamp mirror the calorie columns.
        ("satfat_total", "REAL"),
        ("satfat_servings", "INTEGER"),
        ("satfat_source", "TEXT"),
        ("satfat_stale", "INTEGER NOT NULL DEFAULT 0"),
        ("satfat_at", "TEXT"),
        ("satfat_notes", "TEXT"),
    ):
        if col not in have:
            conn.execute(f"ALTER TABLE recipes ADD COLUMN {col} {decl}")

    # A discarded cook is not a cook. Marking beats deleting for one that has
    # notes in it, and every count in the app filters on this.
    have = {r[1] for r in conn.execute("PRAGMA table_info(cooks)")}
    if "abandoned_at" not in have:
        conn.execute("ALTER TABLE cooks ADD COLUMN abandoned_at TEXT")


def parse_minutes(text):
    """'about 1 hr 35 min' -> 95. Returns None when there's nothing to parse.
    Only used for the 'quick tonight' filter — the display string is kept intact."""
    if not text:
        return None
    text = str(text).lower()
    total = 0
    for value, unit in re.findall(r"(\d+(?:\.\d+)?)\s*(hours?|hrs?|h|minutes?|mins?|m)\b", text):
        total += float(value) * (60 if unit.startswith(("h", "hr")) else 1)
    if total:
        return int(total)
    bare = re.match(r"\s*(\d+)\s*$", text)   # a naked number means minutes
    return int(bare.group(1)) if bare else None


def parse_servings(text):
    """'4 servings' -> 4, 'Serves 4-6' -> 5, 'Makes 12 cookies' -> 12.

    A range averages rather than picking an end: calories per serving off a
    4-6 recipe is a different number depending which you choose, and the middle
    is the least wrong. Returns None when no count is stated, which the display
    treats as "can't divide" rather than as zero."""
    if text is None:
        return None
    s = str(text).lower()
    # "1 loaf", "1 cup", "2 jars" state a YIELD, not a number of servings. Read
    # as a count they turn a whole batch of vinaigrette into one 4000-calorie
    # serving, so say we don't know and let the estimator judge a portion.
    if re.search(r"\b\d+\s*(loaf|loaves|cake|pie|batch|jar|jars|bottle|bottles|"
                 r"cups?|pints?|quarts?|litres?|liters?|ml|g|kg|oz|lb|pounds?)\b", s):
        return None
    dozen = re.search(r"(\d+)\s*dozen", s)
    if dozen:
        return min(int(dozen.group(1)) * 12, 100)
    span = re.search(r"(\d+)\s*(?:-|–|—|to)\s*(\d+)", s)
    if span:
        lo, hi = int(span.group(1)), int(span.group(2))
        if 0 < lo <= hi <= 100:
            return round((lo + hi) / 2)
    one = re.search(r"\d+", s)
    if one:
        n = int(one.group())
        # A plausible household yield. Bigger numbers in this field are almost
        # always something else that got in — a time, a weight, a temperature.
        if 0 < n <= 24:
            return n
    return None


def set_calories(conn, recipe_id, *, total=None, per_serving=None, source="estimated"):
    """Record a calorie figure and clear the stale flag.

    Either number fills in the other from the serving count when it can, so a
    site that publishes only per-serving and a model that estimates only a total
    both end up stored the same way."""
    recipe = get_recipe(conn, recipe_id)
    if not recipe:
        return
    servings = recipe.get("servings_count") or parse_servings(recipe.get("servings"))
    total = int(total) if total else None
    per_serving = int(per_serving) if per_serving else None
    if per_serving and not total and servings:
        total = per_serving * servings
    if total and not per_serving and servings:
        per_serving = round(total / servings)
    conn.execute(
        """UPDATE recipes SET calories_total = ?, calories_per_serving = ?,
                              calories_source = ?, calories_stale = 0,
                              calories_at = datetime('now'), servings_count = ?
           WHERE id = ?""",
        (total, per_serving, source, servings, recipe_id))


def set_satfat(conn, recipe_id, *, total=None, per_serving=None, servings=None,
               source="estimated", notes=None):
    """Record a saturated fat figure (grams) and clear its stale flag.

    Give `total` with the `servings` it was divided by, or `per_serving` alone
    (a published or typed figure), which is stored against the recipe's own
    serving count, or 1 when it has none."""
    recipe = get_recipe(conn, recipe_id)
    if not recipe:
        return
    count = recipe.get("servings_count") or parse_servings(recipe.get("servings"))
    if total is None and per_serving is not None:
        servings = count or 1
        total = float(per_serving) * servings
    if total is None:
        return
    conn.execute(
        """UPDATE recipes SET satfat_total = ?, satfat_servings = ?,
                              satfat_source = ?, satfat_stale = 0,
                              satfat_at = datetime('now'), satfat_notes = ?
           WHERE id = ?""",
        (round(float(total), 1), servings or count, source, notes or None, recipe_id))


def clear_satfat(conn, recipe_id):
    conn.execute(
        """UPDATE recipes SET satfat_total = NULL, satfat_servings = NULL,
                              satfat_source = NULL, satfat_stale = 0,
                              satfat_at = NULL, satfat_notes = NULL
           WHERE id = ?""", (recipe_id,))


def mark_calories_stale(conn, recipe_id):
    """Called wherever the ingredients change. Only meaningful for an ESTIMATE —
    a figure the publisher printed still describes their recipe, but it no longer
    describes his once he's amended it, so both go stale."""
    conn.execute(
        "UPDATE recipes SET calories_stale = 1 WHERE id = ? AND calories_per_serving IS NOT NULL",
        (recipe_id,))
    conn.execute(
        "UPDATE recipes SET satfat_stale = 1 WHERE id = ? AND satfat_total IS NOT NULL",
        (recipe_id,))


# ---------------------------------------------------------------- recipes

def _recipe(row):
    if row is None:
        return None
    r = dict(row)
    for key in ("ingredients", "steps", "ingredients_structured"):
        if key in r:
            r[key] = json.loads(r[key] or "[]")
    r["tags"] = [t.strip() for t in (r.get("tags") or "").split(",") if t.strip()]
    # Always divide by the count the total was stored with. Dividing by the
    # current servings_count broke when calories later filled in a different
    # guessed yield (a typed 8g showed as 0.8g). A changed yield instead marks
    # an estimate stale (update_recipe), and it is re-estimated.
    total = r.get("satfat_total")
    servings = r.get("satfat_servings")
    r["satfat_per_serving"] = (round(total / servings, 1)
                               if total is not None and servings else None)
    return r


def create_recipe(conn, *, title, ingredients=(), steps=(), source_type="original",
                  source_name=None, source_detail=None, source_url=None,
                  servings=None, total_time=None, tags="", notes=None,
                  ingredients_structured=(), want_to_make=0, parent_recipe_id=None,
                  meal_type=None, occasion=None):
    cur = conn.execute(
        """INSERT INTO recipes (title, servings, total_time, time_minutes, source_type,
                                source_name, source_detail, source_url, ingredients,
                                ingredients_structured, steps, tags, notes,
                                want_to_make, parent_recipe_id, meal_type, occasion)
           VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (title.strip(), servings, total_time, parse_minutes(total_time), source_type,
         source_name, source_detail, source_url, json.dumps(list(ingredients)),
         json.dumps(list(ingredients_structured)), json.dumps(list(steps)),
         tags if isinstance(tags, str) else ",".join(tags), notes,
         1 if want_to_make else 0, parent_recipe_id,
         meal_type or None, occasion or None),
    )
    conn.execute("UPDATE recipes SET servings_count = ? WHERE id = ?",
                 (parse_servings(servings), cur.lastrowid))
    return cur.lastrowid


def update_recipe(conn, recipe_id, **fields):
    """Update only the columns passed in; lists are JSON-encoded automatically.
    Setting total_time re-derives time_minutes so the two can't drift apart."""
    allowed = {"title", "servings", "total_time", "source_type", "source_name",
               "source_detail", "source_url", "ingredients", "ingredients_structured",
               "steps", "tags", "notes", "want_to_make", "parent_recipe_id",
               "meal_type", "occasion", "shared_from", "veggie_meal"}
    sets, vals = [], []
    for key, val in fields.items():
        if key not in allowed:
            continue
        if key in ("ingredients", "steps", "ingredients_structured") and not isinstance(val, str):
            val = json.dumps(list(val))
        if key == "tags" and not isinstance(val, str):
            val = ",".join(val)
        sets.append(f"{key} = ?")
        vals.append(val)
        if key == "total_time":
            sets.append("time_minutes = ?")
            vals.append(parse_minutes(val))
        if key == "servings":
            count = parse_servings(val)
            sets.append("servings_count = ?")
            vals.append(count)
            # A new yield changes an ESTIMATE's per-serving figure, so redo it.
            # A typed or published per-serving figure stays as it was.
            current = conn.execute(
                "SELECT servings_count FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if current is not None and current[0] != count:
                sets.append("satfat_stale = CASE WHEN satfat_source = 'estimated' "
                            "AND satfat_total IS NOT NULL THEN 1 ELSE satfat_stale END")
        # A real rewrite of the ingredients invalidates a stored calorie figure.
        # Flagging here catches every path at once rather than relying on each
        # caller to remember — the same reason sync_recipe exists.
        #
        # Compare before flagging. Callers that save a whole form (the edit
        # screen) pass `ingredients` on every save, so flagging on the key alone
        # marked calories stale when only the title or a step had changed — and
        # since the page re-estimates a stale figure, the calorie count visibly
        # changed after edits that could not possibly have affected it.
        if key == "ingredients":
            current = conn.execute(
                "SELECT ingredients FROM recipes WHERE id = ?", (recipe_id,)).fetchone()
            if current is None or current[0] != val:
                sets.append("calories_stale = ?")
                vals.append(1)
                sets.append("satfat_stale = ?")
                vals.append(1)
    if not sets:
        return
    vals.append(recipe_id)
    conn.execute(f"UPDATE recipes SET {', '.join(sets)} WHERE id = ?", vals)


def get_recipe(conn, recipe_id):
    return _recipe(conn.execute("SELECT * FROM recipes WHERE id = ?", (recipe_id,)).fetchone())


def delete_recipe(conn, recipe_id):
    conn.execute("DELETE FROM recipes WHERE id = ?", (recipe_id,))


def variations_of(conn, recipe_id):
    """Recipes forked from this one — the other half of the lineage link."""
    return [dict(r) for r in conn.execute(
        "SELECT id, title FROM recipes WHERE parent_recipe_id = ? ORDER BY created_at",
        (recipe_id,)).fetchall()]


def toggle_want(conn, recipe_id):
    conn.execute("UPDATE recipes SET want_to_make = 1 - want_to_make WHERE id = ?", (recipe_id,))


# Library filters — "what should I cook tonight" is mostly a query, not a feature.
FILTERS = {
    # One filter, deliberately. The old set (want / quick / loved / not-made-
    # lately / never-cooked) was five chips of sub-navigation on top of the
    # tabs, which the owner cut as too much. The star now means FAVOURITE rather
    # than want-to-make, and Favorites is a tab beside the categories.
    "fav": ("Favorites", "r.want_to_make = 1"),
    "veggie": ("Veggie meals", "r.veggie_meal = 1"),
}


# A recipe the model gives less than an even chance of fitting the query is
# left out. Below this the list is padding; above it, it is an order.
FIT_MIN = 0.5


def list_recipes(conn, search=None, filt=None, source_name=None, meal=None,
                 occasion=None, ranked=None):
    """Library view: each recipe with cook count, last cooked, best rating and a
    thumbnail. The computed columns are named in a subquery so filters can use them.

    `ranked` is {recipe_id: fit} from find.rank for this `search`. When given,
    a recipe is shown if the model rates it at least FIT_MIN OR the plain LIKE
    matches — so "kale salad" still finds Kale salad even if the model shrugs —
    and the result is ordered best fit first instead of most recent first.
    Without it, `search` is the LIKE it always was.

    Abandoned cooks are excluded from every count here — a discarded session
    must not make a dish look cooked, recently made, or well rated."""
    sql = """
        SELECT * FROM (
            SELECT r.*,
                   (SELECT COUNT(*) FROM cooks c WHERE c.recipe_id = r.id
                     AND c.abandoned_at IS NULL)                                   AS cook_count,
                   (SELECT MAX(c.cooked_at) FROM cooks c WHERE c.recipe_id = r.id
                     AND c.abandoned_at IS NULL)                                   AS last_cooked,
                   (SELECT MAX(c.rating) FROM cooks c WHERE c.recipe_id = r.id
                     AND c.abandoned_at IS NULL)                                   AS best_rating,
                   (SELECT m.storage_key FROM media m
                     WHERE m.recipe_id = r.id AND m.kind = 'final'
                     ORDER BY m.created_at DESC LIMIT 1)                           AS thumb
            FROM recipes r
        )
    """
    where, params = [], []
    if search:
        like = "title LIKE ? OR source_name LIKE ? OR tags LIKE ? OR ingredients LIKE ?"
        like_params = [f"%{search}%"] * 4
        fit_ids = [rid for rid, fit in (ranked or {}).items() if fit >= FIT_MIN]
        if fit_ids:
            where.append(f"({like} OR id IN ({','.join('?' * len(fit_ids))}))")
            params += like_params + fit_ids
        else:
            where.append(f"({like})")
            params += like_params
    if filt in FILTERS:
        where.append(FILTERS[filt][1].replace("r.", ""))
    if source_name:
        where.append("source_name = ?")
        params.append(source_name)
    if meal in MEAL_LABELS:
        # Anything unclassified files under dinner rather than disappearing from
        # a tabbed library — an invisible recipe is worse than a misfiled one.
        if meal == "dinner":
            where.append("(meal_type = 'dinner' OR meal_type IS NULL OR meal_type = '')")
        else:
            where.append("meal_type = ?")
            params.append(meal)
        if occasion in OCCASION_LABELS:
            where.append("occasion = ?")
            params.append(occasion)
    if where:
        sql += " WHERE " + " AND ".join(where)
    sql += " ORDER BY COALESCE(last_cooked, created_at) DESC"
    recipes = [_recipe(row) for row in conn.execute(sql, params).fetchall()]
    if search and ranked:
        # Best fit first; a LIKE-only hit the model didn't rate sorts last.
        recipes.sort(key=lambda r: ranked.get(r["id"], 0.0), reverse=True)
    return recipes


def filter_counts(conn):
    """How many recipes each library filter would return — so the tonight view can
    show counts and hide filters that would land on an empty page."""
    counts = {}
    for key in FILTERS:
        counts[key] = len(list_recipes(conn, filt=key))
    return counts


def meal_counts(conn, search=None, filt=None, source_name=None, ranked=None):
    """Recipes per tab, counted under whatever search or filter is already on, so
    a tab never promises results the current view wouldn't show."""
    counts = {}
    for key, _ in MEAL_TYPES:
        counts[key] = len(list_recipes(conn, search=search, filt=filt,
                                       source_name=source_name, meal=key,
                                       ranked=ranked))
    for key, _ in OCCASIONS:
        counts[key] = len(list_recipes(conn, search=search, filt=filt,
                                       source_name=source_name, meal="dinner",
                                       occasion=key, ranked=ranked))
    return counts


def list_sources(conn):
    """Distinct cookbooks/sites, most-used first — 'everything from Ottolenghi'."""
    return [dict(r) for r in conn.execute(
        """SELECT source_name AS name, COUNT(*) AS n FROM recipes
           WHERE source_name IS NOT NULL AND source_name <> ''
           GROUP BY source_name ORDER BY n DESC, name""").fetchall()]


# ---------------------------------------------------------------- cooks

def start_cook(conn, recipe_id):
    cur = conn.execute("INSERT INTO cooks (recipe_id) VALUES (?)", (recipe_id,))
    return cur.lastrowid


def get_cook(conn, cook_id):
    row = conn.execute("SELECT * FROM cooks WHERE id = ?", (cook_id,)).fetchone()
    return dict(row) if row else None


def open_cook_for(conn, recipe_id):
    """The most recent unfinished cook — so putting the phone down mid-recipe and
    coming back resumes rather than starting over."""
    row = conn.execute(
        """SELECT * FROM cooks WHERE recipe_id = ? AND finished = 0
             AND abandoned_at IS NULL ORDER BY id DESC LIMIT 1""",
        (recipe_id,)).fetchone()
    return dict(row) if row else None


def discard_cook(conn, cook_id):
    """Abandon a cook without finishing it — the way out of a session started by
    mistake, or one where the evening went differently.

    An empty cook is deleted outright: there is nothing to keep and a false start
    should leave no trace. One with anything in it is marked abandoned instead,
    because this app's first rule is that a note you typed never disappears. It
    stops counting as a cook either way.

    Returns 'deleted' or 'abandoned' so the page can say which happened."""
    cook = get_cook(conn, cook_id)
    if not cook:
        return None
    used = conn.execute(
        """SELECT (SELECT COUNT(*) FROM messages    WHERE cook_id = ?)
                + (SELECT COUNT(*) FROM media       WHERE cook_id = ?)
                + (SELECT COUNT(*) FROM adjustments WHERE cook_id = ?)""",
        (cook_id, cook_id, cook_id)).fetchone()[0]

    if not used:
        conn.execute("DELETE FROM cooks WHERE id = ?", (cook_id,))
        return "deleted"

    # Suggestions raised during a cook that was thrown away were never reviewed,
    # so they must not sit in the queue waiting to amend the recipe.
    conn.execute(
        "DELETE FROM adjustments WHERE cook_id = ? AND status = 'suggested'", (cook_id,))
    conn.execute(
        "UPDATE cooks SET abandoned_at = datetime('now'), finished = 1 WHERE id = ?",
        (cook_id,))
    return "abandoned"


def finish_cook(conn, cook_id, rating=None, verdict=None, notes=None):
    """Close out a cook and freeze what was actually followed. The snapshot is the
    reason an old rating still means something after the recipe has evolved."""
    cook = get_cook(conn, cook_id)
    if not cook:
        return
    recipe = get_recipe(conn, cook["recipe_id"])
    confirmed = [a["text"] for a in list_adjustments(conn, cook["recipe_id"], status="confirmed")]
    conn.execute(
        """UPDATE cooks SET finished = 1, rating = ?, verdict = ?, notes = ?,
                            snapshot_ingredients = ?, snapshot_steps = ?,
                            snapshot_adjustments = ?
           WHERE id = ?""",
        (rating, verdict, notes,
         json.dumps(recipe["ingredients"]), json.dumps(recipe["steps"]),
         json.dumps(confirmed), cook_id),
    )


def list_cooks(conn, recipe_id):
    """Cook history, newest first, each with its adjustments, media and question count."""
    cooks = [dict(r) for r in conn.execute(
        "SELECT * FROM cooks WHERE recipe_id = ? ORDER BY cooked_at DESC", (recipe_id,)
    ).fetchall()]
    for cook in cooks:
        for key in ("snapshot_ingredients", "snapshot_steps", "snapshot_adjustments"):
            cook[key] = json.loads(cook[key]) if cook.get(key) else None
        cook["adjustments"] = [dict(r) for r in conn.execute(
            "SELECT * FROM adjustments WHERE cook_id = ? ORDER BY id", (cook["id"],)).fetchall()]
        cook["media"] = [dict(r) for r in conn.execute(
            "SELECT * FROM media WHERE cook_id = ? ORDER BY position, id", (cook["id"],)).fetchall()]
        cook["question_count"] = conn.execute(
            "SELECT COUNT(*) FROM messages WHERE cook_id = ? AND role = 'user'",
            (cook["id"],)).fetchone()[0]
    return cooks


# ---------------------------------------------------------------- messages

def add_message(conn, cook_id, role, content, media_id=None):
    cur = conn.execute(
        "INSERT INTO messages (cook_id, role, content, media_id) VALUES (?,?,?,?)",
        (cook_id, role, content, media_id))
    return cur.lastrowid


def list_messages(conn, cook_id):
    return [dict(r) for r in conn.execute(
        """SELECT m.*, md.storage_key AS media_key FROM messages m
           LEFT JOIN media md ON md.id = m.media_id
           WHERE m.cook_id = ? ORDER BY m.id""", (cook_id,)).fetchall()]


# ---------------------------------------------------------------- adjustments

_STOPWORDS = {
    "a", "an", "and", "are", "as", "at", "be", "but", "by", "for", "from", "get",
    "gets", "if", "in", "into", "is", "it", "its", "just", "of", "on", "or", "so",
    "than", "that", "the", "then", "they", "this", "to", "up", "was", "when",
    "will", "with", "you", "your",
}


def _fingerprint(text):
    """Significant words, lowercased and de-punctuated — enough to spot the same
    lesson worded two ways."""
    import re
    words = re.findall(r"[a-z]+", (text or "").lower())
    return {w for w in words if len(w) > 2 and w not in _STOPWORDS}


def _is_duplicate(text, existing_texts, threshold=0.7, min_shared=3):
    """Near-duplicate check against what's already recorded for this recipe.

    Exact matching isn't enough: asked twice about a cold kitchen, a model will
    say "bulk ferment in the oven with the light on" and then "proof in the oven
    with just the light on" — same lesson, no string equality.

    DELIBERATELY CONSERVATIVE. This is a safety net, not the primary defence —
    the model is told what it has already suggested this cook, which handles the
    common case. The failure modes are asymmetric: a duplicate reaching the
    review screen is a visible annoyance you can untick, while a distinct lesson
    silently swallowed is invisible data loss. So it demands both a high overlap
    AND several shared words, and lets marginal cases through. "Add salt at the
    end" and "add salt to the water" share two of three words apiece; no
    threshold that catches every restatement can also keep those apart, and
    keeping them apart matters more.
    """
    incoming = _fingerprint(text)
    if len(incoming) < min_shared:
        return False
    for other in existing_texts:
        prior = _fingerprint(other)
        if len(prior) < min_shared:
            continue
        shared = incoming & prior
        # Overlap coefficient, not Jaccard: one phrasing is often much longer
        # than the other, which Jaccard punishes for no good reason.
        if len(shared) >= min_shared and len(shared) / min(len(incoming), len(prior)) >= threshold:
            return True
    return False


def add_adjustment(conn, recipe_id, text, kind="technique", cook_id=None,
                   status="confirmed", source="manual", ingredient_change=None,
                   step_index=None, step_revision=None):
    """Duplicates and near-duplicates are skipped so the same fix mentioned twice
    doesn't pile up.

    `status` defaults to 'confirmed' because manual entry means you already decided.
    Anything model-inferred MUST pass status='suggested' — see the module docstring."""
    text = (text or "").strip()
    if not text:
        return None
    existing = conn.execute(
        "SELECT id FROM adjustments WHERE recipe_id = ? AND lower(text) = lower(?)",
        (recipe_id, text)).fetchone()
    if existing:
        return existing["id"]
    prior = [r["text"] for r in conn.execute(
        "SELECT text FROM adjustments WHERE recipe_id = ? AND status != 'rejected'",
        (recipe_id,)).fetchall()]
    if _is_duplicate(text, prior):
        # Return the row it duplicates, not None. Callers use this id to promote
        # and apply ("make that permanent" about something said a minute ago),
        # and returning None made that a silent no-op.
        near = conn.execute(
            "SELECT id, text FROM adjustments WHERE recipe_id = ? AND status != 'rejected'",
            (recipe_id,)).fetchall()
        for row in near:
            if _is_duplicate(text, [row["text"]]):
                return row["id"]
        return None
    if ingredient_change is not None and not isinstance(ingredient_change, str):
        ingredient_change = json.dumps(ingredient_change)
    cur = conn.execute(
        """INSERT INTO adjustments (recipe_id, cook_id, kind, text, status, source,
                                    ingredient_change, step_index, step_revision)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (recipe_id, cook_id, kind, text, status, source, ingredient_change,
         step_index, step_revision))
    return cur.lastrowid


def apply_adjustment(conn, adjustment_id):
    """Write a confirmed amendment into the recipe itself.

    Ingredient swaps edit the ingredient list in place; a step revision replaces
    that step. Whatever is replaced is stored on the adjustment first, so the
    amendment history can show before/after and `revert_adjustment` can undo it.
    Idempotent — applying twice is a no-op.

    Returns True if the recipe actually changed. False means the adjustment
    carried no structured change and is only a note — the caller MUST surface
    that rather than assume success, or "add the cheese to the ingredients"
    silently becomes a sticky note."""
    row = conn.execute("SELECT * FROM adjustments WHERE id = ?", (adjustment_id,)).fetchone()
    if not row or row["applied_at"]:
        return False
    adj = dict(row)
    recipe = get_recipe(conn, adj["recipe_id"])
    if not recipe:
        return False

    before = {}

    change = adj.get("ingredient_change")
    if change:
        try:
            change = json.loads(change)
        except (TypeError, json.JSONDecodeError):
            change = None
    if change:
        display = list(recipe["ingredients"])
        struct = list(recipe["ingredients_structured"])
        aligned = len(struct) == len(display)
        before["ingredients"] = list(display)
        before["ingredients_structured"] = list(struct) if aligned else []

        target = (change.get("removes") or "").strip().lower()
        hit = None
        if target:
            for i, line in enumerate(display):
                item = (struct[i].get("item", "") if aligned else "").lower()
                if target in line.lower() or (item and item in target):
                    hit = i
                    break

        adds = change.get("adds")
        if hit is not None and adds:                       # substitution, in place
            display[hit] = _render_ingredient(adds, fallback=display[hit])
            if aligned:
                struct[hit] = adds
        elif hit is not None:                              # dropped
            display.pop(hit)
            if aligned:
                struct.pop(hit)
        elif adds:                                         # something extra
            display.append(_render_ingredient(adds))
            if aligned:
                struct.append(adds)

        update_recipe(conn, adj["recipe_id"], ingredients=display,
                      ingredients_structured=struct if aligned else [])

    idx, revision = adj.get("step_index"), (adj.get("step_revision") or "").strip()
    if idx and revision and 1 <= idx <= len(recipe["steps"]):
        steps = list(recipe["steps"])
        before["steps"] = list(steps)
        steps[idx - 1] = revision
        update_recipe(conn, adj["recipe_id"], steps=steps)

    if before:
        conn.execute(
            "UPDATE adjustments SET applied_before = ?, applied_at = datetime('now') WHERE id = ?",
            (json.dumps(before), adjustment_id))
        return True
    return False


def revert_adjustment(conn, adjustment_id):
    """Undo an applied amendment, restoring exactly what it replaced."""
    row = conn.execute("SELECT * FROM adjustments WHERE id = ?", (adjustment_id,)).fetchone()
    if not row or not row["applied_before"]:
        return
    try:
        before = json.loads(row["applied_before"])
    except (TypeError, json.JSONDecodeError):
        return
    update_recipe(conn, row["recipe_id"], **before)
    conn.execute(
        "UPDATE adjustments SET applied_before = NULL, applied_at = NULL WHERE id = ?",
        (adjustment_id,))


def _render_ingredient(struct, fallback=""):
    """{qty,unit,item} -> '60g pecorino'."""
    if not isinstance(struct, dict):
        return fallback
    parts = [str(struct.get(k) or "").strip() for k in ("qty", "unit", "item")]
    line = " ".join(p for p in parts if p)
    return line or fallback


def sync_recipe(conn, recipe_id):
    """Apply any confirmed amendment that hasn't been applied yet.

    Several routes can confirm an adjustment — the cook chat, the Keep button,
    the end-of-cook review, the manual form — and every one of them has to
    remember to apply it. They didn't, and the failure was invisible: the
    adjustment looked saved while the ingredient list never changed. This runs
    on every recipe view so the text always catches up with what was confirmed,
    regardless of which path got there."""
    pending = conn.execute(
        """SELECT id FROM adjustments
           WHERE recipe_id = ? AND status = 'confirmed' AND applied_at IS NULL
             AND (ingredient_change IS NOT NULL OR step_revision IS NOT NULL)
           ORDER BY id""", (recipe_id,)).fetchall()
    applied = 0
    for row in pending:
        if apply_adjustment(conn, row["id"]):
            applied += 1
    return applied


def amendments(conn, recipe_id):
    """The change log: confirmed adjustments, newest first, with what each
    replaced. This is the catalogue at the bottom of the recipe."""
    rows = list_adjustments(conn, recipe_id, status="confirmed")
    out = []
    for adj in rows:
        entry = dict(adj)
        entry["before"] = None
        if adj.get("applied_before"):
            try:
                b = json.loads(adj["applied_before"])
                idx = adj.get("step_index")
                if "steps" in b and idx:
                    entry["before"] = b["steps"][idx - 1]
                elif "ingredients" in b:
                    now = set(get_recipe(conn, recipe_id)["ingredients"])
                    gone = [i for i in b["ingredients"] if i not in now]
                    entry["before"] = gone[0] if gone else None
            except (TypeError, json.JSONDecodeError, IndexError, KeyError):
                pass
        out.append(entry)
    return list(reversed(out))


def list_adjustments(conn, recipe_id, status="confirmed"):
    """status=None returns every row regardless of state."""
    sql = "SELECT * FROM adjustments WHERE recipe_id = ?"
    params = [recipe_id]
    if status:
        sql += " AND status = ?"
        params.append(status)
    return [dict(r) for r in conn.execute(sql + " ORDER BY created_at", params).fetchall()]


def pending_adjustments(conn, cook_id):
    """Suggestions raised during one cook, awaiting the end-of-cook 'keep these?' step."""
    return [dict(r) for r in conn.execute(
        "SELECT * FROM adjustments WHERE cook_id = ? AND status = 'suggested' ORDER BY id",
        (cook_id,)).fetchall()]


def set_adjustment_status(conn, adjustment_id, status):
    conn.execute("UPDATE adjustments SET status = ? WHERE id = ?", (status, adjustment_id))


def delete_adjustment(conn, adjustment_id):
    conn.execute("DELETE FROM adjustments WHERE id = ?", (adjustment_id,))


# ---------------------------------------------------------------- media

def add_media(conn, storage_key, kind, *, recipe_id=None, cook_id=None, mime_type="image/jpeg",
              position=0, width=None, height=None, bytes_=None, caption=None):
    cur = conn.execute(
        """INSERT INTO media (recipe_id, cook_id, kind, storage_key, mime_type,
                              position, width, height, bytes, caption)
           VALUES (?,?,?,?,?,?,?,?,?,?)""",
        (recipe_id, cook_id, kind, storage_key, mime_type, position,
         width, height, bytes_, caption))
    return cur.lastrowid


def get_media(conn, media_id):
    row = conn.execute("SELECT * FROM media WHERE id = ?", (media_id,)).fetchone()
    return dict(row) if row else None


def list_media(conn, recipe_id=None, cook_id=None, kind=None):
    sql, params = "SELECT * FROM media WHERE 1=1", []
    if recipe_id is not None:
        sql += " AND recipe_id = ?"; params.append(recipe_id)
    if cook_id is not None:
        sql += " AND cook_id = ?"; params.append(cook_id)
    if kind:
        sql += " AND kind = ?"; params.append(kind)
    return [dict(r) for r in conn.execute(sql + " ORDER BY position, id", params).fetchall()]


def next_position(conn, recipe_id):
    """Next slot for a multi-page cookbook scan."""
    row = conn.execute(
        "SELECT COALESCE(MAX(position), -1) + 1 FROM media WHERE recipe_id = ?",
        (recipe_id,)).fetchone()
    return row[0]


# ---------------------------------------------------------------- imports

# ---------------------------------------------------------------- plans

def latest_plan(conn, resume_hours=12):
    """The current planning conversation, or a fresh one.

    Planning is bursty — you think about dinner over a few minutes, then come
    back later about something else entirely. Resuming a thread from days ago
    would drag stale context into a new question, so anything older starts over."""
    row = conn.execute(
        "SELECT * FROM plans WHERE created_at > datetime('now', ?) ORDER BY id DESC LIMIT 1",
        (f"-{int(resume_hours)} hours",)).fetchone()
    if row:
        return dict(row)
    cur = conn.execute("INSERT INTO plans DEFAULT VALUES")
    return {"id": cur.lastrowid, "title": "Planning"}


def add_plan_message(conn, plan_id, role, content):
    conn.execute("INSERT INTO plan_messages (plan_id, role, content) VALUES (?,?,?)",
                 (plan_id, role, content))


def list_plan_messages(conn, plan_id):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM plan_messages WHERE plan_id = ? ORDER BY id", (plan_id,)).fetchall()]


def clear_plan(conn, plan_id):
    conn.execute("DELETE FROM plan_messages WHERE plan_id = ?", (plan_id,))
    conn.execute("DELETE FROM plans WHERE id = ?", (plan_id,))


# ---------------------------------------------------------------- shopping lists

def create_shopping_list(conn, recipe_ids, items, name=None):
    """Snapshot a computed list into a saved one."""
    cur = conn.execute(
        "INSERT INTO shopping_lists (name, recipe_ids) VALUES (?,?)",
        (name, json.dumps(list(recipe_ids))))
    list_id = cur.lastrowid
    for item in items:
        conn.execute(
            """INSERT INTO shopping_items (list_id, name, quantity, category,
                                           for_recipes, source, split)
               VALUES (?,?,?,?,?,?,?)""",
            (list_id, item["name"], item.get("quantity"), item.get("category", "other"),
             ", ".join(item.get("recipes", [])), item.get("source", "recipe"),
             1 if item.get("split") else 0))
    return list_id


def get_shopping_list(conn, list_id):
    row = conn.execute("SELECT * FROM shopping_lists WHERE id = ?", (list_id,)).fetchone()
    if not row:
        return None
    out = dict(row)
    out["recipe_ids"] = json.loads(out["recipe_ids"] or "[]")
    return out


def list_shopping_lists(conn):
    """History, newest first, with progress so you can see what's still open."""
    rows = [dict(r) for r in conn.execute(
        "SELECT * FROM shopping_lists ORDER BY created_at DESC").fetchall()]
    for r in rows:
        r["recipe_ids"] = json.loads(r["recipe_ids"] or "[]")
        counts = conn.execute(
            "SELECT COUNT(*), COALESCE(SUM(done),0) FROM shopping_items WHERE list_id = ?",
            (r["id"],)).fetchone()
        r["total"], r["bought"] = counts[0], counts[1]
    return rows


def shopping_items(conn, list_id):
    return [dict(r) for r in conn.execute(
        "SELECT * FROM shopping_items WHERE list_id = ? ORDER BY done, id",
        (list_id,)).fetchall()]


def add_shopping_item(conn, list_id, name, quantity=None, category="other"):
    name = (name or "").strip()
    if not name:
        return None
    cur = conn.execute(
        """INSERT INTO shopping_items (list_id, name, quantity, category, source)
           VALUES (?,?,?,?,'manual')""", (list_id, name, quantity, category or "other"))
    return cur.lastrowid


def toggle_shopping_item(conn, item_id):
    """Returns the row's new state, so a caller can answer a tick without
    re-reading the whole list."""
    conn.execute("UPDATE shopping_items SET done = 1 - done WHERE id = ?", (item_id,))
    row = conn.execute(
        "SELECT list_id, done FROM shopping_items WHERE id = ?", (item_id,)).fetchone()
    return dict(row) if row else None


def delete_shopping_item(conn, item_id):
    """Returns the list the item belonged to, for the same reason."""
    row = conn.execute(
        "SELECT list_id FROM shopping_items WHERE id = ?", (item_id,)).fetchone()
    conn.execute("DELETE FROM shopping_items WHERE id = ?", (item_id,))
    return dict(row) if row else None


def shopping_progress(conn, list_id):
    """Bought and total for one list, without loading its items."""
    row = conn.execute(
        "SELECT COUNT(*) AS total, COALESCE(SUM(done), 0) AS bought "
        "FROM shopping_items WHERE list_id = ?", (list_id,)).fetchone()
    return {"total": row["total"], "bought": row["bought"]}


def delete_shopping_list(conn, list_id):
    conn.execute("DELETE FROM shopping_lists WHERE id = ?", (list_id,))


def add_import(conn, raw_text, recipe_id=None, kind="conversation"):
    cur = conn.execute(
        "INSERT INTO imports (recipe_id, kind, raw_text) VALUES (?,?,?)",
        (recipe_id, kind, raw_text))
    return cur.lastrowid


# ---------------------------------------------------------------- dinners

# Two people eat each dinner; a pot of 4 servings is two dinners. Used only to
# guess leftovers, never to scale a logged figure.
HOUSEHOLD = 2
# Only these count as dinner when marked cooked. An unfiled recipe is left out
# (a brownie pudding with no category got logged as dinner in testing); the
# nightly check asks about any night that ends up empty.
DINNER_TYPES = {"main", "soup", "pasta", "salad", "handheld", "side"}


def add_dinner(conn, day, *, recipe_id=None, text=None, portion=1.0, leftovers=False,
               source="told", cook_id=None, satfat_g=None, calories=None):
    """Log one dish of one day's dinner. For a recipe, the per-person figures
    come from the recipe (times the portion) unless given, and its title is
    kept in `text` so the log still reads right if the recipe is deleted.

    The same dish twice on one day is one dinner, not two: the existing row's
    id comes back instead (the bot logging "we had the soup" after `cooked`
    already did would otherwise count its saturated fat twice)."""
    if source == "none":
        dup = conn.execute("SELECT id FROM dinners WHERE day = ? AND source = 'none'",
                           (day,)).fetchone()
    elif recipe_id is not None:
        dup = conn.execute("SELECT id FROM dinners WHERE day = ? AND recipe_id = ?",
                           (day, recipe_id)).fetchone()
    else:
        dup = conn.execute(
            "SELECT id FROM dinners WHERE day = ? AND recipe_id IS NULL AND lower(text) = lower(?)",
            (day, (text or "").strip())).fetchone()
    if dup:
        return dup[0]
    if recipe_id is not None:
        r = get_recipe(conn, recipe_id)
        if r:
            text = text or r["title"]
            if satfat_g is None and r.get("satfat_per_serving") is not None:
                satfat_g = round(r["satfat_per_serving"] * portion, 1)
            if calories is None and r.get("calories_per_serving"):
                calories = round(r["calories_per_serving"] * portion)
    cur = conn.execute(
        """INSERT INTO dinners (day, recipe_id, text, portion, leftovers, satfat_g,
                                calories, source, cook_id)
           VALUES (?,?,?,?,?,?,?,?,?)""",
        (day, recipe_id, text, portion, 1 if leftovers else 0, satfat_g, calories,
         source, cook_id))
    return cur.lastrowid


def dinner_from_cook(conn, cook_id, day=None):
    """A recipe marked cooked is that evening's dinner, unless it's a breakfast,
    dessert, sauce or drink, or that cook is already logged. Returns the new
    dinner id or None."""
    cook = conn.execute("SELECT * FROM cooks WHERE id = ?", (cook_id,)).fetchone()
    if not cook or cook["abandoned_at"]:
        return None
    if conn.execute("SELECT 1 FROM dinners WHERE cook_id = ?", (cook_id,)).fetchone():
        return None
    r = get_recipe(conn, cook["recipe_id"])
    if not r or r.get("meal_type") not in DINNER_TYPES:
        return None
    # cooked_at is UTC (datetime('now')); an evening cook in California is
    # already tomorrow in UTC, so the day comes from local time.
    day = day or conn.execute("SELECT date(?, 'localtime')",
                              (cook["cooked_at"],)).fetchone()[0]
    if conn.execute("SELECT 1 FROM dinners WHERE day = ? AND recipe_id = ?",
                    (day, r["id"])).fetchone():
        return None
    return add_dinner(conn, day, recipe_id=r["id"], source="cooked", cook_id=cook_id)


def remove_dinner(conn, dinner_id):
    return conn.execute("DELETE FROM dinners WHERE id = ?", (dinner_id,)).rowcount


def list_dinners(conn, start, end):
    """Dinner rows from start to end (inclusive, YYYY-MM-DD), oldest first."""
    return [dict(r) for r in conn.execute(
        """SELECT d.*, r.title AS recipe_title FROM dinners d
           LEFT JOIN recipes r ON r.id = d.recipe_id
           WHERE d.day BETWEEN ? AND ? ORDER BY d.day, d.id""", (start, end))]


def leftover_guess(conn, day):
    """The pot most likely being finished on `day`: a recipe cooked in the three
    days before it whose servings aren't used up by the dinners logged since.
    Counts from the LATEST cook of that recipe, so a second pot starts fresh.
    Returns {recipe_id, title, servings_left} or None."""
    rows = conn.execute(
        """SELECT d.recipe_id, MAX(d.day) AS first_day, r.title,
                  COALESCE(r.servings_count, r.satfat_servings) AS servings
           FROM dinners d JOIN recipes r ON r.id = d.recipe_id
           WHERE d.leftovers = 0 AND d.day < ? AND d.day >= date(?, '-3 days')
           GROUP BY d.recipe_id ORDER BY first_day DESC""", (day, day)).fetchall()
    for row in rows:
        if not row["servings"]:
            continue
        eaten = conn.execute(
            """SELECT COALESCE(SUM(portion), 0) FROM dinners
               WHERE recipe_id = ? AND day >= ? AND day < ?""",
            (row["recipe_id"], row["first_day"], day)).fetchone()[0] * HOUSEHOLD
        left = row["servings"] - eaten
        if left >= HOUSEHOLD:
            return {"recipe_id": row["recipe_id"], "title": row["title"],
                    "servings_left": left}
    return None


if __name__ == "__main__":
    init()
    print(f"initialised {DB_PATH}")
