# Recipe Book: spec

A personal cookbook that learns. A recipe is always its current best version;
every change you decide on while cooking becomes part of it, with the history kept.

## Features

| Feature | Where | Needs |
|---|---|---|
| Library by dish kind (salads, mains, pasta, soups, ...), weeknight/weekend, favorites | `/`, `db.list_recipes` | nothing |
| Search | `find.py` | nothing for word match; `TYPESAFE_API_KEY` for "something cozy with chicken" style search |
| Add a recipe by typing it in | `/add/manual` | nothing |
| Add from a photo of a cookbook page or a PDF | `/add/photo`, `extract.py` | `ANTHROPIC_API_KEY` |
| Add from a link | `/add/link`, `extract.py` | `ANTHROPIC_API_KEY` |
| Turn a pasted Claude conversation into recipes and lessons | `/import`, `convo.py` | `ANTHROPIC_API_KEY` |
| Cook mode: the recipe on screen plus a helper you can ask mid-cook | `/cook/<id>`, `cook.py` | `ANTHROPIC_API_KEY` for the helper |
| Fixes from a cook become *suggested* changes; you confirm them into the recipe | `db.add_adjustment`, `db.apply_adjustment` | nothing |
| Finish a cook with a rating and verdict; the recipe as cooked is frozen with it | `/cook/<id>/finish` | nothing |
| Variations of a recipe | `parent_recipe_id` | nothing |
| Calorie and saturated-fat estimates per serving | `calories.py`, `satfat.py` | `ANTHROPIC_API_KEY` (or type your own figure) |
| Plan dinners in a chat grounded in what you've cooked | `/plan`, `plan.py` | `ANTHROPIC_API_KEY` |
| One combined shopping list from several recipes | `/shopping`, `shopping.py` | nothing |
| Dinner log (what you ate each night) | `/dinners`, logged via `agent.py` | nothing |
| Send a recipe to another person's copy of the app | `share.py` | `SHARE_SECRET` and a registry file, on both copies |
| Password login | `RECIPE_PASSWORD` | set it before putting the app online |

## Data

One SQLite file, `data/recipes.db` (or `$RECIPE_DATA/recipes.db`), photos in `data/media/`.
Main tables: `recipes`, `cooks` (with snapshots), `adjustments` (suggested / confirmed /
rejected), `messages` (cook chats), `plans` + `plan_messages`, `shopping_lists` + `shopping_items`,
`dinners`. `backup.py` makes a consistent copy.

## Running it for real

- Set `SECRET_KEY` (stable, unique per install) and `RECIPE_PASSWORD`.
- Serve it with waitress or gunicorn behind HTTPS; don't use `app.run` in production.
- `agent.py` is a command-line way in for other tools (for example a chat bot that logs dinners).
