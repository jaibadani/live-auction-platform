#!/usr/bin/env bash
# Bid against a computer rival in the terminal. Start the platform first: scripts/start.sh
#   scripts/demo.sh           bid yourself
#   scripts/demo.sh --auto    watch a whole sale without typing
set -euo pipefail
cd "$(dirname "$0")/.."
terminal=(); [ -t 0 ] || terminal=(-T)
exec docker compose -f docker-compose.yml -f docker-compose.app.yml \
  exec ${terminal[@]+"${terminal[@]}"} api python -m app.demo "$@"
