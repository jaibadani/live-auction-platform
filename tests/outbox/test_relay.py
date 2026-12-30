"""Exactly-once publishing, also when the relay is killed at the worst moments."""

import random
import time
from collections import Counter

import pytest
from confluent_kafka import KafkaException
from sqlalchemy import func, select

from app.domain.events import AUCTION_EVENTS, Event
from app.infra import kafka
from app.infra.db import get_sessionmaker
from app.infra.models import OutboxEvent
from app.services import outbox
from app.workers.relay import OutboxRelay
from tests.conftest import NOW
from tests.kafka_tools import eventually, read_all, start_worker


@pytest.fixture
def topic(db, monkeypatch):
    """A topic of its own for each test."""
    name = f"{AUCTION_EVENTS}-{random.randrange(10**9)}"
    kafka.ensure_topics(name, partitions=3)
    return name


def add_events(db, topic, count, start=0):
    for n in range(start, start + count):
        outbox.add(db, Event("Test", topic, str(n % 7), {"n": n}, NOW))
    db.commit()


def unpublished(db):
    db.rollback()
    query = select(func.count()).select_from(OutboxEvent).where(OutboxEvent.published_at.is_(None))
    return db.scalar(query)


def check_exactly_once(topic, count):
    messages = read_all(topic)
    seen = Counter(message["data"]["n"] for message in messages)
    assert sorted(seen) == list(range(count)), "nothing lost"
    assert set(seen.values()) == {1}, "nothing twice"
    by_key = {}
    for message in messages:
        by_key.setdefault(message["key"], []).append(message["data"]["n"])
    assert all(numbers == sorted(numbers) for numbers in by_key.values()), "in order per key"


def test_publishes_in_order(db, topic):
    add_events(db, topic, 50)
    relay = OutboxRelay(get_sessionmaker(), batch_size=20)
    assert [relay.run_once() for _ in range(4)] == [20, 20, 10, 0]
    assert unpublished(db) == 0
    check_exactly_once(topic, 50)


class Crash(Exception):
    pass


@pytest.mark.parametrize("moment", ["before publish", "before commit", "after commit"])
def test_crash_at_each_step(db, topic, monkeypatch, moment):
    add_events(db, topic, 30)
    relay = OutboxRelay(get_sessionmaker(), batch_size=20)

    def crash(*_):
        raise Crash

    step = {"before publish": "_publish", "before commit": "_commit", "after commit": "_mark"}
    monkeypatch.setattr(relay, step[moment], crash)
    with pytest.raises(Crash):
        relay.run_once()
    assert unpublished(db) == 30

    restarted = OutboxRelay(get_sessionmaker(), batch_size=20)
    while restarted.run_once():
        pass
    check_exactly_once(topic, 30)


def test_an_old_relay_cannot_publish_after_a_new_one_started(db, topic):
    old = OutboxRelay(get_sessionmaker())
    new = OutboxRelay(get_sessionmaker())
    add_events(db, topic, 10)
    with pytest.raises(KafkaException):
        old.run_once()
    # The old relay claimed the rows and failed. The next start takes care of them.
    del new
    restarted = OutboxRelay(get_sessionmaker())
    restarted.run_once()
    check_exactly_once(topic, 10)


def test_kill_and_restart_while_events_arrive(db, topic):
    """Kill the real process again and again while new events are being written."""
    total, written, kills = 6000, 0, 0
    process = start_worker("relay")
    try:
        while written < total:
            for _ in range(random.randint(1, 6)):
                if written < total:
                    add_events(db, topic, 100, start=written)
                    written += 100
            time.sleep(random.uniform(0, 0.1))
            if kills < 5 and unpublished(db) < written:  # it has published something
                process.kill()
                process.wait()
                kills += 1
                process = start_worker("relay")
                before = unpublished(db)
                if before:
                    eventually(lambda before=before: unpublished(db) < before)
        eventually(lambda: unpublished(db) == 0, timeout=40)
    finally:
        process.terminate()
        process.wait(10)
    assert kills == 5
    check_exactly_once(topic, total)
