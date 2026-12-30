# Events, modules and escrow

## One program, clear modules

The platform is still one code base with one database. Each module is a package or file in
`app/services` and may use only the modules listed in `tests/unit/test_modules.py`, only through
what they export. A test reads the imports and fails when a rule is broken.

| Module | Job | May use |
| --- | --- | --- |
| accounts | users, login, wallets | |
| catalog | items | |
| bidding | accept or refuse bids | |
| auctions | life of an auction, opening and closing on time | bidding, catalog |
| escrow | the money after an auction | accounts, auctions |
| notifications | outbid alerts | |

`app/gateway.py` is the one entry point in front of them. `MODULES='["bidding"]'` makes a process
serve only some of them.

What is not separated: all modules share one database, and `auctions` and `bidding` both read and
write the `auctions` table. Splitting them into services would start there.

## Processes

| Process | Start with | Copies |
| --- | --- | --- |
| API | `uvicorn app.main:app` | any number |
| relay | `python -m app.workers.relay` | one active, others wait |
| notifier | `python -m app.workers.notifier` | up to 12, one per partition |
| escrow | `python -m app.workers.escrow` | any number |
| scheduler | `python -m app.workers.scheduler` | any number |

## From a bid to an alert

1. The bid and its event are saved in one transaction (`outbox` table). There is never a bid
   without its event, or an event without its bid.
2. The relay publishes events to the Kafka topic `auction-events`. The auction id is the key, so
   the events of one auction stay in order.
3. The notifier reads them and adds a notification for the user who lost the lead.

**Exactly once, and where it ends.** The relay stores its progress in Kafka in the same
transaction as the events, so a consumer that reads only committed messages sees each event once,
also when the relay is killed at the worst moment. A consumer can still handle an event twice, if
it dies after the work and before saving its place. So every handler must accept repeats: the
notifier has a unique key on (event, user), and the escrow has one saga per auction.

**When handling fails.** An event is tried five times with growing pauses, while the later events
of that partition wait, so the order holds. Then it is copied to a dead-letter topic
(`auction-events.<group>.dlq`) with the error, and the partition moves on. If the database itself
is down, nothing is moved there: the worker stops and starts again from the same event. After a
fix, `--replay-dead-letters` handles the dead letters again.

## The escrow saga

```
holding -> awaiting_delivery -> releasing -> completed
   |  \            |                |
   |   \           v                |
   |    +----> refunding <----------+
   v               v
 failed         refunded
```

The payment and the saga's own row cannot change in one transaction, since the payment may belong
to another company one day. So a worker claims the saga for 60 seconds, makes the payment, and
saves the result. If it dies in between, the claim runs out and another worker repeats the step.
Repeating is safe because each payment is made at most once per auction.

| Step | If refused | If the answer never comes | Compensation |
| --- | --- | --- | --- |
| Hold the buyer's money | failed, auction cancelled | 5 tries, then refund | refund; if no hold exists, leave a mark that blocks a late one |
| Wait for delivery | | seller does not ship in 7 days: refund. Buyer says nothing for 14 days after shipping: release | refund on a dispute |
| Release to the seller | refund the buyer | try forever, ask for a person after 5 tries | none: it is the last step |
| Refund the buyer | try forever, ask for a person after 5 tries | the same | none: it is itself the compensation |
