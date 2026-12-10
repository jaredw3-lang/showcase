# To-do Agent

A Claude agent that actually tries the things on Alex's to-do list (the
[Chief of Staff](../apps/chief-of-staff) app), instead of only reminding him about them.

## What it does

Every evening at 5pm (launchd) it:

1. Reads the open to-dos straight from the Chief of Staff database, **read-only**
   (snoozed ones and sub-steps are left out; steps are shown with their parent).
2. Asks a quick, cheap Claude call (Haiku) about each to-do it hasn't seen
   before: *could an agent make real progress on this?* Going to an appointment
   is a skip. Finding the email, summarizing the drawings and drafting the
   approval reply is an attempt.
3. For up to **2 new to-dos a day** (and never more than **3 sessions open**),
   opens a Claude Code session in tmux (`todo-t<id>`) with Remote Control on,
   so it shows up in the Claude app as **"To-do: <title>"**. Alex can watch it
   and reply there.
4. Sends one Telegram message saying what it's working on.

Each session does the legwork itself: email search, the browser (Alex's own
Chrome through Claude in Chrome, or Bot Chrome), sign-ins via `assistant/bin/signin`, research, drafts and form-filling. **It asks first, in the
session, before anything that goes out or is hard to undo**: sending, buying,
booking, paying, approving, signing, submitting, cancelling or deleting. When
it's done or stuck, it adds a dated `🤖` note to the to-do and reports on
Telegram (`cos tell`). When its work finishes the to-do it marks it done itself (Alex, 2026-10-13:
"don't tell me to go mark something done"). It never drops a to-do or moves its
date; that's Alex's call.

A to-do is looked at once. It's looked at again only if its title changes.
Sessions sitting idle for more than 48 hours are closed by the next evening's run.

## Commands

```sh
./doer.py run --dry-run    # triage and say what it would start; starts and records nothing
./doer.py run              # the daily pass
./doer.py try 25           # work on to-do #25 right now, no triage
./doer.py status           # what it has looked at and why; which sessions are open
./doer.py note 25 "text"   # append a dated 🤖 note to a to-do (the sessions use this)
./doer.py stop 25          # close that to-do's session
tmux attach -t todo-t25    # watch a session at the Mac
```

From the phone, ask the Telegram bot to run `~/code/todo-agent/doer.py try <id>`.

## Setup

Python 3 standard library only; it needs `claude`, `tmux` and
`~/code/chief-of-staff/cos` on the Mac.

```sh
python3 -m unittest discover tests   # never touches the live list, tmux or Telegram
mac/install.sh                        # installs the 5pm launchd job
```

Memory of what it has looked at lives in `data/state.json` (not in git).
Delete one entry to have it look at that to-do again. The prompts each
session started with are kept in `data/prompts/`.

## Things that will bite

- Sessions start in `~/code`, not elsewhere: anywhere else, Claude Code first
  asks "Do you trust this folder?" and nobody is at the Mac to answer.
- Limits are `MAX_NEW_PER_RUN` and `MAX_OPEN_SESSIONS` at the top of `doer.py`.
  A to-do that triage wanted but there was no room for isn't recorded, so the
  next run picks it up.
