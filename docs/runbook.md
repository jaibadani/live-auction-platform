# Runbook

What to do when an alert fires. The commands are for Kubernetes. With Docker Compose, use
`docker compose -f docker-compose.yml -f docker-compose.app.yml` with `ps`, `logs` and `restart`.

```bash
alias k='kubectl -n auction'
# SQL on the main database
sql() { psql "${DATABASE_URL/+psycopg/}" -c "$1"; }
# Who reads what, and how far behind
lag() { kafka-consumer-groups.sh --bootstrap-server "$KAFKA_BOOTSTRAP" --describe --group "$1"; }
```

**Safe at any time:** restarting any pod. Every worker continues where the last one stopped, bids
and payments are recognised when they come twice, and only one relay is active. **Never:** delete a
topic or a consumer group, change rows in `bids`, `wallets` or `escrow_holds` by hand, or set
`published_at` in `outbox`.

## The sequencer is down

*Alert `SequencerDown`. Bidders get 504 with an `idempotency_key`. Watching and browsing work.*

Bids wait in Kafka for up to 30 seconds. After that they are dropped, and the bidders have
already been told that there was no answer. So nothing wrong is saved, but nobody can bid.

1. `k get pods -l app.kubernetes.io/name=sequencer` and `k logs deploy/sequencer --tail=50`.
2. Pick the matching case:

   | What you see | What to do |
   | --- | --- |
   | No pods | `k get scaledobject,hpa`. KEDA must keep at least two. Until it does: `k scale deploy/sequencer --replicas=2` |
   | `CrashLoopBackOff` with `OperationalError` | Postgres does not answer. That is the problem to solve. The sequencer starts again by itself. |
   | `CrashLoopBackOff` with another error after a release | `k rollout undo deploy/sequencer` |
   | `Running`, but the lag grows | It hangs, or is too slow. `k rollout restart deploy/sequencer`, then see the next section. |

3. If it cannot be fixed quickly, let the API handle bids itself. Both ways use the same locks, so
   they can overlap while the pods change:
   `k set env deploy/api INGEST_MODE=direct`
4. Check: `lag sequencer` goes to 0, and bids are accepted again on the dashboard.

After a crash, it takes up to 6 seconds until Kafka gives the auctions to another sequencer.

Auctions that ended in the meantime closed without the late bids. Tell the seller. If an admin
decides to repeat the sale, that is a new auction.

## Kafka lag is growing

*Alert `KafkaLagGrowing`. What people notice depends on the group: `notifier` late alerts, `escrow`
late payments, `indexer` old search results, `sequencer` slow bids.*

1. `lag <group>`. A lag of 1 on each partition is normal, except for the sequencer: it is the end
   mark of a Kafka transaction, which nobody reads.
2. Is it all partitions, or only one?
   - **One:** a single event or a single auction holds it up. Look for `attempt` in
     `k logs deploy/<group>`. After five attempts the event becomes a dead letter, and the
     partition goes on by itself.
   - **All:** the group is too slow, or something behind it is. Look at the time in the trace
     (Jaeger, service `auction-<group>`), and at Postgres.
3. More pods help only up to 12, the number of partitions. The sequencer and the notifier grow by
   themselves. For the others: `k scale deploy/<group> --replicas=4`. If the database is the slow
   part, more pods make it worse.
4. Check: the lag goes down. Kafka keeps events for 7 days, so nothing is lost before that.

## Events do not reach Kafka

*Alert `OutboxNotPublished`. No outbid alerts, no payments, no search updates. Bidding works.*

The events are safe in the `outbox` table and go out in order when the relay is back.

1. `k logs -l app.kubernetes.io/name=relay --tail=50`. One relay says `ready`. The other one waits.
2. If none says `ready`, an old relay may still hold the lock on a dead connection:
   `sql "SELECT pid, state, state_change FROM pg_locks JOIN pg_stat_activity USING (pid) WHERE locktype = 'advisory' AND objid = 168587728"`.
   If no running pod belongs to it: `sql "SELECT pg_terminate_backend(<pid>)"`.
3. If it stops with a Kafka error, Kafka is the problem to solve.
4. Check: `auction_outbox_unpublished` goes to 0.

## An escrow is stuck

*Alert `EscrowNeedsAttention`: money could not be moved after 5 attempts. Alert `EscrowNotRunning`:
nobody even tries.*

1. Which sales, and why:

   ```bash
   sql "SELECT auction_id, state, amount, attempts, last_error, due_at FROM escrow_sagas
        WHERE needs_attention OR (state NOT IN ('completed', 'refunded', 'failed') AND due_at < now())"
   ```

2. If `attempts` stays 0 and `due_at` is long past, the worker is down:
   `k logs deploy/escrow --tail=50`, then `k rollout restart deploy/escrow`.
3. Otherwise, `state` says where it is stuck:

   | State | The money is | What to do |
   | --- | --- | --- |
   | `holding` | with the buyer, or held | Nothing. After 5 attempts it becomes a refund by itself. |
   | `releasing` | held, owed to the seller | Solve what `last_error` says. It is tried again at least every 5 minutes. |
   | `refunding` | held, owed to the buyer | The same. |
   | `awaiting_delivery` | held | Not stuck. It waits for the seller or the buyer, and has a time limit. |

4. To try again now instead of in 5 minutes:
   `sql "UPDATE escrow_sagas SET due_at = now() WHERE auction_id = <id>"`. This is safe, because
   each payment can happen only once for an auction.
5. **Do not** change `state`, and do not correct wallets by hand. If the money really has to go the
   other way, that needs a change in the code with a test.
6. Check: `needs_attention` is cleared by itself, and the `history` column shows each step.

An auction that closed with a winner but has no row in `escrow_sagas` lost its event. See
[dead letters](#dead-letters).

## Dead letters

*Alert `DeadLetters`. An event failed five times and was put aside.*

1. The reason is in the log: `k logs deploy/<group> | grep -B6 "moved"`.
2. Fix the cause first. Otherwise the replay stops at the first event.
3. Replay: `k exec deploy/<group> -- python -m app.workers.<group> --replay-dead-letters`. It is
   safe to do so twice.

## Bids are slow or refused

*Alerts `BidsTooSlow` and `BidsFailing`.*

1. Which outcome grows on the dashboard?
   - **`overloaded` (503):** more bids than the pods can handle.
     `k get hpa`. If `api` is at its maximum, raise it: `k patch hpa api -p '{"spec":{"maxReplicas":20}}'`.
     If only one auction is that busy, more pods do not help, since its bids run one after
     another. `BID_STRATEGY=lua` is faster there, see [concurrency.md](concurrency.md). All pods
     must change together, so do that in a quiet moment.
   - **`unknown` (504):** see [the sequencer](#the-sequencer-is-down).
   - **`failed` (500):** a bug, or the database. `k logs deploy/api --tail=100`.
2. Slow, but not refused: open a slow trace in Jaeger (service `auction-api`, minimum duration
   200 ms). The longest bar shows where the time goes.
