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
