# Chief of Staff: spec

A to-do list that doesn't forget, plus the household's calendar, plans, trips and projects
on one phone-sized page. It is also the switchboard for an assistant: the Telegram bot
(`../../assistant`) reads and changes everything here with the `cos` command, and the
Scheduled tab is where the bot's recurring jobs live.

## The rules it is built on

1. **Overdue is always the first thing on the screen.** Not a filter, not a tab.
2. **Putting something off is remembered.** Every push counts (`defer_count`); after a few,
   the to-do says "pushed 4×" and its reminder gets louder, never more frequent: one alert a
   day at most, the same level only every third day.
3. **Nothing outside writes to your list.** The email scan makes *suggestions* (add this,
   or this one looks done); nothing changes until you tap accept. Things you type, or tell
   the bot, are yours and go straight on.
4. **Capture never fails quietly.** Every way in (the box, the phone, the bot, voice) goes
   through one parser (`capture.py`) that says back what it understood.
5. **One date per to-do, hard or soft.** Soft is the day you mean to do it (missed, it rolls
   to today). Hard is a real deadline (missed, it goes red under Overdue).
6. **A bot job does nothing until you approve it** on the Scheduled tab, so text the bot
   reads in an email can't plant a repeating instruction.

## Features

| Feature | Where | Needs |
|---|---|---|
| To-do list: overdue / today / upcoming / no date, steps under a to-do, snooze, push | `/`, `/tasks`, `/task/<id>` | nothing |
| Repeating to-dos (every N days, weekly, monthly, yearly, with lead days) | `/recurring`, `recur.py` | nothing |
| Quick capture with plain-English dates ("by friday" = deadline, "friday" = do day) | the box, `/capture` | nothing; `ANTHROPIC_API_KEY` for "say it all out loud" |
| Phone capture (iOS Shortcut), add-only token | `POST /api/capture` | nothing (token made on first use) |
| Reminders at a time, escalating nudges | `nudge.py`, `cos notify` | `NTFY_TOPIC` (push) or the assistant's Telegram |
| Inbox: suggestions from email, both "add this" and "this is done" | `/inbox`, `email_scan.py`, `triage.py` | Gmail app password + `ANTHROPIC_API_KEY` |
| Projects: what you're building, next step, waiting on, live git state | `/projects`, `projects.py` | nothing |
| Ideas, and **Work on this**: opens a Claude Code session on the computer in tmux, named after the project, with Remote Control on so you can steer it from the Claude app | `/projects/<id>`, `work.py` | `tmux` and `claude` on the same computer |
| Scheduled tab: the bot's jobs, repeating to-dos, and the computer's background programs | `/scheduled`, `jobs.py` | the assistant for bot jobs; macOS `launchctl` for the programs list |
| Travel: trips, what's booked and what isn't, packing list | `/travel`, `travel.py` | booking emails need Gmail + `ANTHROPIC_API_KEY`; typing works without |
| Social: plans with friends, tagged both / you / partner | `/social`, `social.py` | a shared calendar (iCloud), or reservation emails |
| Calendar: four weeks or a month, add / move / delete on the shared calendar | `/calendar`, `cal.py`, `calview.py` | iCloud app password |
| "Tell Claude what to change" box on each tab | `assistant.py` | `ANTHROPIC_API_KEY` |
| A partner login that sees Calendar, Social and Travel only | `PARTNER_PASSWORD` | nothing |
| `cos`: everything above from the command line, for the assistant | `cos.py` | nothing |

The two people are a made-up couple, **Alex** (the owner) and **Sam** (the partner). Ask
Claude to rename them to your household first (code, prompts and tests).

**Login:** set `LIFE_PASSWORD` before the app is reachable by anyone else. The intended setup
is a computer at home with the app reachable only from your own devices (for example with
Tailscale Serve); see `../../assistant/MAC-SETUP.md`.

## Data

One SQLite file, `data/life.db` (or `$LIFE_DB`). The Travel and Social tabs also write a
plain Markdown copy (`TRAVEL_NOTES`, `SOCIAL_NOTES`) into the assistant's memory folder so the
bot can answer "when's my flight" without opening the app.
