"""Compare the three bidding strategies.

    python -m load.bench_concurrency [SECONDS_PER_ROW]

It uses its own database, auction_bench_bids. 3 processes with 12 threads each call the
strategies directly, without HTTP, so the numbers show the cost of a bid and not of FastAPI.
"""

import os
import random
import statistics
import sys
import time
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import timedelta

from alembic import command as alembic
from alembic.config import Config
from redis import Redis
from sqlalchemy import create_engine, insert, make_url, text
from sqlalchemy.orm import sessionmaker

from app.domain.auction import AuctionStatus
from app.domain.placement import BidCommand
from app.infra.clock import utcnow
from app.infra.models import Auction, Item, Role, User
from app.services.bidding.errors import BidConflict
from app.services.bidding.lua import LuaStrategy
from app.services.bidding.optimistic import OptimisticStrategy
from app.services.bidding.pessimistic import PessimisticStrategy
from load.bench_db import SERVER

URL = make_url(SERVER).set(database="auction_bench_bids").render_as_string(hide_password=False)
REDIS_URL = os.environ.get("BENCH_REDIS_URL", "redis://localhost:6379/14")
PROCESSES, THREADS = 3, 12
AUCTIONS, BUYERS = 300, 100

# name: (number of auctions, share of bids that are hopelessly low)
SCENARIOS = {
    "one auction, every bidder raises": (1, 0.0),
    "one auction, 90% of bids too low": (1, 0.9),
    "300 auctions, every bidder raises": (AUCTIONS, 0.0),
}


def build() -> None:
    url = make_url(URL)
    admin = create_engine(url.set(database="postgres"), isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f'DROP DATABASE IF EXISTS "{url.database}" WITH (FORCE)'))
        connection.execute(text(f'CREATE DATABASE "{url.database}"'))
    os.environ["DATABASE_URL"] = URL
    os.environ.setdefault("JWT_SECRET", "benchmark-secret-of-at-least-32-bytes")
    alembic.upgrade(Config("alembic.ini"), "head")


def reset() -> None:
    now = utcnow()
    engine = create_engine(URL)
    with engine.begin() as connection:
        connection.execute(text("TRUNCATE users, items, auctions, bids RESTART IDENTITY CASCADE"))
        people = [Role.SELLER] + [Role.BUYER] * BUYERS
        connection.execute(
            insert(User),
            [{"email": f"{n}@b", "password_hash": "x", "role": r} for n, r in enumerate(people)],
        )
        connection.execute(
            insert(Item), [{"seller_id": 1, "title": "x", "description": ""}] * AUCTIONS
        )
        end = now + timedelta(days=1)
        connection.execute(
            insert(Auction),
            [
                {
                    "item_id": n + 1,
                    "category": "x",
                    "status": AuctionStatus.LIVE,
                    "starting_price": 1000,
                    "min_increment": 100,
                    "start_time": now - timedelta(days=1),
                    "end_time": end,
                    "original_end_time": end,
                }
                for n in range(AUCTIONS)
            ],
        )
    engine.dispose()
    Redis.from_url(REDIS_URL).flushdb()


def worker(name: str, auctions: int, low_share: float, until: float) -> tuple[list, Counter]:
    engine = create_engine(URL, pool_size=THREADS, max_overflow=0)
    sessions = sessionmaker(engine, expire_on_commit=False)
    strategy = {
        "pessimistic": lambda: PessimisticStrategy(sessions),
        "optimistic": lambda: OptimisticStrategy(sessions),
        "lua": lambda: LuaStrategy(sessions, Redis.from_url(REDIS_URL, decode_responses=True)),
    }[name]()

    def bidder(seed: int) -> tuple[list, Counter]:
        rng, times, results, minimum = random.Random(seed), [], Counter(), {}
        while time.time() < until:
            auction = rng.randint(1, auctions)
            low = rng.random() < low_share
            amount = 1 if low else minimum.get(auction, 1000)
            bid = BidCommand(auction, rng.randint(2, BUYERS + 1), amount)
            start = time.perf_counter()
            try:
                body = strategy.execute(bid, utcnow).body
            except BidConflict:
                results["gave up"] += 1
            else:
                if "error" in body:
                    results["refused"] += 1
                    minimum[auction] = body["minimum"]
                else:
                    results["accepted"] += 1
                    minimum[auction] = body["current_price"] + 100
            times.append((time.perf_counter() - start) * 1000)
        return times, results

    with ThreadPoolExecutor(THREADS) as pool:
        runs = list(pool.map(bidder, [os.getpid() * 100 + n for n in range(THREADS)]))
    engine.dispose()
    return [t for times, _ in runs for t in times], sum((r for _, r in runs), Counter())


def main() -> None:
    seconds = float(sys.argv[1]) if len(sys.argv) > 1 else 5
    build()
    print("| Scenario | Strategy | Bids/s | Accepted/s | p50 ms | p95 ms | p99 ms | Gave up |")
    print("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for scenario, (auctions, low_share) in SCENARIOS.items():
        for name in ("pessimistic", "optimistic", "lua"):
            reset()
            until = time.time() + 0.5 + seconds
            with ProcessPoolExecutor(PROCESSES) as pool:
                args = [name, auctions, low_share, until]
                futures = [pool.submit(worker, *args) for _ in range(PROCESSES)]
                runs = [future.result() for future in futures]
            times = [t for run, _ in runs for t in run]
            results = sum((r for _, r in runs), Counter())
            cuts = statistics.quantiles(times, n=100)
            print(
                f"| {scenario} | {name} | {len(times) / seconds:,.0f} "
                f"| {results['accepted'] / seconds:,.0f} "
                f"| {cuts[49]:.1f} | {cuts[94]:.1f} | {cuts[98]:.1f} "
                f"| {results['gave up'] / len(times):.1%} |",
                flush=True,
            )


if __name__ == "__main__":
    main()
