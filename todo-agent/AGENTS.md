# Working on To-do Agent

Read `README.md` first. Standing rules are in `~/ai-memory/AGENTS.md` (branch,
PR, merge it yourself; never push to `main`).

- **Never write to the Chief of Staff database directly.** Read it with
  `mode=ro`; every change goes through `~/code/chief-of-staff/cos`, so it's logged.
- **The agent marks a to-do done when its own work finishes it** (Alex,
  2026-10-13), through `cos done`. It never drops or re-dates one.
- **The ask-first rule lives in `build_prompt`.** It covers sending, buying,
  booking, paying, approving, signing, submitting, cancelling and deleting.
  Don't loosen it without Alex saying so. `tests/test_doer.py` checks the
  wording is still there.
- Tests must never touch the live DB, tmux, Claude or Telegram: pass fakes
  (`ask=`, `start=`, `tell=`) and a scratch DB.
- After changing the plist, rerun `mac/install.sh`.
