# Service-level objectives

What the platform promises, how it is measured, and what happens when it is missed. All goals
cover the last 30 days.

| | Goal | Measured as | Allowed misses in 30 days |
| --- | --- | --- | --- |
| Bids are answered fast | 99% of bids are acknowledged within 200 ms | time from the arrival at the API to the answer, for accepted and rejected bids | 1% of the bids |
| Bids are answered at all | 99.9% of bids get a real answer | bids without 503, 504 or 5xx, of all bids | 0.1% of the bids |
| Watchers are up to date | 99% of changes are sent to a watcher within 1 second | time from the commit to sending, for each watcher | 1% of the updates |
| Money moves | 99.9% of money movements have a known outcome at the first attempt | escrow steps without outcome `unknown`, of all steps | 0.1% of the steps |
| No bid is lost or counted twice | always | the chaos test, before each release | none |

- **A bid that is too low is a good answer.** So is "too many requests" to one user. "Try again,
  we are busy" (503) is not, even though it is quick.
- **Measured in the API**, so the network between the bidder and the API is not included. A load
  test measures from outside, see the [README](../README.md).
- **A payment that is refused is not a failure.** An empty wallet is the buyer's business. A
  failure is a payment of which we do not know whether it happened.

## Queries

The dashboard "Live auction platform" in Grafana shows all of these. For 30 days, replace the
range with `[30d]`.

```promql
# bids within 200 ms
sum(rate(auction_bid_duration_seconds_bucket{outcome=~"accepted|rejected", le="0.2"}[30d]))
  / sum(rate(auction_bid_duration_seconds_count{outcome=~"accepted|rejected"}[30d]))

# bids with a real answer
sum(rate(auction_bid_duration_seconds_count{outcome=~"accepted|rejected"}[30d]))
  / sum(rate(auction_bid_duration_seconds_count[30d]))

# updates within 1 second
sum(rate(auction_broadcast_delay_seconds_bucket{le="1.0"}[30d]))
  / sum(rate(auction_broadcast_delay_seconds_count[30d]))

# money movements with a known outcome
sum(rate(auction_escrow_steps_total{outcome!="unknown"}[30d]))
  / sum(rate(auction_escrow_steps_total[30d]))
```

## When a goal is in danger

An alert wakes somebody when bids use up the budget 14.4 times faster than allowed. At that speed,
2% of the budget of 30 days is gone in one hour. The alert looks at the last hour and at the last
five minutes, so it does not fire for a short spike and stops soon after the problem is over. The
rules are in [observability/rules.yml](../observability/rules.yml), and what to do is in the
[runbook](runbook.md).

If the budget of a goal is used up, new features wait and the work goes into the cause.

## What the goals do not say

They were chosen before there was any real traffic. After a month in use, compare them with what
people notice, and change them if they are too strict or too loose.
