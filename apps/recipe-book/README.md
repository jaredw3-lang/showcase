# Recipe Book

Every recipe you cook, in one place, getting better each time you make it.
Flask + Jinja + SQLite, no build step, installable on a phone's home screen.

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                      # everything in it is optional locally
.venv/bin/python app.py                   # http://localhost:5002
.venv/bin/python -m unittest discover tests
```

Want sample data to click around? `RECIPE_DATA=/tmp/recipes-demo .venv/bin/python demo_seed.py`,
then start the app with the same `RECIPE_DATA`.

- **SPEC.md**: what the app does, feature by feature, and what needs an API key.
- **CLAUDE.md**: how the code is organized, for Claude Code (and for you).
