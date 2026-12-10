# Workouts

A home dumbbell program as a living document, every set logged, and a coach
that knows both. Flask + Jinja + SQLite, no build step, installable on a phone.

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                      # everything in it is optional locally
.venv/bin/python app.py                   # http://localhost:5011, seeds the starter program on first run
```

Edit `seed.py` to put in your own program **before** the first run (after that,
the program lives in the database and changes through the app). For sample
history: `WORKOUTS_DB=/tmp/w.db .venv/bin/python demo_seed.py`, then start the app
with the same `WORKOUTS_DB`.

- **SPEC.md**: what the app does and what needs an API key.
- **CLAUDE.md**: how the code is organized, for Claude Code.
