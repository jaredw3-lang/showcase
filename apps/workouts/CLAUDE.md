# Workouts: notes for Claude

Read SPEC.md first. How the code is shaped:

- **Stack:** Flask + Jinja + SQLite via `sqlite3`, no ORM, no build step. Python 3.11+.
- **`app.py`** routes; **`db.py`** every query plus `apply_change` / `revert_change`;
  **`ai.py`** the only file that calls a model; **`coach.py`** builds the coach's context
  (program, recent sessions, learnings) and its tools; **`importer.py`** turns a doc into
  workouts for review; **`md.py`** the tiny markdown renderer for pages; **`seed.py`** the
  starting program.
- **Suggested vs confirmed:** program changes and learnings the model infers are saved as
  `suggested` unless the user explicitly asked for them. Only confirmed changes touch the program.
- **Sessions snapshot the workout** at start. Don't read the live program when showing an old session.
- **`CREATE TABLE IF NOT EXISTS` never adds columns** to an existing table; add a migration
  when you add a column.
- **AI is optional:** check `ai.available()`; the UI explains when the coach is off.
- **`demo.py` / `demo_seed.py`** are for the public demo (`DEMO_MODE=1`) and inert otherwise.

## Adapting it

Start with `seed.py` (your own program), the exercise → muscle map in `muscles.py`, and the
coach's instructions in `coach.py`.
