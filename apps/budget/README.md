# Budget

What you spent this week or this month, by category. Flask + SQLite + Jinja,
no build step, installable on a phone.

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                       # optional locally
.venv/bin/python app.py                    # http://localhost:5012
.venv/bin/python -m unittest discover tests
.venv/bin/python -m importer some.csv      # preview how a bank CSV would be read
```

For sample data: `BUDGET_DB=/tmp/b.db .venv/bin/python demo_seed.py`, then start the app
with the same `BUDGET_DB`.

- **SPEC.md**: features, data sources, and what needs which account.
- **CLAUDE.md**: how the code is organized, for Claude Code.
