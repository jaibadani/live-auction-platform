"""How much does one busy auction slow down the others?

Many bidders bid on one auction as fast as they can. One more bidder bids on a quiet auction.
Prints the reply times of the quiet one. Run: python -m load.bench_isolation
"""

import threading
import time

import httpx

from app.infra.db import get_sessionmaker
from app.infra.models import Auction
from load.flood_data import prepare
from load.server import serve

BUSY_BIDDERS, SECONDS = 60, 8


def bid(client: httpx.Client, auction: int, token: str, amount: int) -> httpx.Response:
    headers = {"Authorization": f"Bearer {token}"}
    return client.post(f"/auctions/{auction}/bids", json={"amount": amount}, headers=headers)


def main() -> None:
    hot, quiet = prepare(10, BUSY_BIDDERS), prepare(10, 1)
    stop = threading.Event()

    def flood(base: str, token: str) -> None:
        with httpx.Client(base_url=base, timeout=30) as client:
            amount = 1000
            while not stop.is_set():
                reply = bid(client, hot["auction"], token, amount)
                amount = reply.json().get("minimum", amount + 100)

    limits = {"BID_IP_BURST": "1000000", "BID_USER_BURST": "1000000"}
    with serve(8098, **limits) as base:
        threads = [threading.Thread(target=flood, args=(base, t)) for t in hot["tokens"]]
        for thread in threads:
            thread.start()
        time.sleep(1)
        times, amount, end = [], 1000, time.monotonic() + SECONDS
        with httpx.Client(base_url=base, timeout=30) as client:
            while time.monotonic() < end:
                started = time.perf_counter()
                reply = bid(client, quiet["auction"], quiet["tokens"][0], amount)
                times.append((time.perf_counter() - started) * 1000)
                assert reply.status_code == 201, reply.text
                amount += 100
                time.sleep(0.02)
        stop.set()
        for thread in threads:
            thread.join()
    times.sort()
    with get_sessionmaker()() as session:
        busy = session.get_one(Auction, hot["auction"]).last_sequence
    p50, p95 = times[len(times) // 2], times[int(len(times) * 0.95)]
    print(f"quiet auction: n={len(times)} p50={p50:.1f} ms p95={p95:.1f} ms; busy: {busy} accepted")


if __name__ == "__main__":
    main()
