# Shop

An AI assistant's shopping research as a photo feed on your phone, instead of a
document full of links. Flask + SQLite + Jinja, no build step.

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python app.py                       # http://localhost:5013
.venv/bin/python -m unittest discover tests
./shop -h                                     # the command your assistant uses to fill it
```

For sample data: `SHOP_DATA=/tmp/shop .venv/bin/python demo_seed.py`, then start the app
with the same `SHOP_DATA`.

- **SPEC.md**: how the app and the assistant work together.
- **CLAUDE.md**: how the code is organized, for Claude Code.
