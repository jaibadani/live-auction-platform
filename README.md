# Live Auction Platform

A live auction backend built in six tiers. Each tier adds one kind of engineering
problem on top of a working system: modelling, performance, concurrency,
decoupling, scale, and operations.

## Tier status

| Tier | Focus | Status |
| --- | --- | --- |
| 1 | Model and logic | done |
| 2 | Single-service performance | not started |
| 3 | Concurrency and consistency | not started |
| 4 | Decoupling | not started |
| 5 | Scale | not started |
| 6 | Operate | not started |

## Run it

You need Python 3.12 and a Postgres server.

```bash
python3.12 -m venv .venv && . .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env            # then set JWT_SECRET: openssl rand -hex 32
alembic upgrade head
echo 'a-long-password' | python -m app.cli create-admin admin@example.com
uvicorn app.main:app --reload   # API docs at http://localhost:8000/docs
```

## Test it

```bash
pytest tests/unit -q   # pure rules, no services needed
pytest tests/api -q    # needs Postgres; uses a separate database, auction_test
```

Set `TEST_DATABASE_URL` if Postgres is not at `auction:auction@localhost:5432`.

## Rules worth knowing

- Money is an integer number of minor units (paise or cents). There are no floats.
- The first bid may equal the starting price. Every later bid by hand must add at least the
  minimum increment.
- A proxy maximum is private. The system bids only as high as it must. When two maximums are
  equal, the one set first wins.
- Sellers cannot bid on their own auctions. Only an admin can cancel an auction with bids.

## Layout

```
app/
  api/       HTTP routes and request/response schemas
  domain/    pure rules: no I/O, no framework imports
  services/  use cases: load, apply domain rules, save
  infra/     database, settings, security
tests/
```

Problems found while building are recorded in [FAILURE_LOG.md](FAILURE_LOG.md).
