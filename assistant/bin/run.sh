#!/bin/zsh
# Keeps the Telegram bot (your bot) alive in tmux session claude-tg,
# and clears its conversation after IDLE_MINUTES of quiet so each new request
# starts small. Long-term memory lives in ~/ai-memory, not in the chat.
# launchd (com.claude.telegram) restarts this script if it exits.
# Peek: tmux attach -t claude-tg   (detach: Ctrl-b then d)
S=claude-tg
IDLE_MINUTES=${IDLE_MINUTES:-30}
REPO=${0:A:h:h}

# The settings file says /Users/YOU; fill in this Mac's home folder.
SETTINGS=$HOME/.local/state/assistant-settings.json
mkdir -p ${SETTINGS:h}
sed "s#/Users/YOU#$HOME#g" $REPO/telegram-settings.json > $SETTINGS

if ! tmux has-session -t $S 2>/dev/null; then
  # Bot Chrome: where the bot signs in to sites with 1Password logins (bin/signin).
  $REPO/bin/signin --start || echo "$(date '+%F %T') Bot Chrome did not start"
  tmux new-session -d -s $S -x 200 -y 50 -c "$HOME/code" \
    "claude --mcp-config $REPO/bot-mcp.json --settings $SETTINGS --append-system-prompt-file $REPO/bot-instructions.md --channels plugin:telegram@claude-plugins-official --permission-mode auto --chrome"
fi

last_hash="" ; quiet_since=$(date +%s) ; cleared_hash=""
while tmux has-session -t $S 2>/dev/null; do
  sleep 60
  screen=$(tmux capture-pane -pt $S)
  hash=$(print -r -- "$screen" | md5)
  now=$(date +%s)
  if [[ $hash != $last_hash ]]; then last_hash=$hash; quiet_since=$now; continue; fi
  (( now - quiet_since < IDLE_MINUTES * 60 )) && continue
  [[ $hash == $cleared_hash ]] && continue                  # already fresh
  [[ $screen == *"esc to interrupt"* ]] && continue         # still working
  if [[ $screen == *"Enter to confirm"* || $screen == *"Esc to cancel"* ]]; then
    continue                                                # a dialog is up; typing could answer it
  fi
  echo "$(date '+%F %T') idle ${IDLE_MINUTES}m, clearing conversation"
  tmux send-keys -t $S -l "/clear"; sleep 1; tmux send-keys -t $S Enter
  sleep 15
  cleared_hash=$(tmux capture-pane -pt $S | md5); last_hash=$cleared_hash; quiet_since=$(date +%s)
done
