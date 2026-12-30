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
| 6 | Operate | done |

## How fast it is

Normal traffic for three minutes: 20 auctions at once, 2,000 live watchers, 81 bids and 50 page
views each second. The whole platform, its databases, the monitoring and the load generator shared
one machine with 4 CPU cores.

| | Median | 95% within | 99% within | Goal |
| --- | --- | --- | --- | --- |
| Answer to a bid | 16 ms | 62 ms | 119 ms | 99% within 200 ms |
| Bid seen by the watchers | 6 ms | 68 ms | 88 ms | 99% within 1 s |
| Page view | 7 ms | 27 ms | 79 ms | none set |

- 13,318 bids were answered and none failed. Of these, 6,588 were accepted, and the database holds
  exactly 6,588. The others were too low, because somebody else was faster.
- 619,301 live updates were sent. No watcher lost the connection, and all 2,000 saw the end.
- All 20 winners had their money held afterwards.

In a flood of up to 1,500 bids each second on a single auction, the same machine answers "try
again" (503) to what it can't take, and keeps its 5,000 watchers. See [docs/scale.md](docs/scale.md).

Repeat it: the command is at the top of [load/final.sh](load/final.sh), the raw numbers are in
[load/results/final.json](load/results/final.json), and the goals are in
[docs/slo.md](docs/slo.md).

## Run it in containers

You need only Docker. The first start takes several minutes, because it downloads the databases
and builds the services:

```bash
scripts/start.sh          # all services, the databases and the monitoring
scripts/demo.sh           # bid against a computer rival in the terminal
scripts/start.sh stop     # stop, and keep the data; "delete" removes the data too
```

| What | Where |
| --- | --- |
| API and its description | http://localhost:8000/docs |
| Live updates | ws://localhost:8001 |
| Grafana dashboard | http://localhost:3000 |
| Prometheus and alerts | http://localhost:9090 |
| Traces, one for each bid | http://localhost:16686 |

## Host a small version

One process, Postgres and Redis are enough for a public demo with play money: visitors get a guest
account and bid against a robot or each other in the browser. Kafka and OpenSearch are left out.
See [docs/hosting.md](docs/hosting.md).

## Run it for development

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

The chaos test kills the process that handles the bids, again and again, while people bid. Then it
checks that every accepted bid was saved exactly once. The platform must run in containers:

```bash
python -m chaos.kill_sequencer
```

The tests use their own Postgres database (`auction_test`) and Redis database (15). Set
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
  web/       the page of the public demo
  gateway.py the one entry point in front of the modules
chaos/       kills the bid sequencer during live auctions
docker/      one Dockerfile for each service
k8s/         Kubernetes manifests, scaling by Kafka lag
load/        load tests and benchmarks, with their results
observability/  Prometheus, alerts and the Grafana dashboard
terraform/   the cloud infrastructure on AWS
tests/
```

## Read more

| Topic | Where |
| --- | --- |
| Parallel bids, and three ways to handle them | [docs/concurrency.md](docs/concurrency.md) |
| Events, modules and the escrow saga | [docs/decoupling.md](docs/decoupling.md) |
| Live updates, overload, the replica and search | [docs/scale.md](docs/scale.md) |
| Measurements of queries and the cache | [docs/perf.md](docs/perf.md) |
| Service-level goals and alerts | [docs/slo.md](docs/slo.md) |
| What to do when something breaks | [docs/runbook.md](docs/runbook.md) |
| A small public demo | [docs/hosting.md](docs/hosting.md) |
| Kubernetes | [k8s/README.md](k8s/README.md) |
| Terraform | [terraform/README.md](terraform/README.md) |
| Problems found while building | [FAILURE_LOG.md](FAILURE_LOG.md) |
