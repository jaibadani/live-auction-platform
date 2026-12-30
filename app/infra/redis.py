from functools import lru_cache

from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.infra.settings import get_settings


@lru_cache
def get_redis() -> Redis:
    """Short timeouts and no retries: a slow Redis must not make every request slow."""
    return Redis.from_url(
        get_settings().redis_url,
        decode_responses=True,
        socket_timeout=0.5,
        socket_connect_timeout=0.5,
        retry=Retry(NoBackoff(), 0),
    )
