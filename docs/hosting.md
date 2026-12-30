# Hosting a small public demo

The full platform needs Kafka, OpenSearch and seven services. That is too much for a small or free
host, so one process can do all the work with only Postgres and Redis beside it. It took 121 MB of
memory with two people playing.

| Setting | Value | What it does |
| --- | --- | --- |
| `MODULES` | `["auctions","bidding","escrow","live","notifications","demo"]` | Serves the page and the guest accounts, and leaves out sign-up, login, admin and search |
| `LOCAL_WORKERS` | `true` | Opens and closes auctions, sends alerts and moves the money inside the API process |
| `CLIENT_IP_HEADER` | `X-Real-IP` on Railway | The address used for limits. Only name a header that the host always overwrites |
| `JWT_SECRET` | 32 or more random characters | Signs the guest tokens |
| `DATABASE_URL`, `REDIS_URL` | | Start the first with `postgresql+psycopg://` |

Build it with `docker/api.Dockerfile`, and run `alembic upgrade head` before each new version. The
process listens on port 8000.

## What is the same, and what is not

- Bids, proxy maximums, late-bid extensions, live updates, the outbox and the escrow saga are the
  same code as in the full platform.
- Events go from the outbox straight to their handlers, in order and at least once. There is no
  dead-letter topic: an event that fails five times is logged and skipped.
- The workers rest three minutes after the last request, so that the host can put the process to
  sleep. An auction that ends meanwhile is closed when somebody comes back.

## Safety

Anybody with the link can play. A guest can bid and confirm a delivery, and nothing else. There is
no admin and no password to guess. New games are limited to 8 at once and then one every 10 seconds
for each address, and to 50 running auctions in all.
