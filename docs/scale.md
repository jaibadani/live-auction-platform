# Scale

## Who does what

```
 bidders ---> API (bids) ---> lanes, one per auction ---> Postgres ---> replica ---> lists, history
                   \                                       |
                    \-- INGEST_MODE=kafka: topic            | after the commit
                        bid-commands ---> sequencer --------+---> Redis Pub/Sub
                                                                     |
 watchers <--- API (live), any number of processes <-----------------+
```

All API processes run the same code. `MODULES` decides which part of the API a process serves, so
watchers can have processes of their own and cannot slow down the bids.

## Live updates

`GET /auctions/{id}/live` is a WebSocket. It sends the state of the auction at once and after
every change:

```json
{"auction_id":7,"version":42,"status":"live","price":5200,"leader_id":19,"sequence":40,"end_time":"...","sent_at":1767086400.1}
```

- **The whole state, not a difference.** A lost message does no lasting harm, since the next one
  has everything.
- **No queue for each watcher.** A watcher gets the newest version at most every 100 ms
  (`LIVE_MIN_INTERVAL_MS`). In a flood it skips versions instead of falling behind. The complete
  list of bids is at `GET /auctions/{id}/bids`.
  It may even skip `closed` and see `paid`, so any status other than `live` or `extended` means
  that the auction is over.
- **Subscribe first, then read the database.** The other order could miss a change between the
  two. An older `version` than the one already shown is ignored.
- **Redis Pub/Sub may lose messages**, for example while a connection is down. Every 10 seconds
  each process compares its auctions with the database.

## Bids on different auctions do not wait for each other

Before this tier, every waiting bid on a busy auction held a thread and a database connection.
Enough of them, and bids on all other auctions had to wait too. Now each auction has a lane. A
lane runs one bid at a time (eight with the Lua strategy, where only the commits take time) and
uses one connection. Workers take turns between lanes.

With `INGEST_MODE=kafka` the same happens across machines: bids go to the topic `bid-commands`
with the auction id as the key, so one sequencer handles all bids of an auction. The answer
returns through Redis. If a sequencer dies, another reads on from the last saved position, and
bids that were already handled are recognised by their key. If there is no answer in time, the
reply is 504 with an `idempotency_key`. Sending the same bid with that key tells what happened.
Bids that waited longer than 30 seconds are dropped.

Row locks and unique constraints in Postgres still guard every bid. The lanes make bidding fast;
they are not what makes it correct.

## Backpressure

| Limit | Setting | Default |
| --- | --- | --- |
| Bids in one process, waiting ones included | `INGEST_MAX_ACTIVE` | 150 |
| Of these, on one auction | `INGEST_AUCTION_ACTIVE` | 100 |
| Bids in the lanes of one process | `INGEST_CAPACITY` | 1000 |
| Of these, on one auction | `INGEST_AUCTION_CAPACITY` | 200 |

Beyond a limit, the answer is 503 with `Retry-After: 1`, at once. The first two limits apply
before a bid costs any work, and with one bid for each request they are the ones that act. The
limits of the lanes protect the sequencer, which reads from Kafka and has no requests.

## Read replica

`REPLICA_URL` sends the auction list and the bid history to a copy of the database. The copy may
be a moment behind, so nothing is decided from it. If it does not answer, these requests use the
main database, and the replica is left alone for 5 seconds.

## Search

`GET /search/items?q=` asks OpenSearch. Items reach it through `ItemSaved` events, and each
document carries the version of its item, so events that arrive late or twice change nothing.
`python -m app.workers.indexer --rebuild` copies all items again and may run at any time.

## Measurements

All of this ran on one machine with 4 CPUs, which also ran Postgres, its replica, Redis, Kafka,
OpenSearch and the load generator. Each result is from one run.

**The last five minutes of an auction** (`load/flood.sh`, [result](../load/results/flood.json)):
5,000 watchers, one process for bids, two for watchers. The bid rate climbs to 60 per second, with
a spike of 1,500 per second for 20 seconds, far more than one process can handle.

| | Median | p95 | p99 |
| --- | --- | --- | --- |
| Reply to a bid, outside the spike | 25 ms | 202 ms | 298 ms |
| Reply to a bid, in the spike | 515 ms | 684 ms | 796 ms |
| 503 in the spike | 1 ms | 96 ms | 308 ms |
| From the change to the watcher | 36 ms | 194 ms | 337 ms |

- All 44,141 bids got an answer: 4,803 accepted, 13,300 too low, 26,038 refused with 503.
- All 5,000 watchers stayed connected and saw the same final price, the one in the database. They
  received 10.8 million updates.
- Late bids extended the auction by 60 seconds.
- An earlier run lost 27 bids. The cause and the fix are in the [failure log](../FAILURE_LOG.md),
  entry 5.2.

**A busy auction next to a quiet one** (`python -m load.bench_isolation`): 60 bidders flood one
auction for 8 seconds, while single bids go to another.

| Reply time on the quiet auction | Median | p95 |
| --- | --- | --- |
| Before, with shared threads | 175 ms | 204 ms |
| After, with one lane per auction | 18 ms | 26 ms |
