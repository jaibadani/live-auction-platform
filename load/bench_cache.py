"""Latency of GET /items/{id} without and with the Redis cache.

    python -m load.bench_db && python -m load.bench_cache

Items are requested with a skewed popularity: a few are very popular, most are not.
Each client waits for its reply before it sends the next request.
"""

import os
import random
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

import httpx
from redis import Redis

from load.bench_db import SERVER
from load.server import serve

ITEMS = 200_000
REQUESTS = 3_000
REDIS_URL = os.environ.get("BENCH_REDIS_URL", "redis://localhost:6379/14")


def client_run(base: str, seed: int, requests: int) -> list[float]:
    rng, times = random.Random(seed), []
    with httpx.Client(base_url=base) as client:
        for _ in range(requests):
            item = min(ITEMS, int(rng.paretovariate(0.9)))
            start = time.perf_counter()
            client.get(f"/items/{item}").raise_for_status()
            times.append((time.perf_counter() - start) * 1000)
    return times


def measure(base: str, clients: int) -> str:
    start = time.perf_counter()
    with ThreadPoolExecutor(clients) as pool:
        runs = pool.map(lambda n: client_run(base, n, REQUESTS // clients), range(clients))
        times = [t for run in runs for t in run]
    rate = len(times) / (time.perf_counter() - start)
    cuts = statistics.quantiles(times, n=100)
    return f"{cuts[49]:.2f} | {cuts[94]:.2f} | {cuts[98]:.2f} | {rate:,.0f}"


def main() -> None:
    redis = Redis.from_url(REDIS_URL)
    env = {
        "DATABASE_URL": SERVER,
        "REDIS_URL": REDIS_URL,
        "JWT_SECRET": "benchmark-secret-of-at-least-32-bytes",
    }
    print("| Cache | Clients | p50 ms | p95 ms | p99 ms | Requests/s |")
    print("| --- | --- | --- | --- | --- | --- |")
    for enabled in ("false", "true"):
        with serve(ITEM_CACHE_ENABLED=enabled, **env) as base:
            measure(base, 4)  # warm up connections and, when enabled, the cache
            for clients in (1, 8):
                print(f"| {'on' if enabled == 'true' else 'off'} | {clients} | ", end="")
                print(f"{measure(base, clients)} |", flush=True)
    stats = redis.info("stats")
    print(f"\nRedis hits {stats['keyspace_hits']:,}, misses {stats['keyspace_misses']:,}")
    redis.flushdb()


if __name__ == "__main__":
    main()
