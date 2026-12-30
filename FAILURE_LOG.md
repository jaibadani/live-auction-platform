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
