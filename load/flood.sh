#!/usr/bin/env bash
# Run a load test with k6 against a small cluster on this machine:
#   one API process for bids, two processes for watchers, and the scheduler.
# Needs `docker compose up -d --wait` and a file limit above the number of watchers.
#   MINUTES=5 WATCHERS=5000 PEAK=200 SPIKE=1500 load/flood.sh flood
set -euo pipefail
cd "$(dirname "$0")/.."
target=load/results/${1:-flood}.json
minutes=${MINUTES:-5}
database=postgresql+psycopg://auction:auction@localhost:5432
export DATABASE_URL=$database/auction_load REDIS_URL=redis://localhost:6379/9
export KAFKA_PREFIX=load- JWT_SECRET=${JWT_SECRET:-$(openssl rand -hex 32)}
# Every bid comes from one address here, so the limit per address is out of the way. The limit
# per user stays as it is.
export BID_IP_BURST=1000000 BID_IP_PER_SECOND=1000000 LIVE_MAX_WATCHERS=10000
ulimit -n 65536 2>/dev/null || true

docker compose exec -T postgres psql -qU auction -c "CREATE DATABASE auction_load" 2>/dev/null || true
alembic upgrade head 2>/dev/null
work=$(mktemp -d)
pids=()
stop() { kill "${pids[@]}" 2>/dev/null || true; wait 2>/dev/null || true; rm -rf "$work"; }
trap stop EXIT

serve() { # port modules
  MODULES=$2 uvicorn app.main:app --port "$1" --log-level warning --no-access-log \
    --ws-per-message-deflate false --timeout-keep-alive 75 & pids+=($!)
}
serve 8201 '["bidding","auctions"]'
serve 8202 '["live"]'
serve 8203 '["live"]'
python -m app.workers.scheduler >/dev/null 2>&1 & pids+=($!)
for port in 8201 8202 8203; do
  curl -fs --retry 50 --retry-delay 1 --retry-connrefused "http://localhost:$port/healthz" >/dev/null
done

python -m load.flood_data prepare "$minutes" 500 > "$work/data.json"
auction=$(python -c "import json,sys; print(json.load(open(sys.argv[1]))['auction'])" "$work/data.json")
status=0
docker run --rm --network host -u "$(id -u)" \
  -v "$PWD/load:/load:ro" -v "$work:/data" \
  -e API=http://localhost:8201 -e LIVE=ws://localhost:8202,ws://localhost:8203 \
  -e MINUTES="$minutes" -e WATCHERS -e PEAK -e SPIKE -e K6_LOG_OUTPUT=file=/data/k6.log \
  grafana/k6:latest run --quiet /load/flood.js || status=$?
python -m load.flood_data check "$auction" > "$work/check.json"
python - "$work" "$target" <<'P'
import json, sys
work, target = sys.argv[1:]
result = json.load(open(f"{work}/summary.json"))
result["database"] = json.load(open(f"{work}/check.json"))
json.dump(result, open(target, "w"), indent=2)
P
cat "$target"
cut -d" " -f3- "$work/k6.log" | sort | uniq -c | sort -rn | head -5
exit $status
