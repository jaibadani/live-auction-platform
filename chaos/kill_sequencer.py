"""Kill the bid sequencer again and again in the middle of live auctions, and check that no bid
was lost and none counted twice. Exits with 0 only if every check holds.

The platform must be running, with INGEST_MODE=kafka and the same JWT_SECRET as here:

    docker compose -f docker-compose.yml -f docker-compose.app.yml up -d --build --wait
    python -m chaos.kill_sequencer
    python -m chaos.kill_sequencer --target k8s --api http://localhost:8080

The bidders behave like a good client: each bid has an Idempotency-Key, and a bid without an
answer is sent again with the same key. What they were told is then compared with the database.
"""

import argparse
import json
import random
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import httpx
from sqlalchemy import func, select

from app.infra.db import get_sessionmaker
from app.infra.models import Bid, EscrowHold, OutboxEvent
from load.flood_data import check_sales, prepare

COMPOSE = ["docker", "compose", "-f", "docker-compose.yml", "-f", "docker-compose.app.yml"]
POD = "app.kubernetes.io/name=sequencer"


def run(*command: str) -> str:
    return subprocess.run(command, check=True, capture_output=True, text=True).stdout


def kill(target: str) -> str:
    """With Compose: SIGKILL, so no time to finish anything, and then a new start. In Kubernetes:
    delete a pod with hardly any notice, and the Deployment replaces it."""
    if target == "compose":
        run(*COMPOSE, "kill", "-s", "SIGKILL", "sequencer")
        run(*COMPOSE, "start", "sequencer")
        return "sequencer"
    pods = run("kubectl", "-n", "auction", "get", "pods", "-l", POD, "-o", "name").split()
    pod = random.choice(pods)
    run("kubectl", "-n", "auction", "delete", pod, "--grace-period=0", "--force")
    return pod


@dataclass
class Told:
    """What the bidders were told."""

    accepted: dict[int, tuple[int, int]]  # bid id: auction, amount
    times: list[float]  # when a bid was accepted
    retries: int = 0
    answers: int = 0


def bidder(
    number: int, api: str, token: str, auctions: list[int], stop: threading.Event, told: Told
):
    rng, count = random.Random(number), 0
    lowest = dict.fromkeys(auctions, 1000)
    with httpx.Client(
        base_url=api, timeout=30, headers={"Authorization": f"Bearer {token}"}
    ) as web:
        while not stop.is_set():
            auction, count = rng.choice(auctions), count + 1
            body = {"amount": lowest[auction] + 100 * rng.randrange(3)}
            key = f"chaos-{auctions[0]}-{number}-{count}"
            while True:  # until there is a real answer, even after the auction has ended
                try:
                    reply = web.post(
                        f"/auctions/{auction}/bids", json=body, headers={"Idempotency-Key": key}
                    )
                except httpx.TransportError:
                    status = 0
                else:
                    status = reply.status_code
                if status in (201, 409):
                    break
                assert status in (0, 429, 500, 502, 503, 504), reply.text
                told.retries += status != 429
                time.sleep(rng.uniform(0.2, 1))
            told.answers += 1
            answer = reply.json()
            if status == 201:
                told.accepted[answer["bid_id"]] = (auction, body["amount"])
                told.times.append(time.monotonic())
                lowest[auction] = body["amount"] + 100
            else:
                lowest[auction] = answer.get("minimum") or lowest[auction]
            time.sleep(rng.uniform(0, 0.3))


def main() -> None:
    parser = argparse.ArgumentParser(description="Kill the sequencer during live auctions.")
    parser.add_argument("--target", choices=["compose", "k8s"], default="compose")
    parser.add_argument("--api", default="http://localhost:8000")
    parser.add_argument("--seconds", type=int, default=60)
    parser.add_argument("--kills", type=int, default=4)
    parser.add_argument("--bidders", type=int, default=30)
    options = parser.parse_args()

    data = prepare(options.seconds / 60, options.bidders, auctions=5)
    auctions, stop, told = data["auctions"], threading.Event(), Told({}, [])
    with ThreadPoolExecutor(options.bidders) as pool:
        jobs = [
            pool.submit(bidder, number, options.api, token, auctions, stop, told)
            for number, token in enumerate(data["tokens"])
        ]
        started, pause = time.monotonic(), options.seconds / (options.kills + 1)
        for number in range(options.kills):
            time.sleep(max(0, started + pause * (number + 1) - time.monotonic()))
            print(f"{time.monotonic() - started:5.1f} s  killed {kill(options.target)}", flush=True)
        # Bid on until after the end, so that the last second is part of the test.
        time.sleep(max(0, started + options.seconds + 2 - time.monotonic()))
        stop.set()
        for job in jobs:
            job.result()

    # Also checks that sequences have no gap, amounts only rise, and each bid has one event.
    sales = check_sales(auctions, patience=120)
    with get_sessionmaker()() as session:
        rows = session.execute(
            select(Bid.id, Bid.auction_id, Bid.amount).where(Bid.auction_id.in_(auctions))
        )
        saved = {row.id: (row.auction_id, row.amount) for row in rows}
        holds = session.scalar(
            select(func.count()).select_from(EscrowHold).where(EscrowHold.auction_id.in_(auctions))
        )
        events = session.scalar(
            select(func.count(func.distinct(OutboxEvent.event_id))).where(
                OutboxEvent.key.in_([str(auction) for auction in auctions]),
                OutboxEvent.type == "BidPlaced",
            )
        )
    lost = told.accepted.keys() - saved.keys()
    unknown = saved.keys() - told.accepted.keys()
    different = [n for n in saved.keys() & told.accepted.keys() if saved[n] != told.accepted[n]]
    gaps = [b - a for a, b in zip(told.times, told.times[1:], strict=False)]
    result = {
        "kills": options.kills,
        "answers": told.answers,
        "sent_again": told.retries,
        "accepted": len(told.accepted),
        "saved": len(saved),
        "lost": len(lost),
        "saved_but_never_reported": len(unknown),
        "reported_wrongly": len(different),
        "longest_pause_seconds": round(max(gaps), 1),
        "sales_with_money_held_once": holds,
    }
    print(json.dumps(result, indent=2))
    assert not lost and not unknown and not different
    assert events == len(saved), "every bid has one event"
    assert holds == sales["auctions"] == len(auctions), "every winner paid once"
    print("OK: no bid was lost and none counted twice")


if __name__ == "__main__":
    main()
