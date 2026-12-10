#!/bin/zsh
# Deploy on merge. Every 5 minutes (launchd com.example.deploy): if origin/main has
# moved, fast-forward to it and restart the web app. It only ever fast-forwards a
# clean main: if a session is working in this checkout (another branch, uncommitted
# edits), it skips and says so rather than clobbering the work. .env and data/ are
# untracked, so a pull never touches them.
#   Copy into an app as mac/deploy.sh and change LABEL.
LABEL=com.example.web
cd ${0:A:h}/..
git fetch -q origin main || exit 0
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] && exit 0
if [ "$(git branch --show-current)" != main ] || [ -n "$(git status --porcelain --untracked-files=no)" ]; then
  echo "$(date '+%F %T') skipped: checkout is busy ($(git branch --show-current))"; exit 0
fi
git merge -q --ff-only origin/main || { echo "$(date '+%F %T') main has diverged from origin; not deploying"; exit 0; }
.venv/bin/pip install -q -r requirements.txt
launchctl kickstart -k gui/$UID/$LABEL
echo "$(date '+%F %T') deployed $(git log --oneline -1)"
