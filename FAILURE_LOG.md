# Failure log

What broke while building each tier, why, and what fixed it. Only failures that
really happened are recorded here.

Each entry has: **Symptom**, **Cause**, **Fix**, **Lesson**.

## Tier 1

### 1.1 A beaten proxy still placed a bid

- **Symptom:** `test_manual_bid_above_the_proxy_wins_at_its_own_amount` failed. Alice led at
  1000 with a proxy maximum of 2000. Bob bid 9000 by hand. The resolver recorded Alice at
  2000 and then Bob at 9000.
- **Cause:** the resolver always showed the runner-up's limit, including when that limit had
  no effect on the price. Alice's private maximum was revealed for nothing, which breaks
  "in increments only as needed".
- **Fix:** the runner-up's bid is recorded only when it set the winning price.
- **Lesson:** 300 seeded random auctions passed with this bug in place, because amounts still
  increased and no limit was exceeded. The hand-written example caught it. Invariant tests
  and example tests find different bugs, so keep both.

### 1.2 Setting a proxy maximum crashed with a NOT NULL violation

- **Symptom:** three API tests failed with `null value in column "priority" of relation
  "proxy_bids"`, although the code sets `priority` before it flushes.
- **Cause:** the new row was already in the session when the code asked the database for the
  next priority number. SQLAlchemy flushes pending rows before it runs a query, so it
  inserted the half-filled row first.
- **Fix:** read the sequence first, fill the row, and only then add it to the session.
- **Lesson:** any query can flush. Build a row completely before adding it.

### 1.3 The generated migration left out a sequence

- **Symptom:** found while reading the generated migration, before it ran. The model declares
  `proxy_priority_seq`, but no `CREATE SEQUENCE` was generated.
- **Cause:** Alembic's autogenerate does not compare standalone sequences. `alembic check`
  also reports "no new upgrade operations" when one is missing.
- **Fix:** the create and drop statements are written by hand in `0001_core_schema.py`.
- **Lesson:** a generated migration is a draft. Tests build their database by running the
  migrations, not `create_all()`, so a gap like this would fail there.

### 1.4 `git push origin tier-1` was refused

- **Symptom:** `error: src refspec tier-1 matches more than one`.
- **Cause:** the branch and the tag for a tier have the same name.
- **Fix:** push with full names: `git push origin refs/heads/tier-1 refs/tags/tier-1`.
- **Lesson:** a branch and a tag may share a name, but every command that takes a short name
  then has to guess.

### 1.5 Pushing the tag returned HTTP 403

- **Symptom:** branches push normally, but `git push origin refs/tags/tier-1` fails with
  `HTTP 403`.
- **Cause:** the build environment's Git gateway accepts branch pushes and refuses tag pushes.
  It is not a GitHub permission: the same account has admin rights on the repository.
- **Fix:** none from inside that environment. `scripts/tag_tiers.sh` recreates the tags from
  the merge commits on `main` and pushes them. Run it once from a normal clone.
- **Lesson:** find out what the delivery path allows before the process depends on it.

## Tier 2

### 2.1 A replayed reply was not identical to the original

- **Symptom:** `test_parallel_retries_place_one_bid` got two different response bodies for one
  key. They held the same data with the fields in a different order. Only one bid was placed.
- **Cause:** the stored reply was in a `JSONB` column. `JSONB` keeps a parsed form and orders
  keys by length, so the text that comes back is not the text that went in.
- **Fix:** use the `JSON` type, which keeps the original text.
- **Lesson:** use `JSONB` for data to query and `JSON` or text for data to return unchanged.
  The test compared raw text. Comparing parsed JSON would have hidden this.

### 2.2 The cache made much less difference than expected

- **Symptom:** in the first benchmark one process served about 330 requests per second without
  the cache, and the cache improved single-client p95 only from 3.8 ms to 2.7 ms.
- **Cause:** the database was never the slow part. The query is a primary-key lookup. The time
  went to Python: the ORM, validation, and moving small dependencies to worker threads.
- **Fix:** dependencies that do no I/O became `async`, which avoids a thread hop for each. The
  numbers in `docs/perf.md` are from after that change. Under load the cache halves p95, and
  the document says plainly that the single-client gain is small.
- **Lesson:** measure before and after, and publish the result even when it is modest.

### 2.3 A test that ignored its own filter

- **Symptom:** the listing test returned auctions from another category.
- **Cause:** the test put `?category=books` in the path and also passed `params=`. `httpx`
  replaces the query string when `params` is given, so the filter was never sent.
- **Fix:** send the filter through `params`.
- **Lesson:** the second category in the test data is what exposed this. With only one
  category, the test would have passed without testing the filter.

## Tier 3

### 3.1 The baseline: how the Tier 2 code fails under parallel bids

Before changing anything, 1,000 bids from 20 users were sent at one auction through 15
connections, three times. Amounts were spread from 1,000 to 20,900 in steps of 100.

- **Symptom:** in every run about half of the accepted bids were lower than the bid accepted
  just before them, and one or two amounts were accepted twice.

  | Run | Accepted | Lower than or equal to the previous one | Amounts accepted twice |
  | --- | --- | --- | --- |
  | 1 | 44 | 19 | 1 |
  | 2 | 53 | 22 | 1 |
  | 3 | 47 | 23 | 2 |

- **Interleaving:** (run 2, bids 2 and 3)

  | Bidder 3 (4,700) | Bidder 8 (3,200) | Auction row |
  | --- | --- | --- |
  | reads price 1,000 | | 1,000 |
  | | reads price 1,000 | 1,000 |
  | 4,700 is enough: insert, set price 4,700, commit | | 4,700 |
  | | 3,200 is enough for the price it read: insert, set price 3,200, commit | **3,200** |

- **Cause:** a lost update. The price is read, checked in Python and written back, and nothing
  makes sure that it is still the same when it is written.
- **Fix:** the strategies in `app/services/bidding`.
- **Lesson:** the final price was right in all three runs, because the highest bids were
  repeated often enough to win in the end. A test that checked only the final price would
  have passed. The order of the accepted bids is what shows the bug.

### 3.2 A locked read that still returned old data

- **Symptom:** `test_bid_that_waited_sees_the_maximum_set_meanwhile`. Alice set a maximum of
  5,000 while Bob's bid of 2,000 waited for the row lock. Bob won at 2,000. Alice's proxy
  should have answered with 2,100.
- **Interleaving:**

  | Alice | Bob |
  | --- | --- |
  | locks the auction row | |
  | | runs `SELECT auctions JOIN proxy_bids ... FOR UPDATE OF auctions` and waits |
  | inserts her maximum, commits | |
  | | gets the lock: the auction row is new, the joined proxy row is still missing |
  | | decides without Alice's maximum and takes the lead |

- **Cause:** at READ COMMITTED, a statement that waited for a lock re-reads only the locked row.
  Rows from the other joined tables come from the snapshot taken when the statement began.
- **Fix:** take the lock in one statement and read in the next. The second statement gets a new
  snapshot.
- **Lesson:** `FOR UPDATE` protects the row it locks, not the whole query. This was found by
  reasoning about the query, then proved by a test that holds the lock on purpose. Random
  parallel load would rarely hit it.

### 3.3 "1,000 parallel bids" that were really 15

- **Symptom:** none, which was the problem. The first version of the load test used 100 threads
  but the default connection pool, which holds 5 connections plus 10 extra.
- **Cause:** 85 of the 100 threads were waiting for a connection, not competing for the
  auction.
- **Fix:** the test has its own pool of 60 connections. To check that the test can fail, the row
  lock was removed on purpose. The test then failed at once with a duplicate sequence number.
- **Lesson:** find the narrowest point before trusting a concurrency test, and break the code
  once to see the test fail.

### 3.4 The row lock is slowest for the bids that lose

- **Symptom:** in the benchmark, 36 bidders on one auction got 343 answers per second with the
  row lock, and only 14 accepted bids per second. The Lua strategy accepted 349.
- **Cause:** every bid waits for the lock, also a bid that is already too low. A reply took about
  100 ms, so bidders reacted to an old price and were refused again.
- **Fix:** none in the default strategy. Correctness did not suffer, and the numbers are the
  reason the other two strategies exist. See `docs/concurrency.md`.
- **Lesson:** latency changes behaviour. Slow replies do not only delay bids, they make most of
  them useless.

## Tier 4

### 4.1 An auction that could not be closed while people were bidding

- **Symptom:** the test that cancels an auction during a storm of bids hung. The cancellation had
  been waiting for a row lock for 68 seconds, while bids went on normally. The same test had
  passed many times in Tier 3.
- **Interleaving:** (Lua strategy)

  | Bid A | Bid B | Cancel |
  | --- | --- | --- |
  | takes a shared lock on the auction row | | |
  | | | asks for the exclusive lock and waits for A |
  | | takes a shared lock too | |
  | commits | | now has to wait for B |
  | next bid takes a shared lock | commits | now has to wait for the next bid, and so on |

- **Cause:** lock starvation, not a deadlock. With this strategy, saving a bid takes shared locks
  on the auction row, and shared locks do not wait for each other. The cancellation checked its
  permissions with a locking read before it stopped new bids, so there was never a gap. Tier 4
  made each bid's transaction a little longer by adding the outbox insert, and the gaps
  disappeared.
- **Fix:** the permission check reads without a lock. Only after bids are stopped in Redis does
  the cancellation take the row lock.
- **Lesson:** the bug was in Tier 3 already and only needed slightly longer transactions to
  appear. When readers share a lock, a writer needs a way to stop new readers first.

### 4.2 Every repeated event looked new

- **Symptom:** the test that delivers one event twice failed. The user got one notification, as
  they should, but the function reported two.
- **Cause:** the code counted inserted rows with `rowcount`. For an insert through the ORM,
  SQLAlchemy reports -1, which means "unknown", and `bool(-1)` is true.
- **Fix:** `INSERT ... ON CONFLICT DO NOTHING RETURNING id`. A returned id means the row is new.
- **Lesson:** the escrow decides in the same way whether a saga is new, so it uses `RETURNING`
  too.

### 4.3 An item without bids could never be sold again

- **Symptom:** found when auctions began to close by themselves. An auction that ended without a
  bid stays `closed`, and the rule "one active auction per item" counted it as active.
- **Fix:** the unique index leaves out closed auctions that have no price.

### 4.4 The failure paths of the escrow saga

Each path below has a test in `tests/saga/test_failures.py`. After every test, a check adds up all
wallets and all held money, and the sum must not have changed.

| # | What goes wrong | What would happen without care | What happens |
| --- | --- | --- | --- |
| 1 | The buyer has too little money | the auction waits forever | saga fails, auction cancelled, item free again |
| 2 | The hold fails before it moves money | the sale is lost | retried |
| 3 | The hold works but the answer is lost | the retry takes the money twice | the hold is recognised and not repeated |
| 4 | The hold keeps failing | the money may be stuck in escrow | refund, whether or not it was taken |
| 5 | A slow hold arrives after its own refund | money is taken for a cancelled sale | the refund left a mark, so the hold is refused |
| 6 | The buyer disputes, before or after shipping | | refund; shipping is refused from then on |
| 7 | The buyer disputes after confirming | both sides get the money | refused |
| 8 | The release keeps failing | giving up would refund a sale that was confirmed | retried forever, flagged for a person |
| 9 | The release is refused for good | the money stays in escrow | refund |
| 10 | The refund fails | the buyer loses the money | retried forever, flagged for a person |
| 11 | The worker dies after paying, before saving | the step is lost or done twice | the claim runs out, the step is repeated and changes nothing |
| 12 | A slow worker saves its result after another one took over | an old state overwrites a newer one | the version differs, so the result is dropped |
| 13 | The close event arrives twice | two holds | one saga per auction |
| 14 | The seller never ships | the money is held forever | refund after 7 days |
| 15 | The buyer never answers | the seller is never paid | release after 14 days |

Known gap: if the close event itself becomes a dead letter, no saga starts until somebody replays
it with `python -m app.workers.escrow --replay-dead-letters`.

## Tier 5

### 5.1 The bounded queue was not bounding anything

- **Symptom:** the first load test sent 800 bids per second to a process that handles about 340.
  The queue should have refused the rest with 503. Instead, bids timed out after 10 seconds.
- **Cause:** the queue was in the wrong place. Before a bid reached it, the process read the token
  and asked Redis about the rate limit in a pool of 40 threads. The bids piled up in front of
  that pool, where nothing had a limit.
- **Fix:** the gateway counts the bids that the process is working on, and refuses more before it
  spends any time on them. One auction may not use all the places.
- **Lesson:** a limit protects only what comes after it. It belongs at the front door.

### 5.2 One bid in 1,600 got no answer

- **Symptom:** in the five-minute load test, 27 of 44,522 bids failed with a closed connection. The
  one-minute trials had none.
- **Interleaving:**

  | Client | Server |
  | --- | --- |
  | has not used this connection for 5 seconds | |
  | | closes it, because it was idle for 5 seconds |
  | sends a bid on it, before it learns of that | |
  | gets "connection closed" instead of an answer | |

- **How it was confirmed:** 600 connections that each waited 5 seconds between two requests. With
  the default setting, 19 failed. With 75 seconds, none did.
- **Fix:** the server keeps idle connections for 75 seconds. That must be longer than the client,
  or the load balancer in front, keeps them.

### 5.3 Bids that people had given up on

- **Symptom:** the test that kills the sequencer found three bids that nobody had sent. They came
  from the test before it, which had left bids in Kafka on purpose.
- **Cause:** the test was right to complain. After a real outage the same would happen: bids that
  people had given up on would suddenly count.
- **Fix:** each bid in the topic has a time limit of 30 seconds. The sequencer drops older ones.
  The bidder was told "no answer yet" and can ask again with the same key.

### 5.4 Live updates from another database

- **Symptom:** tests that passed alone failed when several test groups ran at once. A watcher of
  auction 1 saw states that auction 1 never had.
- **Cause:** each group used its own Redis database number, but Redis Pub/Sub ignores that number.
  All groups shared the channel `live:1`.
- **Fix:** channel names carry the same prefix as the Kafka topics.

### 5.5 Watchers that were never counted out

- **Symptom:** after a watcher left, the process still counted it, and in time the limit on
  watchers would have locked everybody out.
- **Cause:** the clean-up began with an `await`. When the connection's task was cancelled, that
  `await` was cancelled too, and the lines after it never ran.
- **Fix:** counting out is a plain function without `await`, and it runs first.

### 5.6 A test that tested the wrong strategy

- **Symptom:** found while reading, not by a failure. Tests that switched `BID_STRATEGY` still ran
  the first strategy that had been used.
- **Cause:** the function that picks the strategy cached its answer under "no name given".
- **Fix:** the cache now uses the name of the strategy. The tests pass with all three.

## Tier 6

### 6.1 Every bid waited for company

- **Symptom:** the new dashboard showed a median of 58 ms for a bid. The trace showed that almost
  all of it passed before the sequencer began.
- **Cause:** the sequencer asked Kafka for "up to 100 bids within 50 ms". The client library waits
  the full 50 ms unless it gets all 100, so a single bid always waited. The tests of Tier 5 only
  checked that the answers were right.
- **Fix:** wait for one bid, then take whatever else is there. The median fell to 13 ms.
- **Lesson:** measure each step from the start. Nothing was wrong enough to fail a test, and the first
  dashboard showed it at once.

### 6.2 Growing made the alert service crash

- **Symptom:** in a flood on a real Kubernetes cluster, the notifier grew from 1 to 6 pods as it
  should, but the pods restarted up to three times.
- **Interleaving:**

  | Notifier A | Kafka | Notifier B |
  | --- | --- | --- |
  | handles an event | | starts and joins the group |
  | | shares the partitions out again | |
  | saves its position under the old arrangement | | |
  | gets `ILLEGAL_GENERATION` and ends | | |
  | | shares out again, because A is gone | gets the same error |

  So growing under load, which is when it happens, caused more of the same.
- **Fix:** this error is expected while the group changes. The consumer logs it and goes on. A new
  test lets consumers join and leave under load. It failed three times out of three before the fix.
- **Damage:** none to the data, since handling an event twice was already safe. Alerts were late.
- **Lesson:** scale a system under load before trusting that it scales. One consumer never shows this.

### 6.3 A hundred watchers never saw the end

- **Symptom:** in a trial of the final load test, 100 of 2,000 watchers waited in vain for the
  status `closed`.
- **Cause:** a mistake in the test. Watchers get the newest state, not each one. On one auction the
  payment was so quick that the newest state was already `paid`.
- **Fix:** the test, and the description for people who write a client, now say that every status
  other than `live` and `extended` means that the auction is over.
- **Lesson:** a client that waits for one exact state will miss it when only the newest state is sent.

### 6.4 The lag that never went to zero

- **Symptom:** after a load test, the notifier and the escrow worker showed a lag of 12 forever,
  although they had handled everything.
- **Cause:** the relay writes in transactions, and Kafka puts an invisible end mark after each. The
  mark counts as one message on each of the 12 partitions, and no consumer ever reads it.
- **Fix:** none needed in the code. The threshold for scaling is far above that, and the dashboard
  and the runbook explain it. Scaling to zero by lag would not work for these two.
- **Lesson:** know what a healthy value looks like before setting an alert on it.
