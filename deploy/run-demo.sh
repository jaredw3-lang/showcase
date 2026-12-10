#!/usr/bin/env bash
# Start one demo app: rebuild its made-up data, then serve it with waitress.
#   deploy/run-demo.sh <app> <port>
# pm2 runs this (ecosystem.config.cjs), so every restart is also a data reset.
set -euo pipefail
app="$1"; port="$2"
root="$(cd "$(dirname "$0")/.." && pwd)"
dir="$root/apps/$app"
data="$root/.demo-data/$app"
py="$root/.venv/bin/python"
mkdir -p "$data"

export DEMO_MODE=1 HOST=127.0.0.1 PORT="$port"
export DEMO_HOME_URL="${DEMO_HOME_URL:-}" DEMO_SETUP_URL="${DEMO_SETUP_URL:-}"
unset ANTHROPIC_API_KEY RECIPE_PASSWORD WORKOUTS_PASSWORD BUDGET_PASSWORD
export SECRET_KEY="$(head -c 32 /dev/urandom | od -An -tx1 | tr -d ' \n')"
case "$app" in
  recipe-book) export RECIPE_DATA="$data" APP_NAME="Recipe Book" ;;
  workouts)    export WORKOUTS_DB="$data/workouts.db" ;;
  budget)      export BUDGET_DB="$data/budget.db" ;;
  shop)        export SHOP_DATA="$data" SHOP_BOT_SCRIPT=/bin/false ;;
  chief-of-staff)
               export LIFE_DB="$data/life.db" TRAVEL_NOTES="$data/travel.md" SOCIAL_NOTES="$data/social.md" \
                      BOT_REMINDERS="$data/reminders.json" BOT_VOICE=/bin/false VOICE_SCRIPT=/bin/false \
                      PARTNER_VOICE_SCRIPT=/bin/false LAUNCH_AGENTS="$data/no-launch-agents"
               unset LIFE_PASSWORD PARTNER_PASSWORD ICLOUD_APP_PASSWORD GMAIL_APP_PASSWORD NTFY_TOPIC ;;
  golf-caddie) export GOLF_DATA="$data/data" GOLF_PROFILE="$data/profile" GOLF_USERS="$data/users.json" \
                      CADDIE_SECRET_KEY="$SECRET_KEY"
               unset CADDIE_PASSWORD ARCCOS_PASSWORD EMAIL_APP_PASSWORD
               serve_dir=src module=server:app ;;
  *) echo "unknown app: $app" >&2; exit 2 ;;
esac

cd "$dir"
"$py" demo_seed.py
cd "$dir/${serve_dir:-.}"
exec "$py" -m waitress --listen="127.0.0.1:$port" --threads=8 "${module:-app:app}"
