# Performance notes

Measured on a 4-CPU, 15 GB Linux container with Postgres 16 running in Docker on the same
machine. The database `auction_bench` holds 200,000 auctions in 50 categories and 1,000,000
bids, 200,000 of them on one auction. Every page was already in memory. The numbers compare
one design with another on this machine. They do not predict production.

Reproduce with:

```bash
docker compose up -d --wait
python -m load.bench_db        # drops and rebuilds auction_bench
load/explain.sh
python -m load.bench_cache
```

## Indexes

| Query (page of 20, after a cursor) | Before | After | Buffers before | Buffers after |
| --- | --- | --- | --- | --- |
| Auctions in one category by end time | 11.43 ms | 0.14 ms | 3,047 | 23 |
| Bid history of the busiest auction | 19.12 ms | 0.04 ms | 2,063 | 4 |

- `auctions (category, end_time, id)` and `bids (auction_id, created_at, id)` are the indexes
  from the spec with `id` added at the end. Two rows can share a time. Without `id`, their order is
  undefined and a page boundary between them could repeat or skip a row.
- `auctions (end_time, id)` serves the listing without a category filter.
- The single-column index on `bids (auction_id)` was dropped. The new index starts with the
  same column, and every extra index makes each bid slower to insert.

### Listing query

Before:

```
Limit  (cost=6132.89..6135.19 rows=20 width=88) (actual time=9.187..11.332 rows=20 loops=1)
  Buffers: shared hit=3047
  ->  Gather Merge  (cost=6132.89..6318.96 rows=1618 width=88) (actual time=9.185..11.328 rows=20 loops=1)
        Workers Planned: 1
        Workers Launched: 1
        Buffers: shared hit=3047
        ->  Sort  (cost=5132.88..5136.92 rows=1618 width=88) (actual time=7.360..7.362 rows=17 loops=2)
              Sort Key: end_time, id
              Sort Method: top-N heapsort  Memory: 29kB
              Buffers: shared hit=3047
              Worker 0:  Sort Method: top-N heapsort  Memory: 29kB
              ->  Parallel Seq Scan on auctions  (cost=0.00..5089.82 rows=1618 width=88) (actual time=0.017..7.201 rows=1332 loops=2)
                    Filter: (((category)::text = 'category-7'::text) AND (ROW(end_time, id) > ROW('2027-01-09 08:34:56.247828+00'::timestamp with time zone, 0)))
                    Rows Removed by Filter: 98668
                    Buffers: shared hit=3031
Planning:
  Buffers: shared hit=126
Planning Time: 0.454 ms
Execution Time: 11.433 ms
```

After:

```
Limit  (cost=0.42..56.41 rows=20 width=88) (actual time=0.028..0.092 rows=20 loops=1)
  Buffers: shared hit=23
  ->  Index Scan using ix_auctions_category_end_time on auctions  (cost=0.42..7673.22 rows=2741 width=88) (actual time=0.027..0.089 rows=20 loops=1)
        Index Cond: (((category)::text = 'category-7'::text) AND (ROW(end_time, id) > ROW('2027-01-09 08:34:58.186162+00'::timestamp with time zone, 0)))
        Buffers: shared hit=23
Planning:
  Buffers: shared hit=177
Planning Time: 0.776 ms
Execution Time: 0.138 ms
```

### Bid history query

Before:

```
Limit  (cost=16967.49..16969.82 rows=20 width=41) (actual time=16.274..19.079 rows=20 loops=1)
  Buffers: shared hit=2063
  ->  Gather Merge  (cost=16967.49..35527.65 rows=159076 width=41) (actual time=16.273..19.076 rows=20 loops=1)
        Workers Planned: 2
        Workers Launched: 2
        Buffers: shared hit=2063
        ->  Sort  (cost=15967.47..16166.31 rows=79538 width=41) (actual time=13.909..13.910 rows=14 loops=3)
              Sort Key: created_at DESC, id DESC
              Sort Method: top-N heapsort  Memory: 27kB
              Buffers: shared hit=2063
              Worker 0:  Sort Method: top-N heapsort  Memory: 27kB
              Worker 1:  Sort Method: top-N heapsort  Memory: 27kB
              ->  Parallel Bitmap Heap Scan on bids  (cost=3029.65..13850.99 rows=79538 width=41) (actual time=1.080..8.747 rows=48120 loops=3)
                    Recheck Cond: (auction_id = 1)
                    Filter: (ROW(created_at, id) < ROW('2026-12-30 00:34:56.2625+00'::timestamp with time zone, 9000000))
                    Rows Removed by Filter: 18548
                    Heap Blocks: exact=737
                    Buffers: shared hit=2033
                    ->  Bitmap Index Scan on ix_bids_auction_id  (cost=0.00..2981.92 rows=202333 width=0) (actual time=2.988..2.988 rows=200004 loops=1)
                          Index Cond: (auction_id = 1)
                          Buffers: shared hit=159
Planning:
  Buffers: shared hit=55
Planning Time: 0.227 ms
Execution Time: 19.124 ms
```

After:

```
Limit  (cost=0.42..4.93 rows=20 width=41) (actual time=0.022..0.025 rows=20 loops=1)
  Buffers: shared hit=4
  ->  Index Scan Backward using ix_bids_auction_id_created_at on bids  (cost=0.42..42488.61 rows=188751 width=41) (actual time=0.021..0.023 rows=20 loops=1)
        Index Cond: ((auction_id = 1) AND (ROW(created_at, id) < ROW('2026-12-30 00:34:58.190976+00'::timestamp with time zone, 9000000)))
        Buffers: shared hit=4
Planning:
  Buffers: shared hit=62
Planning Time: 0.313 ms
Execution Time: 0.040 ms
```

## Item page cache

`GET /items/{id}`, one API process, 3,000 requests per row, after a warm-up. The client runs on
the same machine and shares its CPUs. Item popularity is strongly skewed, so 98% of the
requests with the cache on were hits.

| Cache | Clients | p50 ms | p95 ms | p99 ms | Requests/s |
| --- | --- | --- | --- | --- | --- |
| off | 1 | 2.77 | 3.74 | 4.51 | 347 |
| on | 1 | 2.01 | 2.71 | 4.86 | 476 |
| off | 8 | 21.94 | 29.74 | 35.48 | 356 |
| on | 8 | 10.61 | 14.89 | 18.15 | 725 |

With 8 clients the cache halves p95 (29.7 ms to 14.9 ms) and doubles throughput. With one client
the gain is small, and p99 did not improve. The query is a primary-key lookup that Postgres
answers in well under a millisecond, so most of the time goes to Python: the ORM, validation
and HTTP. The cache helps mainly because it skips the ORM. It would gain more on a page that
needs several queries.

### Staleness

An update deletes the cached page after it commits, so the next read is fresh. If Redis fails
at that moment, or the process dies between the commit and the delete, readers can see the old
page until the TTL runs out (60 to 66 seconds).
