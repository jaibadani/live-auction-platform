"""Token buckets in Redis, checked and charged in one atomic script.

A bucket holds up to `capacity` tokens and refills at `per_second`. This allows a short burst
and limits the steady rate.
"""

import logging
from dataclasses import dataclass

from redis import Redis, RedisError

log = logging.getLogger(__name__)

# KEYS: one bucket each. ARGV: capacity and refill rate for each bucket.
# A token is taken from every bucket or from none, so a user who is over their own limit
# does not also use up the allowance of everyone behind the same IP address.
# Returns 0 when allowed, otherwise the milliseconds to wait. Time comes from Redis, so app
# servers with different clocks agree.
_TAKE = """
local t = redis.call('TIME')
local now = t[1] * 1000 + math.floor(t[2] / 1000)
local tokens, wait = {}, 0
for i, key in ipairs(KEYS) do
  local capacity, rate = tonumber(ARGV[2 * i - 1]), tonumber(ARGV[2 * i])
  local saved = redis.call('HMGET', key, 'tokens', 'at')
  local have = tonumber(saved[1]) or capacity
  local elapsed = math.max(0, now - (tonumber(saved[2]) or now))
  tokens[i] = math.min(capacity, have + elapsed * rate / 1000)
  if tokens[i] < 1 then
    wait = math.max(wait, math.ceil((1 - tokens[i]) * 1000 / rate))
  end
end
if wait > 0 then return wait end
for i, key in ipairs(KEYS) do
  local capacity, rate = tonumber(ARGV[2 * i - 1]), tonumber(ARGV[2 * i])
  redis.call('HSET', key, 'tokens', tostring(tokens[i] - 1), 'at', now)
  redis.call('PEXPIRE', key, math.ceil(capacity * 1000 / rate) + 1000)
end
return 0
"""


@dataclass(frozen=True, slots=True)
class Bucket:
    key: str
    capacity: int
    per_second: float


class RateLimiter:
    def __init__(self, redis: Redis) -> None:
        self._take = redis.register_script(_TAKE)

    def wait_ms(self, *buckets: Bucket) -> int:
        """Take a token and return 0, or return how long the caller should wait."""
        args = [value for b in buckets for value in (b.capacity, b.per_second)]
        try:
            return int(self._take([b.key for b in buckets], args))
        except RedisError as exc:
            # Fail open. Losing the limit for a while is better than refusing every bid.
            log.error("rate limiter unavailable: %s", exc)
            return 0
