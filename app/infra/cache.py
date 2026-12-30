"""Cache-aside on Redis.

A plain "delete after write" leaves a race: a reader loads the old row, a writer commits and
deletes the key, and then the reader stores the old row again. Each key therefore has a
generation number. A writer raises it, and a reader stores a value only if the generation is
still the one it saw before it read the database.

Redis is an optimisation here. If it fails, callers get the database value.
"""

import json
import logging
import random
from collections.abc import Callable

from redis import Redis, RedisError

log = logging.getLogger(__name__)

_GENERATION_TTL = 3600  # far longer than any read takes

_STORE = """
if (redis.call('GET', KEYS[2]) or '') ~= ARGV[1] then return 0 end
redis.call('SET', KEYS[1], ARGV[2], 'EX', ARGV[3])
return 1
"""


class Cache:
    def __init__(self, redis: Redis, ttl_seconds: int, enabled: bool = True) -> None:
        self._redis = redis
        self._ttl = ttl_seconds
        self._enabled = enabled
        self._store = redis.register_script(_STORE)

    def get_or_load(self, key: str, load: Callable[[], dict]) -> dict:
        if not self._enabled:
            return load()
        try:
            cached, generation = self._redis.mget(key, f"{key}:gen")
        except RedisError as exc:
            log.warning("cache read failed: %s", exc)
            return load()
        if cached is not None:
            return json.loads(cached)
        value = load()
        # Spread expiry over 10% so that keys filled together do not all expire together.
        ttl = self._ttl + random.randint(0, self._ttl // 10)
        try:
            self._store([key, f"{key}:gen"], [generation or "", json.dumps(value), ttl])
        except RedisError as exc:
            log.warning("cache write failed: %s", exc)
        return value

    def invalidate(self, key: str) -> None:
        """Call after the commit. If this fails, readers may see the old value for one TTL."""
        try:
            with self._redis.pipeline(transaction=True) as pipe:
                pipe.incr(f"{key}:gen")
                pipe.expire(f"{key}:gen", _GENERATION_TTL)
                pipe.delete(key)
                pipe.execute()
        except RedisError as exc:
            log.error("cache invalidation failed for %s: %s", key, exc)
