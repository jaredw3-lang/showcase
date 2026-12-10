# Assistant: a Claude Code session you text on Telegram

The hub of the whole setup. It isn't a separate AI product: it's Claude Code itself,
running all the time on a computer at home, with the Telegram plugin as its front door.
You text it from your phone; it reads and changes your apps through their commands
(`cos`, `shop`, `recipes`), runs errands in its own browser, and keeps its memory in a
folder of plain Markdown notes.

```
   your phone                          the computer at home (always on)
 ┌──────────┐   Telegram    ┌───────────────────────────────────────────────┐
 │ Telegram ├──────────────►│ Claude Code session  (tmux "claude-tg")       │
 │ Action   │   voice       │   + bot-instructions.md   (how to behave)     │
 │ Button   ├──────────────►│   + ~/ai-memory           (what it knows)     │
 └──────────┘               │   + Bot Chrome            (errands, sign-ins) │
                            │      │                                        │
                            │      ├── cos      → Chief of Staff (to-dos,   │
                            │      │              calendar, trips, jobs)    │
                            │      ├── shop     → Shop                      │
                            │      ├── recipes  → Recipe Book               │
                            │      ├── signin / paycard → 1Password         │
                            │      └── mailme   → your own inbox            │
                            │                                               │
                            │ launchd: reminders every minute, nightly      │
                            │ notes filing, Sunday weekly review            │
                            └───────────────────────────────────────────────┘
```

## What's here

| Piece | What it does |
|---|---|
| `bin/run.sh` | Keeps Claude running in tmux session `claude-tg` with the Telegram plugin, and sends `/clear` after 30 quiet minutes so each new request starts small. Skips the clear while it's working or a question is on screen. launchd restarts it if it exits. |
| `bot-instructions.md` | Added to the system prompt: memory lives in `~/ai-memory`, log every task, where reminders go, how to sign in, pay and email files, and the security rules. A template: rename and extend it. |
| `telegram-settings.json` | Turns on the Telegram plugin for this session only, lets it read photos you send, the startup hook, and **standing rules for Claude's safety check**: filling checkout forms for a store you named is fine; the final pay click only after your "place it". |
| `bin/session-start` | On startup and every `/clear`: hands the fresh conversation `open-threads.md` and pending reminders. Nothing else; everything older is looked up on demand. |
| `bin/log` | Appends a line to `~/ai-memory/journal/<today>.md`. |
| `bin/voice` | Types text into the bot's session as if you'd sent it: the iPhone Action Button (through Chief of Staff's `/api/voice`), the Shop app's "Tell the bot", and bot jobs from the Scheduled tab. Never types while a question is on the bot's screen. |
| `bin/remind` | Repeating Telegram reminders (sent straight from the Telegram API every minute), and `--to-bot` jobs that start the bot on a task at a set time (booking a campsite the minute it opens). One-off reminders go to Chief of Staff. |
| `bin/signin` | Signs the bot in to a site in **Bot Chrome** (its own profile, debugging port 9334) with a login from a 1Password vault. The password goes from 1Password into the page; the bot only sees "signed in" or the error. `--signup` fills a new account's password boxes. |
| `bin/paycard` | Fills a checkout's card fields (also inside payment iframes) from the same vault. Prints only the card's name and last 4, never clicks pay, pings you on every real fill, and refuses a second fill on the same site within 15 minutes. `--check` finds the boxes first without touching a card. |
| `bin/mailme` | Emails a file to you, and only you: the recipient is the sending account itself. Refuses files from code, notes and hidden folders, and anything that looks like a password or key. |
| `bin/recipes` | The Recipe Book app from the command line: read recipes, plan meals, log dinners, make shopping lists. |
| `bot-mcp.json` | Gives the bot Playwright browser tools (`mcp__botchrome__*`) that drive Bot Chrome. |
| `bin/nightly.sh` + `nightly-prompt.md` | 3:30am: a short Claude run files the day's journal into topic notes, tidies `open-threads.md`, and commits `~/ai-memory`. |
| `bin/weekly-review` + `weekly-review-prompt.md` | Sunday 10am: a Claude session reviews the week (stale notes, what frustrated you, from `bin/week-digest`), fixes the obvious, and leaves numbered suggestions you answer in the Claude app. |
| `launchd/` + `install.sh` | The background services above. `./install.sh` installs them (and restarts the bot). |
| `memory-template/` | A starting `~/ai-memory`: the map file every agent loads, open threads, journal, topic folders. |

## Set it up

You need a Mac (or any always-on computer; the services here are macOS launchd jobs),
Claude Code signed in, tmux, and a Telegram bot token from @BotFather. Optional:
1Password with a service account (sign-ins and cards), Node (Bot Chrome tools), and the
apps in `../apps`.

Open this folder in Claude Code and paste:

> Read README.md, MAC-SETUP.md and SECURITY.md. Set this assistant up on this Mac for me:
> copy it to ~/code/assistant, start ~/ai-memory from memory-template, rename Alex to me in
> bot-instructions.md and telegram-settings.json, pair the Telegram plugin with my bot
> token and lock it to my user id, then install the services. Ask me before each step that
> needs a password, a permission dialog or a purchase.

Then text your bot "hi". Tests: `python3 -m unittest discover tests`.
