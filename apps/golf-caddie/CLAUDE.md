# Golf Caddie: notes for Claude

Read SPEC.md first. How the code is shaped:

- **Stack:** Flask serving plain HTML/JS pages from `web/` (no templates, no build step),
  Python 3.11+. The game rules are plain JS modules shared by the page and the Node tests.
- **`src/server.py`** pages, login and the small API; **`src/caddie.py`** the caddie's
  system prompt (profile + tips + this week's focus) and the chat call;
  **`src/users.py`** users and the two tip files (their line formats and parsers live
  together there); **`src/pull.py`** Arccos → `data/`; **`src/profile.py`** data → player
  profile; **`src/weekly.py`** the weekly recap and email; **`src/live.py`** live games.
- **Short answers are the product.** The caddie is read at a glance mid-round: keep its
  prompt's "1-3 sentences, one cue" rule when you change it.
- **Tests:** `python -m unittest discover tests` and `npm test` (game rules).
- **`src/demo.py` / `demo_seed.py`** are for the public demo (`DEMO_MODE=1`) and inert
  otherwise.

## Adapting it

No Arccos? Skip `pull.py`/`profile.py`; write your tips on the My Tips page and the caddie
works from those. Different games? Add a `web/<game>-rules.js` with tests beside Wolf's.
