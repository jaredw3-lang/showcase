# Home assistant showcase

A personal assistant on an always-on computer at home, built with Claude Code: a Claude
Code session you text on Telegram, a to-do list that doesn't forget, and the small apps it
drives. Each app runs as a **live demo** with made-up data, and every piece is a **starting
point** for your own copy.

## What's here

| Folder | What it is |
|---|---|
| [assistant](assistant) | **The hub.** Claude Code on Telegram: runner, instructions, memory template, scheduled jobs, sign-in and card tools, plus [the always-on Mac setup](assistant/MAC-SETUP.md) and [the safety model](assistant/SECURITY.md) |
| [apps/chief-of-staff](apps/chief-of-staff) | To-dos, calendar, plans, trips and projects; the assistant's switchboard (`cos`) |
| [todo-agent](todo-agent) | Each evening, opens Claude sessions that try items on the to-do list |
| [apps/recipe-book](apps/recipe-book) | Every recipe you cook, getting better each time you make it |
| [apps/shop](apps/shop) | The assistant's shopping research as a swipeable photo feed |
| [apps/budget](apps/budget) | What you spent this week or month, by category |
| [apps/workouts](apps/workouts) | A home dumbbell program as a living document, every set logged, with a coach |
| [apps/golf-caddie](apps/golf-caddie) | An on-course caddie that knows your game, a practice coach, Wolf and Vegas |

The apps share one shape: Python + Flask + Jinja + SQLite, no build step, installable on a
phone's home screen, AI features optional. Each has a command the assistant uses.

## Build your own copy with Claude Code

1. **The computer:** read [assistant/MAC-SETUP.md](assistant/MAC-SETUP.md).
2. **The assistant:** open `assistant/` in Claude Code and paste the prompt in its README.
3. **Any app:** open its folder in Claude Code and paste:

   > Read SPEC.md and CLAUDE.md in this folder. Set this app up for me to run locally,
   > tell me which keys or accounts I need (and which features work without them),
   > then ask me what I'd like to change for my own use.

The made-up household is **Alex** and **Sam**; ask Claude to rename them to yours.

## Demo mode

`DEMO_MODE=1` (see `shared/demo.py`, copied into each app) adds a banner, removes the AI key,
turns off Flask's debugger, and blocks the actions that would reach real accounts or start
programs on the server. Each app's `demo_seed.py` builds its made-up data.

## Hosting the demos

`site/` is the landing page; `deploy/` runs the demos on a Linux server with pm2 and Caddy
(or nginx), on ports 6101-6106. On the server:

```sh
git clone <this repo> /srv/showcase && cd /srv/showcase
DEMO_HOME_URL=https://demo.example.com deploy/install.sh
```

Then add the site blocks from `deploy/Caddyfile.example` (or `nginx.conf.example`) with your
domain. Every demo resets to fresh data at 4am and on every restart.
