# The always-on Mac

Everything in this showcase assumes one thing: **a computer at home that never sleeps and
runs Claude Code.** A Mac mini is ideal (quiet, cheap to run), but any Mac or Linux box
works. That computer is at the same time:

- **where the assistant lives.** The Telegram bot is a Claude Code session in tmux on it.
- **where you code from anywhere.** Claude Code's Remote Control keeps sessions on it that
  you open and steer from the Claude app on your phone. Chief of Staff's **Work on this**
  button starts a new one for a project, in that project's folder, named after it. The
  to-do agent starts one per to-do it's attempting. You check in from the phone, answer a
  question, and the work keeps going while you're away.
- **where your apps run.** Each app is a small web server on the Mac, reachable only from
  your own devices through Tailscale. No cloud hosting, no public login pages, and your
  data never leaves the house.
- **where scheduled work runs.** launchd jobs: reminders every minute, the email scan,
  backups, the nightly notes filing, the weekly review, the bot jobs you approved.
- **the deploy target.** Merge a pull request on GitHub; within five minutes the Mac pulls
  it and restarts the app. So "build me X" from your phone ends with X running.

## Set up the computer

1. **Never sleep, and come back on its own.** System Settings: Energy → prevent sleep,
   start up automatically after a power failure; Users → automatic login. (FileVault blocks
   an unattended restart, so the tradeoff is yours: with it on, someone has to type the
   password after a power cut.)
2. **Tools:** Homebrew, then `brew install tmux node python git gh`, and Claude Code.
   Give tmux Full Disk Access (System Settings → Privacy & Security) so sessions don't stall
   on file-access dialogs nobody is there to click, and `brew pin tmux` so an upgrade
   doesn't silently drop that permission.
3. **Tailscale** on the Mac and your phone. Each app binds to `127.0.0.1` and is published
   to your devices only with `tailscale serve --bg --https=8443 http://127.0.0.1:5011` (one
   port per app). Nothing is open to the internet.
4. **Remote Control:** a launchd job running `claude remote-control --name home-mac` in
   `~/code` (template: `mac/com.claude.remote-control.plist`), so a session is always
   reachable from the Claude app.
5. **Each app as a service** (template: `mac/com.example.web.plist`): launchd keeps the web
   server running and restarts it if it crashes. Logs go to `~/Library/Logs/<app>/`.
6. **Deploy on merge** (template: `mac/deploy.sh` + `mac/com.example.deploy.plist`): every five
   minutes, if `origin/main` moved, fast-forward and restart the app. It only touches a clean
   `main` checkout, so a session working on a branch in the same folder is never clobbered.
   `.env` and `data/` are untracked, so a pull never touches your data.
7. **Backups:** Time Machine to a USB drive, plus each app's own nightly copy of its database.
8. **Secrets:** a 1Password vault just for the assistant, read with a service-account token,
   so no password is ever typed into a chat or stored in a repo.

## How you work with it

- **From the phone, quick things:** text the bot. "Add milk", "what's on Saturday", "find
  me a rain jacket", "book the 7:30".
- **From the phone, building things:** add an idea in Chief of Staff, tap **Work on this**,
  and follow the session in the Claude app. It works on a branch, opens a pull request, and
  merges it when you agree; the Mac deploys it.
- **At a desk:** SSH (or a terminal app on the phone, over Tailscale) and `tmux attach` to
  any session.
- **Agents follow the same rules everywhere** because they all load the same
  `~/ai-memory/AGENTS.md` (Claude Code's `~/.claude/CLAUDE.md` is a symlink to it).
