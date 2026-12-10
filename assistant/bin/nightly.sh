#!/bin/zsh
# Nightly (launchd com.assistant.nightly): has Claude file the day's journal
# into the right notes in ~/ai-memory, then commits the result to git so every
# change can be undone.
REPO=${0:A:h:h}
MEM="${AI_MEMORY:-$HOME/ai-memory}"
cd "$MEM" || exit 1
echo "== $(date '+%F %T') nightly filing"
git add -A && git commit -qm "Before nightly filing $(date +%F)" || true
claude -p "$(cat $REPO/nightly-prompt.md)" --model sonnet \
  --allowedTools "Read,Edit,Write,Glob,Grep,Bash(ls:*),Bash(tail:*)"
git add -A && git commit -qm "Nightly filing $(date +%F)" || echo "nothing changed"
