"""Retries, the dead-letter topic, and replaying it. Uses real Kafka topics."""

import json
import threading
import time
from uuid import uuid4

import pytest
from confluent_kafka import Producer
from sqlalchemy.exc import OperationalError

from app.infra import kafka
from app.infra.consumer import EventConsumer, replay_dead_letters
from tests.kafka_tools import eventually, read_all


@pytest.fixture
def topic():
    name = f"events-{uuid4().hex[:8]}"
    kafka.ensure_topics(name, partitions=1)
    return name


def publish(topic, *numbers, raw=None):
    producer = Producer(kafka.config())
    for n in numbers:
        event = {"event_id": str(uuid4()), "type": "T", "occurred_at": "", "data": {"n": n}}
        producer.produce(kafka.name(topic), json.dumps(event), "key", headers={"trace": "abc"})
    if raw is not None:
        producer.produce(kafka.name(topic), raw, "key")
    assert producer.flush(10) == 0


class Handler:
    """Fails for the numbers in `broken`, for the given number of times."""

    def __init__(self, broken=None, error=ValueError("broken")):
        self.broken, self.error = dict(broken or {}), error
        self.calls, self.done = [], []

    def __call__(self, event):
        n = event.data["n"]
        self.calls.append(n)
        if self.broken.get(n, 0) > 0:
            self.broken[n] -= 1
            raise self.error
        self.done.append(n)


def run_until(topic, handler, check, attempts=3):
    consumer = EventConsumer("group", topic, handler, attempts=attempts, pause=0.01)
    stop = threading.Event()
    thread = threading.Thread(target=consumer.run, args=(stop,))
    thread.start()
    try:
        eventually(check)
    finally:
        stop.set()
        thread.join(20)


def test_a_passing_problem_is_retried_and_order_is_kept(topic):
    handler = Handler(broken={2: 2})
    publish(topic, 1, 2, 3)
    run_until(topic, handler, lambda: len(handler.done) == 3)
    assert handler.calls == [1, 2, 2, 2, 3]
    assert read_all(kafka.dead_letter(topic, "group")) == []


def test_after_the_last_attempt_the_event_is_a_dead_letter(topic):
    handler = Handler(broken={2: 99})
    publish(topic, 1, 2, 3)
    run_until(topic, handler, lambda: handler.done == [1, 3])
    assert handler.calls == [1, 2, 2, 2, 3]
    [letter] = read_all(kafka.dead_letter(topic, "group"))
    assert letter["data"] == {"n": 2}
    assert letter["key"] == b"key"
    assert letter["headers"]["trace"] == "abc"
    assert letter["headers"]["dlq.attempts"] == "3"
    assert "broken" in letter["headers"]["dlq.error"]

    # A new consumer does not see the dead event again.
    publish(topic, 4)
    run_until(topic, handler, lambda: 4 in handler.done)
    assert handler.calls == [1, 2, 2, 2, 3, 4]


def test_garbage_is_a_dead_letter_at_once(topic):
    handler = Handler()
    publish(topic, raw=b"{not json")
    publish(topic, 1)
    run_until(topic, handler, lambda: handler.done == [1])
    assert handler.calls == [1]


def test_an_outage_stops_the_consumer_and_buries_nothing(topic):
    handler = Handler(broken={1: 3}, error=OperationalError("", {}, Exception("db is down")))
    publish(topic, 1, 2)
    consumer = EventConsumer("group", topic, handler, attempts=3, pause=0.01)
    with pytest.raises(OperationalError):
        consumer.run(threading.Event())
    assert read_all(kafka.dead_letter(topic, "group")) == []
    # After a restart, the same event comes first.
    run_until(topic, handler, lambda: handler.done == [1, 2])


def test_replaying_dead_letters(topic):
    handler = Handler(broken={1: 99, 2: 99})
    publish(topic, 1, 2, 3)
    run_until(topic, handler, lambda: handler.done == [3])
    handler.broken = {2: 1}  # the first problem is fixed, the second is not
    with pytest.raises(ValueError):
        replay_dead_letters("group", topic, handler)
    assert handler.done == [3, 1]
    assert replay_dead_letters("group", topic, handler) == 1
    assert handler.done == [3, 1, 2]
    assert replay_dead_letters("group", topic, handler) == 0


def test_consumers_that_join_and_leave_under_load():
    """Autoscaling does this all the time. Saving a position can fail meanwhile, which must not
    end the consumer: it goes on, and at worst an event is handled twice."""
    topic = f"events-{uuid4().hex[:8]}"
    kafka.ensure_topics(topic)
    seen, failures, running = [], [], []

    def handle(event):
        time.sleep(0.01)
        seen.append(event.data["n"])

    def consume(consumer, stop):
        try:
            consumer.run(stop)
        except Exception as exc:
            failures.append(exc)

    def join():
        stop = threading.Event()
        consumer = EventConsumer("scaling", topic, handle)
        thread = threading.Thread(target=consume, args=(consumer, stop))
        thread.start()
        running.append((stop, thread))

    producer = Producer(kafka.config())
    join()
    for n in range(3000):
        event = {"event_id": str(n), "type": "T", "occurred_at": "", "data": {"n": n}}
        producer.produce(kafka.name(topic), json.dumps(event), str(n % 60))
    producer.flush(10)
    for n in range(8):
        time.sleep(0.4)
        join()
        if n > 4:
            running[n - 5][0].set()
    eventually(lambda: failures or len(set(seen)) == 3000, 50)
    for stop, _ in running:
        stop.set()
    for _, thread in running:
        thread.join(20)
    assert not failures
    assert set(seen) == set(range(3000))
