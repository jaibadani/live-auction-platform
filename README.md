# Live Auction Platform

A live auction backend built in six tiers. Each tier adds one kind of engineering
problem on top of a working system: modelling, performance, concurrency,
decoupling, scale, and operations.

## Tier status

| Tier | Focus | Status |
| --- | --- | --- |
| 1 | Model and logic | done |
| 2 | Single-service performance | done |
| 3 | Concurrency and consistency | done |
| 4 | Decoupling | done |
| 5 | Scale | done |
| 6 | Operate | not started |

## Run it

You need Python 3.12 and Docker.

```bash
docker compose up -d --wait     # Postgres and a replica, Redis, Kafka, OpenSearch
python3.12 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env            # then set JWT_SECRET: openssl rand -hex 32
alembic upgrade head
echo 'a-long-password' | python -m app.cli create-admin admin@example.com
uvicorn app.main:app --reload   # API docs at http://localhost:8000/docs
```

The background work runs in five more processes, each in its own terminal:

```bash
python -m app.workers.relay       # events from the database to Kafka
python -m app.workers.notifier    # outbid alerts
python -m app.workers.escrow      # hold, release and refund money
python -m app.workers.scheduler   # open and close auctions on time
python -m app.workers.indexer     # keep the search index up to date
```

With `INGEST_MODE=kafka`, bids go through Kafka and `python -m app.workers.sequencer` handles them.
Behind a load balancer, start the API with `--timeout-keep-alive 75`, or longer than the balancer
keeps idle connections. Otherwise a few requests are lost ([why](FAILURE_LOG.md)).

## Test it

```bash
pytest tests/unit -q   # pure rules, no services needed
pytest tests/api tests/integration -q   # needs docker compose up
```

The concurrency tests fire 1,000 bids at one auction with each strategy. Run them several times,
because a race may not show up every time:

```bash
pytest tests/concurrency -q --count=5
```

The event and money tests kill workers and lose answers on purpose:

```bash
pytest tests/outbox tests/notify tests/saga -q
```

The scale tests cover live updates, the read replica, search and overload:

```bash
pytest tests/scale -q
```

The load test puts 5,000 watchers on one auction and floods it with bids for its last five minutes:

```bash
MINUTES=5 WATCHERS=5000 PEAK=60 SPIKE=1500 load/flood.sh flood
```

These tests use their own Postgres database (`auction_test`) and Redis database (15). Set
`TEST_DATABASE_URL` or `TEST_REDIS_URL` to use other servers.

## Rules worth knowing

- Money is an integer number of minor units (paise or cents). There are no floats.
- The first bid may equal the starting price. Every later bid by hand must add at least the
  minimum increment.
- A proxy maximum is private. The system bids only as high as it must. When two maximums are
  equal, the one set first wins.
- Send an `Idempotency-Key` header with a bid to make retries safe. The same key returns the
  same reply, including a refusal, and never places a second bid.
- Lists return `next_cursor`. Pass it back as `cursor` to get the next page.
- Bidding is limited per user and per IP address. Over the limit, the reply is 429 with
  `Retry-After`. If Redis is down, the limit is off and bidding goes on.
- A bid in the last 30 seconds extends the auction by 30 seconds, by at most 10 minutes in all.
- When an auction closes, the winner's money is held. The seller gets it when the buyer confirms
  the delivery, or 14 days after shipping. The buyer gets it back after a dispute, or if the
  seller does not ship within 7 days.
- `GET /auctions/{id}/live` is a WebSocket with the current state after every change.
- When a process has too many bids to handle, the reply is 503 with `Retry-After`, at once.
- Sellers cannot bid on their own auctions. Only an admin can cancel an auction with bids.

## Layout

```
app/
  api/       HTTP routes and request/response schemas
  domain/    pure rules: no I/O, no framework imports
  services/  use cases: load, apply domain rules, save
  infra/     database, Redis, Kafka, settings, security
  workers/   background processes
  gateway.py the one entry point in front of the modules
load/        load tests and benchmarks, with their results
tests/
```

How parallel bids are handled, with a benchmark of the three strategies, is in
[docs/concurrency.md](docs/concurrency.md). Events, modules and the escrow saga are in
[docs/decoupling.md](docs/decoupling.md). Live updates, overload, the replica and search are in
[docs/scale.md](docs/scale.md). Measurements are in [docs/perf.md](docs/perf.md). Problems found while building are recorded in [FAILURE_LOG.md](FAILURE_LOG.md).
