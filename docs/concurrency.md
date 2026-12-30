# Handling concurrent bids

Two bidders read the price 1,000 at the same moment and both bid. Without protection both are
accepted, and the later write wins even if it is the lower bid. Section 3.1 of the
[failure log](../FAILURE_LOG.md) shows this happening to the Tier 2 code.

Three strategies solve it behind one interface, `BidStrategy.execute(command, clock, key)`.
Set `BID_STRATEGY` to choose one. **Every process that uses one database must use the same
strategy**, because `lua` keeps a copy of the auction in Redis that the others do not update.

All three call the same pure function, `decide()`, for the rules. The one exception is the
common case in the Lua script, which repeats the minimum-increment check.

## How they work

| | Pessimistic (default) | Optimistic | Lua |
| --- | --- | --- | --- |
| Idea | Lock the row, then read and write | Read freely, write only if the version is unchanged | Decide in Redis, then save to Postgres |
| When two bids meet | The second waits | The second starts again, up to 10 times | Redis runs them one after the other |
| A bid that is too low | Waits for the lock, then is refused | Is refused without waiting | Is refused by Redis and never reaches Postgres |
| If it cannot finish | It waits | 503 after 10 lost races | 503 after 20 lost races, or when Redis is down |
| Moving parts | Postgres | Postgres | Postgres and Redis, which must agree |

## Benchmark

36 bidders (3 processes with 12 threads), 5 seconds per row, on a 4-CPU container that also ran
Postgres and Redis. The strategies were called directly, without HTTP. Reproduce with
`python -m load.bench_concurrency`.

| Scenario | Strategy | Bids/s | Accepted/s | p50 ms | p95 ms | p99 ms |
| --- | --- | --- | --- | --- | --- | --- |
| One auction, every bidder raises | pessimistic | 343 | 14 | 106.6 | 161.9 | 396.3 |
| | optimistic | 588 | 32 | 79.8 | 114.6 | 189.3 |
| | lua | 744 | 349 | 3.8 | 188.0 | 318.8 |
| One auction, 90% of bids too low | pessimistic | 408 | 10 | 91.4 | 119.1 | 165.7 |
| | optimistic | 1,811 | 23 | 17.7 | 49.7 | 90.2 |
| | lua | 4,058 | 293 | 0.8 | 44.0 | 238.7 |
| 300 auctions, every bidder raises | pessimistic | 1,476 | 237 | 23.7 | 49.7 | 70.1 |
| | optimistic | 1,789 | 286 | 18.7 | 45.3 | 66.7 |
| | lua | 3,578 | 531 | 6.0 | 38.5 | 70.7 |

"Bids/s" counts every answered bid, including refused ones. No strategy gave up on a bid in any
of these runs. This was one run per row on a shared machine, so small differences mean nothing.

### Reading the numbers

- **Accepted bids per second on one auction** is where they differ most. The bidders learn the
  price from their last reply. When a reply takes 100 ms, the price has moved on by the time the
  next bid arrives, and most bids are refused. Faster replies mean more bids that still count.
- **Pessimistic** makes every bid wait in one queue, including the ones that will be refused.
- **Optimistic** wins against pessimistic here mainly because refused bids do not wait.
- **Lua** has the best median by far and the worst p95 on the busiest auction. Refusals take
  under a millisecond. Accepted bids still have to update the same Postgres row one at a time,
  and Redis lets them arrive there faster than Postgres can commit them.

## Which one to use

- **Pessimistic is the default.** It has the fewest ways to go wrong, it never asks a client to
  retry, and across many auctions it is within about 20% of optimistic.
- **Optimistic** fits when most bids are refused or most auctions are quiet. Under heavy
  contention it can run out of attempts, and then the client has to retry.
- **Lua** fits a few very busy auctions. The price is a second copy of the state. Bidding stops
  when Redis is down. There is no fallback to row locks, because Redis would come back with an
  old price.

## Keeping Redis and Postgres in agreement

| What can go wrong | What happens |
| --- | --- |
| Redis loses its data | The next bid loads the state from Postgres while holding the row lock. |
| Redis accepts a bid and saving it fails | The copy is deleted. The bidder gets an error, never a success. |
| Two accepted bids are saved in the wrong order | The auction row only moves to a higher version, so the newer price stays. |
| The copy is older than Postgres | It gives out a position that is taken. The unique constraint refuses it, the copy is reloaded, and the bid is tried again. |
| The auction closes while bids are being saved | Closing first stops new bids in Redis, waits up to a second for accepted ones, then locks the row. A bid that arrives after that is rolled back and refused. |

If saving a bid fails while later bids are on their way to Postgres, the history can skip a
position. No acknowledged bid is lost.

## Ties and order

- Each visible bid gets the next `sequence` number in its auction, under the lock, through the
  version check, or in the Redis script.
- Equal bids by hand: the first to get a number wins. The second no longer exceeds the price, so
  it is refused.
- Equal private maximums: each stores the auction version at which it was set. The lowest wins.
- Two unique constraints back this up in the database: one bid per (auction, sequence), and one
  bid per (auction, amount).

"First" means first to be processed, not first to be sent. Bids that wait for the same lock are
not guaranteed to get it in the order in which they arrived.

## Anti-sniping

A visible bid in the last 30 seconds moves the end time back by 30 seconds. All extensions
together add at most 10 minutes. The three values are settings (`ANTI_SNIPE_*`). Raising a
private maximum without placing a visible bid does not extend the auction.
