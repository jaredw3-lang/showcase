# Golf Caddie: spec

A phone app for the golf course, built on your own shot data. You talk to the caddie
mid-round ("I'm slicing it", "what club from 150 into the wind?") and it answers from your
real club distances, your miss patterns and the swing fixes that work for you. Between
rounds it writes a weekly practice plan aimed at where you lose the most strokes. It also
keeps score for two betting games, with a live link friends can watch.

## Features

| Feature | Where | Needs |
|---|---|---|
| On-course caddie: voice or typed, short answers, one cue at a time | `/`, `POST /chat`, `src/caddie.py` | `ANTHROPIC_API_KEY` |
| Caddie remembers a cue that worked ("that fixed it") and promotes it after it's confirmed twice | `caddie.save_learned` | `ANTHROPIC_API_KEY` |
| My Tips: your own swing fixes, which the caddie treats as gospel | `/tips`, `src/users.py` | nothing |
| Practice: the weekly coaching note (scoreboard, takeaways, drills with targets, one on-course thought) | `/practice`, `src/weekly.py` | Arccos login + `ANTHROPIC_API_KEY`; email needs a Gmail app password |
| Player profile: real carries, misses per club, strokes-gained leaks | `src/pull.py`, `src/profile.py` | an Arccos account (unofficial API) |
| Wolf and Vegas: scoring, presses, settle-up | `/wolf`, `/vegas`, `web/*-rules.js` | nothing (runs in the browser) |
| Live watch link: friends follow the game, no login | `/watch/<id>`, `src/live.py` | nothing |
| Several golfers, each with their own tips and caddie | `users.json`, `src/adduser.py` | nothing |

Without an Arccos account the caddie still works: it coaches from your tips and general
golf knowledge, and asks about your tendencies.

**Login:** with no `users.json` and no `CADDIE_PASSWORD` it runs open as one golfer (fine on
your own network). Add users with `python src/adduser.py` before putting it online.

## Data

`data/` (or `$GOLF_DATA`): the Arccos pull, `profile.json`, `recaps/`, `live/`.
`profile/users/<name>/` (or `$GOLF_PROFILE`): each golfer's `fixes.md` and `learned.md`,
plain Markdown you can edit by hand.
