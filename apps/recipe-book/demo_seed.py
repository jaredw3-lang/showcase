"""Build a fresh demo library: a dozen recipes, some cooks, a plan and a list.

    RECIPE_DATA=/tmp/recipe-demo python3 demo_seed.py

Deletes the database in RECIPE_DATA (or ./data) first, so running it again
resets the demo. The recipes are simple home-cooking originals written for
the demo, not copied from any book or site.
"""
import datetime
import os

import db

R = [
    dict(title="Sheet-pan chicken thighs with lemon and potatoes", meal_type="main", occasion="weeknight",
         servings="Serves 4", total_time="about 50 minutes", tags="chicken,sheet-pan",
         ingredients=["8 bone-in chicken thighs", "1½ lb small potatoes, halved", "1 lemon, sliced thin",
                      "6 garlic cloves, smashed", "2 tbsp olive oil", "1 tsp smoked paprika", "Salt and pepper",
                      "Handful of parsley, chopped"],
         steps=["Heat the oven to 425°F.", "Toss potatoes, lemon and garlic with half the oil and a big pinch of salt on a sheet pan.",
                "Season the chicken with paprika, salt and pepper; nestle skin side up among the potatoes and drizzle with the rest of the oil.",
                "Roast 40–45 minutes, until the skin is deep golden and the potatoes are tender.",
                "Scatter parsley and squeeze the roasted lemon over everything."],
         cal=610, sat=6.5),
    dict(title="Weeknight tomato and white bean soup", meal_type="soup", occasion="weeknight",
         servings="Serves 4", total_time="30 minutes", tags="vegetarian,soup",
         ingredients=["2 tbsp olive oil", "1 onion, diced", "3 garlic cloves, sliced", "1 can (28 oz) crushed tomatoes",
                      "2 cans cannellini beans, drained", "4 cups vegetable stock", "2 big handfuls of baby spinach",
                      "Parmesan rind (optional)", "Salt, pepper, chili flakes"],
         steps=["Soften the onion in the oil with a pinch of salt, about 8 minutes. Add garlic and chili for 1 minute.",
                "Add tomatoes, beans, stock and the parmesan rind. Simmer 15 minutes.",
                "Mash a cup of the beans against the side of the pot to thicken.",
                "Stir in the spinach until wilted. Season and serve with toast."],
         cal=320, sat=1.5),
    dict(title="Crispy rice bowls with salmon and cucumber", meal_type="main", occasion="weeknight",
         servings="Serves 2", total_time="35 minutes", tags="fish,rice",
         ingredients=["2 salmon fillets", "2 cups cooked rice, ideally day-old", "1 cucumber, sliced",
                      "2 scallions, sliced", "1 avocado", "2 tbsp soy sauce", "1 tbsp rice vinegar",
                      "1 tsp honey", "1 tbsp neutral oil", "Sesame seeds"],
         steps=["Whisk soy, vinegar and honey. Toss the cucumber in a spoonful of it.",
                "Press the rice into a hot oiled skillet and leave it alone 6–8 minutes until crisp underneath.",
                "Roast or pan-sear the salmon, about 8 minutes, and brush with the remaining sauce.",
                "Build bowls: crispy rice, flaked salmon, cucumber, avocado, scallions, sesame."],
         cal=680, sat=4.0),
    dict(title="Pasta with roasted cherry tomatoes and ricotta", meal_type="pasta", occasion="weeknight",
         servings="Serves 4", total_time="35 minutes", tags="vegetarian,pasta",
         ingredients=["1 lb short pasta", "2 pints cherry tomatoes", "4 garlic cloves", "3 tbsp olive oil",
                      "1 cup ricotta", "Zest of 1 lemon", "Basil leaves", "Salt and pepper"],
         steps=["Roast tomatoes and garlic with the oil and salt at 425°F for 20 minutes, until bursting.",
                "Cook the pasta; save a cup of the water.", "Toss pasta with the tomatoes and a splash of pasta water.",
                "Season the ricotta with zest, salt and pepper; dollop on top with basil."],
         cal=560, sat=5.0),
    dict(title="Big green salad with a mustard vinaigrette", meal_type="salad", occasion="weeknight",
         servings="Serves 4 as a side", total_time="15 minutes", tags="salad,vegetarian",
         ingredients=["2 heads little gem lettuce", "1 cucumber", "1 avocado", "Handful of herbs (dill, parsley, chives)",
                      "1 tbsp Dijon mustard", "1 tbsp red wine vinegar", "3 tbsp olive oil", "1 small shallot, minced"],
         steps=["Let the shallot sit in the vinegar for 5 minutes, then whisk in mustard, oil, salt and pepper.",
                "Tear the lettuce, slice the cucumber and avocado, toss with the herbs and dressing right before serving."],
         cal=180, sat=2.0),
    dict(title="Turkey and black bean chili", meal_type="soup", occasion="weekend",
         servings="Serves 6", total_time="about 1 hour 15 minutes", tags="make-ahead,freezer",
         ingredients=["2 lb ground turkey", "1 onion, diced", "1 red pepper, diced", "4 garlic cloves",
                      "2 tbsp chili powder", "1 tbsp cumin", "1 can (28 oz) diced tomatoes", "2 cans black beans",
                      "1 cup stock", "Lime, cilantro, yogurt to serve"],
         steps=["Brown the turkey in batches; set aside.", "Soften onion and pepper, add garlic and spices for a minute.",
                "Return the turkey with tomatoes, beans and stock. Simmer 45 minutes, partly covered.",
                "Finish with lime juice; serve with cilantro and yogurt."],
         cal=430, sat=3.0),
    dict(title="Blueberry oat pancakes", meal_type="breakfast", occasion="weekend",
         servings="About 12 pancakes", total_time="25 minutes", tags="breakfast",
         ingredients=["1 cup rolled oats, blended to flour", "½ cup flour", "2 tsp baking powder", "Pinch of salt",
                      "1 cup milk", "1 egg", "2 tbsp melted butter", "1 tbsp maple syrup", "1 cup blueberries"],
         steps=["Whisk the dry ingredients, then the wet ones separately; combine without overmixing.",
                "Rest 5 minutes. Cook ¼-cup pancakes on a buttered griddle over medium, dropping blueberries on as they set.",
                "Flip when bubbles hold their shape, about 2 minutes a side."],
         cal=150, sat=2.5),
    dict(title="Garlicky roasted broccoli", meal_type="side", tags="side,vegetarian",
         servings="Serves 4", total_time="25 minutes",
         ingredients=["2 heads broccoli, cut into long florets", "3 tbsp olive oil", "4 garlic cloves, sliced",
                      "Chili flakes", "Lemon", "Salt"],
         steps=["Roast the broccoli with oil and salt at 450°F for 15 minutes.",
                "Add garlic and chili, roast 5 more minutes. Finish with lemon."],
         cal=140, sat=1.5),
    dict(title="Green herb yogurt sauce", meal_type="component", tags="sauce",
         servings="About 1 cup", total_time="5 minutes",
         ingredients=["1 cup Greek yogurt", "1 cup soft herbs", "1 garlic clove", "Juice of ½ lemon", "Salt"],
         steps=["Blend everything until green and smooth. Keeps 4 days in the fridge."],
         cal=40, sat=1.0),
    dict(title="Slow-roasted pork shoulder tacos", meal_type="handheld", occasion="weekend",
         servings="Serves 8", total_time="about 4 hours", tags="project,party",
         ingredients=["4 lb boneless pork shoulder", "2 tbsp brown sugar", "1 tbsp salt", "1 tbsp cumin",
                      "1 tbsp chipotle powder", "1 orange", "Corn tortillas", "Pickled onions, cilantro, lime"],
         steps=["Rub the pork with sugar, salt and spices; rest at least an hour or overnight.",
                "Roast covered at 300°F for 3½ hours with the orange juice, until it shreds easily.",
                "Shred, then crisp in a hot pan with some of the juices.",
                "Serve in warm tortillas with pickled onions, cilantro and lime."],
         cal=520, sat=7.5, want=1),
    dict(title="Miso-glazed eggplant", meal_type="side", tags="vegetarian,side", want=1,
         servings="Serves 4", total_time="30 minutes",
         ingredients=["2 eggplants, halved", "2 tbsp white miso", "1 tbsp mirin", "1 tsp sugar", "1 tbsp oil",
                      "Scallions and sesame"],
         steps=["Score the eggplant, brush with oil and roast cut side down at 425°F for 20 minutes.",
                "Mix miso, mirin and sugar; spread on the cut side and broil 3–4 minutes until bubbling."],
         cal=160, sat=0.5),
    dict(title="Fizzy grapefruit and rosemary spritz", meal_type="drink", tags="drink",
         servings="Makes 1", total_time="5 minutes",
         ingredients=["3 oz grapefruit juice", "1 tsp rosemary syrup", "Sparkling water", "Rosemary sprig"],
         steps=["Fill a glass with ice, add juice and syrup, top with sparkling water, garnish."],
         cal=60, sat=0.0),
]

COOKS = [  # (title, days ago, rating, verdict, notes)
    ("Sheet-pan chicken thighs with lemon and potatoes", 12, 5, "make_again", "Crispy skin everywhere this time."),
    ("Sheet-pan chicken thighs with lemon and potatoes", 3, 5, "make_again", "Doubled the garlic."),
    ("Weeknight tomato and white bean soup", 9, 4, "make_again", "Even better the next day."),
    ("Crispy rice bowls with salmon and cucumber", 6, 4, "make_again", "Rice could be crispier: use a bigger pan."),
    ("Pasta with roasted cherry tomatoes and ricotta", 15, 3, "tweak", "A bit flat. Needs more acid."),
    ("Turkey and black bean chili", 20, 5, "make_again", "Froze half."),
]


def build():
    path = db.DB_PATH
    if os.path.exists(path):
        os.remove(path)
    db.init()
    conn = db.connect()
    ids = {}
    for r in R:
        rid = db.create_recipe(conn, title=r["title"], ingredients=r["ingredients"], steps=r["steps"],
                               servings=r.get("servings"), total_time=r.get("total_time"), tags=r.get("tags", ""),
                               source_type="original", source_name="Demo kitchen",
                               meal_type=r.get("meal_type"), occasion=r.get("occasion"),
                               want_to_make=r.get("want", 0))
        ids[r["title"]] = rid
        if r.get("cal"):
            db.set_calories(conn, rid, per_serving=r["cal"])
        if r.get("sat") is not None:
            db.set_satfat(conn, rid, per_serving=r["sat"])

    now = datetime.datetime.now()
    for title, ago, rating, verdict, notes in COOKS:
        cid = db.start_cook(conn, ids[title])
        when = (now - datetime.timedelta(days=ago)).replace(hour=19, minute=0).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute("UPDATE cooks SET cooked_at = ? WHERE id = ?", (when, cid))
        if ago == 15:  # one cook with a mid-cook chat and the fix it produced
            for role, text in [
                ("user", "Tasted it and it's a bit flat. What can I do right now?"),
                ("assistant", "Roasted tomatoes lose their brightness. Right now: a squeeze of lemon and a splash of "
                              "the pasta water with a pinch of salt, tossed off the heat. Next time, add a tablespoon "
                              "of red wine vinegar to the tomatoes for the last 5 minutes of roasting."),
            ]:
                db.add_message(conn, cid, role, text)
            db.add_adjustment(conn, ids[title], "Add 1 tbsp red wine vinegar to the tomatoes for the last 5 minutes "
                              "of roasting; finish with lemon.", kind="seasoning", cook_id=cid,
                              status="confirmed", source="cook_chat")
        db.finish_cook(conn, cid, rating=rating, verdict=verdict, notes=notes)
        db.add_dinner(conn, (now - datetime.timedelta(days=ago)).date().isoformat(), recipe_id=ids[title],
                      source="cooked", cook_id=cid)
    for ago, text in [(1, "Pizza night out"), (5, "Leftover chili"), (8, "Dinner at friends'")]:
        db.add_dinner(conn, (now - datetime.timedelta(days=ago)).date().isoformat(), text=text,
                      source="out" if "out" in text or "friends" in text else "told")

    week = [ids["Crispy rice bowls with salmon and cucumber"], ids["Turkey and black bean chili"],
            ids["Big green salad with a mustard vinaigrette"]]
    db.create_shopping_list(conn, week, [
        {"name": "Salmon fillets", "quantity": "2", "category": "meat & fish", "recipes": ["Crispy rice bowls"]},
        {"name": "Ground turkey", "quantity": "2 lb", "category": "meat & fish", "recipes": ["Turkey chili"]},
        {"name": "Cucumbers", "quantity": "2", "category": "produce", "recipes": ["Crispy rice bowls", "Green salad"]},
        {"name": "Avocados", "quantity": "2", "category": "produce", "recipes": ["Crispy rice bowls", "Green salad"]},
        {"name": "Little gem lettuce", "quantity": "2 heads", "category": "produce", "recipes": ["Green salad"]},
        {"name": "Black beans", "quantity": "2 cans", "category": "pantry", "recipes": ["Turkey chili"]},
        {"name": "Diced tomatoes", "quantity": "28 oz can", "category": "pantry", "recipes": ["Turkey chili"]},
        {"name": "Greek yogurt", "quantity": "1 tub", "category": "dairy", "recipes": ["Turkey chili"]},
        {"name": "Coffee beans", "category": "other", "source": "manual"},
    ], name="This week")

    plan_id = db.latest_plan(conn)["id"]
    # The app only resumes a plan from the last 12 hours; date this one ahead so
    # it stays on screen until the next nightly reset.
    conn.execute("UPDATE plans SET created_at = datetime('now', '+12 hours') WHERE id = ?", (plan_id,))
    for role, text in [
        ("user", "Plan three dinners for this week. One should be vegetarian, and nothing over 45 minutes on a weeknight."),
        ("assistant", "Here's a week that reuses ingredients:\n\n- Mon: Crispy rice bowls with salmon (35 min)\n"
                      "- Wed: Weeknight tomato and white bean soup (30 min, vegetarian)\n"
                      "- Sat: Turkey and black bean chili: a weekend cook that leaves lunches\n\n"
                      "The big green salad goes with either of the first two. Want me to make the shopping list?"),
    ]:
        db.add_plan_message(conn, plan_id, role, text)
    conn.commit()
    print(f"demo library ready: {path} ({len(R)} recipes)")


if __name__ == "__main__":
    build()
