#!/usr/bin/env bash
# EXPLAIN ANALYZE for the two paginated queries, against the auction_bench database.
set -euo pipefail
psql "${BENCH_PSQL_URL:-postgresql://auction:auction@localhost:5432/auction_bench}" -X -q <<'SQL'
\pset tuples_only on
\pset format unaligned
SET jit = off;
\echo '-- listing: one category, page after a cursor'
SELECT now() + interval '10 days' AS after \gset
EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM auctions
WHERE category = 'category-7' AND (end_time, id) > (:'after', 0)
ORDER BY end_time, id LIMIT 20;
\echo
\echo '-- history: the auction with 200,000 bids, page after a cursor'
SELECT now() - interval '8 hours' AS before \gset
EXPLAIN (ANALYZE, BUFFERS)
SELECT * FROM bids
WHERE auction_id = 1 AND (created_at, id) < (:'before', 9000000)
ORDER BY created_at DESC, id DESC LIMIT 20;
SQL
