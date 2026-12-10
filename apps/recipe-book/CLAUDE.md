# Recipe Book: notes for Claude

Read SPEC.md first for what the app does. This file is how the code is shaped.

- **Stack:** Flask + Jinja templates + SQLite through `sqlite3` (no ORM), plain JS in
  `static/app.js`, no build step. Python 3.11+.
- **`app.py`** holds the routes; logic lives in modules: `db.py` (all SQL), `ai.py` (the only
  file that calls a model), `extract.py`, `cook.py`, `plan.py`, `convo.py`, `find.py`,
  `shopping.py`, `calories.py`, `satfat.py`, `media.py`, `share.py`.
- **Schema changes:** `CREATE TABLE IF NOT EXISTS` never adds a column to an existing table.
  Add new columns in `db._migrate` as well, or they silently never appear in an existing database.
- **Suggested vs confirmed:** anything a model infers (a fix from a cook chat, a lesson from a
  conversation) is saved as `status="suggested"` and only changes the recipe when the user
  confirms it. Keep that invariant.
- **AI is optional:** every AI feature checks `ai.available()` and the UI says it's off without
  a key. New AI features should do the same.
- **Tests:** `python -m unittest discover tests`. Run them after changes.
- **`demo.py` / `demo_seed.py`** exist for the public demo (`DEMO_MODE=1`). They do nothing in
  normal use and can be deleted from your own copy.

## Adapting it

Good first changes: rename the app (`APP_NAME`), change the dish categories (`db.MEAL_TYPES`),
point `ai.py` at a different model, or add a field to recipes (remember `_migrate`).
