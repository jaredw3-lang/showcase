#!/bin/sh
# Run hourly from cron; this script decides what (if anything) to do.
#
# The droplet runs on UTC and its cron has no CRON_TZ support, so a fixed UTC
# schedule would drift by an hour at every DST changeover — a "morning brief"
# arriving at 6am half the year. Gating on the local hour here keeps the times
# right year-round without touching the system clock.
#
# It also means quiet hours are enforced in one place: outside 07:00–21:00
# local, nothing is sent at all -- not the nudges, and not the email scan. An
# "urgent" escalation is still a phone buzz, and a to-do list is never worth
# waking someone up for.

cd "$(dirname "$0")" || exit 1

# The app lives on the Mac mini since 2026-10-11 (launchd runs this hourly; see
# mac/). The droplet copy must not also nudge or scan, or every push arrives
# twice from a database that has stopped changing.
[ "$(uname)" = "Linux" ] && exit 0
PY=./.venv/bin/python
HOUR=$(TZ=America/Los_Angeles date +%H)

# Close "Work on this" sessions that finished 12+ hours ago. Silent, so it runs
# before the quiet-hours gate: a session done at 8pm shouldn't wait until 7am.
$PY cos.py work-sweep >/dev/null

# Quiet hours first, and once, so everything below inherits them. This used to
# live in the *) branch of the dispatch below, which worked while there was
# exactly one job per hour; it stops working the moment something needs to run
# EVERY waking hour, as the email scan does.
case "$HOUR" in
    0[0-6]|21|22|23) exit 0 ;;                  # 21:00–06:59 local: silence
esac

# ---- Email scan: every three daytime hours. -----------------------------
#
# It used to run every waking hour, which was expensive because ordinary mail
# was repeatedly sent to Opus. That failure mode is gone: every reviewed
# Message-ID is persisted, Jev cheaply rejects ordinary new mail, and only its
# small surviving set reaches Haiku. Three-hourly keeps the Inbox current
# without paying fifteen times a day. Alex can still ask for an extra scan in
# Telegram -- "check my email", "catch me up".
#
# Why it was switched off rather than merely slowed down: the value of a scan
# is not evenly spread across the day, and the cost is. Hourly polling paid
# the same price at 2pm on a quiet Tuesday as it did the morning a bill
# actually arrived, and the difference only showed up on the invoice.
# When a scan is requested, it records every reviewed Message-ID and Jev
# cheaply gates genuinely new mail before the Haiku extraction call.
#
# A scan writes rows in `suggestions`, which are inert until accepted by hand.
# Overlapping windows are free: scan() drops anything whose
# Message-ID it has already reviewed and returns before the model call when
# nothing is left, so asking for 7 days after a quiet week costs the same as
# asking for 2.
#
case "$HOUR" in 08|11|14|17|20) $PY email_scan.py --days 2 ;; esac

# Travel tab: once a day at 5pm, read the day's booking emails (flights,
# hotels, rentals) into trips, and message Telegram with what was added or
# changed and any trip in the next week still missing a flight or a bed.
# Once a day because Alex asked for an evening sweep, and because each
# booking email is a model call (travel.py explains the filter in front of it).
# --days 2 overlaps yesterday's window for free: read emails are remembered.
case "$HOUR" in 17) $PY cos.py travel-scan --days 2 --notify ;; esac

# Social tab: the shared calendar every waking hour (no model call unless an
# entry is new or renamed, and then one call for the lot), and at 5pm also the
# day's reservation and ticket emails, with a Telegram line only for what email
# added or changed. social.py explains both halves.
case "$HOUR" in
    17) $PY cos.py social-scan --days 2 --notify ;;
    *)  $PY cos.py social-scan --no-email >/dev/null ;;
esac

# No `set -e` in this script, deliberately: if a step fails (IMAP hiccup,
# expired app password) the briefs and nudges below must still run.

# Credentials from 1Password, hourly.
#
# He adds a login in the app on his phone and expects the agent to be able to
# use it; making that wait for him to remember a /sync command is the same
# mistake as making the agent remember to read its own playbooks. Cheap when
# nothing changed -- it re-pushes the same handful of items -- and skipped
# entirely when no service-account token is configured, so this stays silent
# rather than logging a failure every hour on a box that never had one.
if grep -q "^OP_SERVICE_ACCOUNT_TOKEN=." .env 2>/dev/null; then
    $PY -m agent.onepassword sync
fi

case "$HOUR" in
    07)             $PY nudge.py brief     ;;  # today's agenda
    12|16)          $PY nudge.py sweep     ;;  # escalate what's rotting
    19)             $PY nudge.py evening   ;;  # last call for today
    08|09|10|11|13|14|15|17|18|20)
                    $PY nudge.py reminders ;;  # calendar refresh + imminent events
esac
