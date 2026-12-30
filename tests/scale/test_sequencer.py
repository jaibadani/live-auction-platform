"""Bids through Kafka: the same answers as before, and nothing lost when a sequencer dies."""

import json
import random
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import select

from app.infra.models import Bid, Role
from app.workers.sequencer import Progress, handle
from load.server import serve
from tests.kafka_tools import eventually, start_worker

KAFKA = {"INGEST_MODE": "kafka", "INGEST_REPLY_SECONDS": "15"}


@pytest.fixture(autouse=True)
def own_topic(monkeypatch):
    """Bids that one test leaves in the topic must not reach the next test."""
    monkeypatch.setenv("KAFKA_PREFIX", f"test-{uuid4().hex[:8]}-")


@pytest.fixture
def auction(make_auction):
    # The sequencer uses the real clock.
    return make_auction(end_time=(datetime.now(UTC) + timedelta(hours=1)).isoformat())


@pytest.fixture
def sequencer(db, redis):
    process = start_worker("sequencer")
    yield process
    process.terminate()
    assert process.wait(15) == 0


def bid(base, actor, auction, amount, key=None):
    headers = actor.headers | ({"Idempotency-Key": key} if key else {})
    path = f"{base}/auctions/{auction}/bids"
    return httpx.post(path, json={"amount": amount}, headers=headers, timeout=30)


def test_same_answers_as_without_kafka(sequencer, auction, make_actor):
    alice, bob = make_actor(Role.BUYER), make_actor(Role.BUYER)
    with serve(8121, **KAFKA) as base:
        won = bid(base, alice, auction, 1000, "k1")
        assert (won.status_code, won.json()["sequence"]) == (201, 1)
        again = bid(base, alice, auction, 1000, "k1")
        assert again.json() == won.json()
        assert again.headers["idempotent-replayed"] == "true"
        assert bid(base, alice, auction, 9000, "k1").json()["error"] == "idempotency_key_reused"
        low = bid(base, bob, auction, 1001)
        assert (low.status_code, low.json()["error"]) == (409, "bid_too_low")
        assert bid(base, bob, 999, 1000).status_code == 404
        path = f"{base}/auctions/{auction}/proxy-bid"
        reply = httpx.put(path, json={"max_amount": 5000}, headers=bob.headers, timeout=30)
        assert (reply.status_code, reply.json()["leading"]) == (200, True)


def test_no_answer_in_time_then_ask_again(db, redis, auction, buyer):
    with serve(8122, **KAFKA | {"INGEST_REPLY_SECONDS": "3"}) as base:
        late = bid(base, buyer, auction, 1000)  # nobody handles it yet
        assert (late.status_code, late.json()["error"]) == (504, "outcome_unknown")
        process = start_worker("sequencer")
        try:
            # The bid that got no answer is still handled, and only once.
            eventually(lambda: db.rollback() or db.scalars(select(Bid)).all(), timeout=40)
            reply = bid(base, buyer, auction, 1000, late.json()["idempotency_key"])
            assert reply.status_code == 201
            assert reply.headers["idempotent-replayed"] == "true"
        finally:
            process.terminate()
            process.wait(15)
    db.rollback()
    assert len(db.scalars(select(Bid)).all()) == 1


def test_backpressure_while_the_sequencer_is_down(db, redis, auction, make_actor):
    bidders = [make_actor(Role.BUYER) for _ in range(12)]
    env = KAFKA | {"INGEST_CAPACITY": "4", "INGEST_REPLY_SECONDS": "3"}
    with serve(8123, **env) as base, ThreadPoolExecutor(12) as pool:
        replies = pool.map(lambda n: bid(base, bidders[n], auction, 1000 + 100 * n), range(12))
        statuses = Counter(reply.status_code for reply in replies)
    assert statuses == {503: 8, 504: 4}


def test_kill_the_sequencer_during_a_flood(db, redis, make_auction, make_actor):
    """Two sequencers; one after the other is killed. Clients retry with the same key."""
    end = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    auctions = [make_auction(end_time=end) for _ in range(6)]
    bidders = [make_actor(Role.BUYER) for _ in range(12)]
    workers = [start_worker("sequencer") for _ in range(2)]
    finished, acknowledged = threading.Event(), {}

    def client(number):
        rng = random.Random(number)
        for n in range(15):
            auction, amount = auctions[rng.randrange(6)], 1000 + 100 * (n * 12 + number)
            key = f"{number}-{n}"
            while True:
                reply = bid(base, bidders[number], auction, amount, key)
                if reply.status_code < 500:
                    break
            if reply.status_code == 201:
                acknowledged[reply.json()["bid_id"]] = (auction, bidders[number].id, amount)

    def killer():
        for n in range(3):
            if finished.wait(1.0):
                return
            workers[n % 2].kill()
            workers[n % 2].wait()
            workers[n % 2] = start_worker("sequencer")

    # Each kill costs up to 6 seconds, until Kafka notices and moves the partitions.
    with serve(8124, **KAFKA | {"INGEST_REPLY_SECONDS": "4"}) as base:
        chaos = threading.Thread(target=killer)
        chaos.start()
        with ThreadPoolExecutor(12) as pool:
            list(pool.map(client, range(12)))
        finished.set()
        chaos.join()
    for worker in workers:
        worker.terminate()
    [worker.wait(15) for worker in workers]

    db.rollback()
    saved = {row.id: (row.auction_id, row.bidder_id, row.amount) for row in db.scalars(select(Bid))}
    assert saved == acknowledged, "every accepted bid was reported, and every report is true"
    for auction in auctions:
        rows = db.scalars(select(Bid).where(Bid.auction_id == auction).order_by(Bid.sequence))
        rows = rows.all()
        assert [row.sequence for row in rows] == list(range(1, len(rows) + 1))
        assert [row.amount for row in rows] == sorted({row.amount for row in rows})


def test_garbage_is_skipped(db):
    handle(b"not json")
    handle(b'{"key": 1}')


def test_an_old_bid_is_dropped(db, auction, buyer):
    def send(expires_at):
        command = {"auction_id": auction, "bidder_id": buyer.id, "amount": 1000}
        extra = {"key": "k", "request_id": "r", "reply_to": "nobody", "expires_at": expires_at}
        handle(json.dumps(command | extra).encode())
        db.rollback()
        return len(db.scalars(select(Bid)).all())

    assert send(time.time() - 1) == 0
    assert send(time.time() + 1) == 1


def test_progress_never_passes_an_unfinished_message():
    progress, p = Progress(), ("t", 0)
    for offset in (5, 6, 7):
        progress.begin(p, offset)
    progress.done(p, 6)
    progress.done(p, 7)
    assert [(t.partition, t.offset) for t in progress.to_save()] == [(0, 5)]
    assert progress.busy()
    progress.done(p, 5)
    assert [t.offset for t in progress.to_save()] == [8]
    assert progress.to_save() == []
    assert not progress.busy()
