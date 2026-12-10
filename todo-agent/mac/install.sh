#!/bin/sh
# Install (or reinstall) the daily 5pm run. Safe to run again after a change.
set -e
cd "$(dirname "$0")"
mkdir -p "$HOME/Library/Logs/todo-agent"
dest="$HOME/Library/LaunchAgents/com.todoagent.run.plist"
launchctl bootout "gui/$(id -u)" "$dest" 2>/dev/null || true
cp com.todoagent.run.plist "$dest"
launchctl bootstrap "gui/$(id -u)" "$dest"
echo "Installed: runs daily at 5pm; log in ~/Library/Logs/todo-agent/run.log"
