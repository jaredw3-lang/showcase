#!/usr/bin/env bash
# One-time setup on the server, from the checkout (e.g. /srv/showcase):
#   deploy/install.sh
# Needs python3 (3.11+), node + pm2. Safe to run again after a git pull.
set -euo pipefail
root="$(cd "$(dirname "$0")/.." && pwd)"
cd "$root"
[ -d .venv ] || python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt
pm2 startOrReload deploy/ecosystem.config.cjs
pm2 save
echo "Demos running on 127.0.0.1:6101-6104. Point Caddy or nginx at them (see deploy/)."
