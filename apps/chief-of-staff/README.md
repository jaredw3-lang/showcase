# Chief of Staff

To-dos, the shared calendar, plans, trips and projects on one page, and the switchboard the
Telegram assistant uses to run errands. Flask + SQLite + Jinja, no build step.

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp .env.example .env                          # everything in it is optional
.venv/bin/python app.py                       # http://localhost:5010
.venv/bin/python -m unittest discover -s tests -t .
./cos --help                                  # the command your assistant uses
```

For sample data: `LIFE_DB=/tmp/cos.db .venv/bin/python demo_seed.py`, then start the app
with the same `LIFE_DB` (and `DEMO_MODE=1` to see the demo banner and fences).

See SPEC.md for what each part does and what it needs, and CLAUDE.md for how the code is
organized.
