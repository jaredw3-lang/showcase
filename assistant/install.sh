#!/bin/zsh
# Installs (or reinstalls) the bot's launchd services from launchd/.
# Restarting com.assistant.telegram wipes the bot's current conversation.
set -e
REPO=${0:A:h}
chmod +x $REPO/bin/*
for plist in $REPO/launchd/*.plist; do
  label=${plist:t:r}
  dest=~/Library/LaunchAgents/${plist:t}
  log=$(/usr/libexec/PlistBuddy -c 'Print :StandardOutPath' $plist)
  mkdir -p ${log:h}
  launchctl bootout gui/$UID/$label 2>/dev/null || true
  [[ $label == com.assistant.telegram ]] && tmux kill-session -t claude-tg 2>/dev/null || true
  sed "s#/Users/YOU#$HOME#g" $plist > $dest      # the plists say /Users/YOU
  launchctl bootstrap gui/$UID $dest
  echo "loaded $label"
done
