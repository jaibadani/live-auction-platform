#!/usr/bin/env bash
# Build and start the whole platform in Docker. The first time takes several minutes.
#   scripts/start.sh          start
#   scripts/start.sh stop     stop, and keep the data
#   scripts/start.sh delete   stop, and delete the data of this platform
set -euo pipefail
cd "$(dirname "$0")/.."
docker info > /dev/null 2>&1 || { echo "Docker is not running. Start Docker Desktop first."; exit 1; }

# One secret for good, so that logins survive a restart.
touch .env
if ! grep -q '^JWT_SECRET=.' .env; then
  secret=$(openssl rand -hex 32)
  { grep -v '^JWT_SECRET=' .env || true; echo "JWT_SECRET=$secret"; } > .env.new
  mv .env.new .env
fi

platform() { docker compose -f docker-compose.yml -f docker-compose.app.yml "$@"; }
case "${1:-start}" in
  stop) platform stop ;;
  delete) platform down --volumes ;;
  start)
    platform up -d --build --wait
    cat <<'TEXT'

The platform is running.
  Try an auction   scripts/demo.sh
  API              http://localhost:8000/docs
  Dashboard        http://localhost:3000
  Traces           http://localhost:16686
  Stop             scripts/start.sh stop
TEXT
    ;;
  *) echo "Use start, stop or delete."; exit 2 ;;
esac
