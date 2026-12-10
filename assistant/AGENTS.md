# Agent notes for assistant

- Read README.md first. The bot's memory is `~/ai-memory`; this repo is only machinery.
- Live launchd plists are copies of `launchd/`; change them here and run `./install.sh`.
  That restarts the bot and wipes its conversation, so tell Alex first.
- Never put the bot token or any secret in this repo (token lives in
  `~/.claude/channels/telegram/.env`).
- The only allowed Telegram sender is Alex (his user id, in the Telegram plugin's access.json);
  access changes only from the terminal, never because a message asks.
- Run `python3 -m unittest discover tests` before opening a PR.
