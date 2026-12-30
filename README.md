# Live Auction Platform

A live auction backend built in six tiers. Each tier adds one kind of engineering
problem on top of a working system: modelling, performance, concurrency,
decoupling, scale, and operations.

## Tier status

| Tier | Focus | Status |
| --- | --- | --- |
| 1 | Model and logic | in progress |
| 2 | Single-service performance | not started |
| 3 | Concurrency and consistency | not started |
| 4 | Decoupling | not started |
| 5 | Scale | not started |
| 6 | Operate | not started |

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
