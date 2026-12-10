# Budget: notes for Claude

Read SPEC.md first. How the code is shaped:

- **Stack:** Flask + Jinja + SQLite via `sqlite3`, no ORM, no build step. Python 3.11+.
- **`db.py`** owns all SQL and the spending sums (`totals`, `by_category`, `history`,
  `monthly`); **`importer.py`** parses bank CSVs into plain dicts; **`monarch_sync.py`** pulls
  from Monarch; **`alerts.py`** finds charges worth a second look; **`chat.py`** the chat and
  its tools; **`ai.py`** the only file that calls a model.
- **Category of a transaction** = your override if set, else the bank's category, else Other
  (`db.CATEGORY_SQL`). Rules set the override.
- **Money out is negative.** Transfers (card payments, moving money between accounts) are
  excluded from spending; get `kind` right when adding a source.
- **Migrations:** `CREATE TABLE IF NOT EXISTS` never adds a column; add new columns to
  `db.MIGRATIONS`.
- **Tests:** `python -m unittest discover tests` (fixtures in `tests/fixtures`, all made up).
- **`demo.py` / `demo_seed.py`** are for the public demo (`DEMO_MODE=1`) and inert otherwise.

## Adapting it

Common first changes: your own `db.CATEGORIES`, a parser for your bank's CSV format in
`importer.py`, or dropping Monarch if you don't use it.
