#!/usr/bin/env bash
# Hold the whole platform against its goals. It must be running in containers, with the limit
# per address out of the way, because every request here comes from one address:
#   export JWT_SECRET=$(openssl rand -hex 32) BID_IP_BURST=1000000 BID_IP_PER_SECOND=1000000
#   docker compose -f docker-compose.yml -f docker-compose.app.yml up -d --build --wait
#   MINUTES=3 AUCTIONS=20 WATCHERS=2000 BIDS=40 READS=50 load/final.sh
set -euo pipefail
cd "$(dirname "$0")/.."
: "${JWT_SECRET:?use the same JWT_SECRET as the platform}"
target=load/results/${1:-final}.json
minutes=${MINUTES:-3}
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

python -m load.flood_data prepare "$minutes" 500 "${AUCTIONS:-20}" > "$work/data.json"
status=0
docker run --rm --network host -u "$(id -u)" \
  -v "$PWD/load:/load:ro" -v "$work:/data" \
  -e API="${API:-http://localhost:8000}" -e LIVE="${LIVE:-ws://localhost:8001}" \
  -e MINUTES="$minutes" -e WATCHERS -e BIDS -e READS -e K6_LOG_OUTPUT=file=/data/k6.log \
  grafana/k6:latest run --quiet /load/final.js || status=$?
# shellcheck disable=SC2046  # one argument for each auction
python -m load.flood_data check-sales \
  $(python -c "import json,sys; print(*json.load(open(sys.argv[1]))['auctions'])" "$work/data.json") \
  > "$work/check.json"
python - "$work" "$target" <<'P'
import json, sys
work, target = sys.argv[1:]
result = json.load(open(f"{work}/summary.json"))
result["database"] = json.load(open(f"{work}/check.json"))
json.dump(result, open(target, "w"), indent=2)
P
cat "$target"
[ ! -s "$work/k6.log" ] || cut -d" " -f3- "$work/k6.log" | sort | uniq -c | sort -rn | head -5
exit $status
