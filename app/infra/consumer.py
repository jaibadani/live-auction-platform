"""Read events from Kafka, with retries and a dead-letter topic.

Delivery is at least once: a crash between handling an event and committing its offset
repeats the event. Handlers must therefore be idempotent.

A failing event is retried in place, with growing pauses, so later events of the same key
cannot overtake it. After the last attempt it goes to the dead-letter topic and the
partition moves on.
"""

import json
import logging
import threading
from collections.abc import Callable
from dataclasses import dataclass

from confluent_kafka import Consumer, KafkaError, KafkaException, Message, Producer
from opentelemetry.trace import SpanKind
from sqlalchemy.exc import InterfaceError, OperationalError

from app.infra import health, kafka, metrics, telemetry

log = logging.getLogger(__name__)

# Not the fault of the event. Dead-lettering everything during an outage would only turn one
# problem into two, so the worker stops instead and starts again from the last offset.
OUTAGES = (OperationalError, InterfaceError)
_MOVING = {
    KafkaError.REBALANCE_IN_PROGRESS,
    KafkaError.ILLEGAL_GENERATION,
    KafkaError.UNKNOWN_MEMBER_ID,
}


@dataclass(frozen=True, slots=True)
class Received:
    event_id: str
    type: str
    occurred_at: str
    data: dict


Handler = Callable[[Received], None]


class EventConsumer:
    def __init__(
        self,
        group: str,
        topic: str,
        handle: Handler,
        *,
        attempts: int = 5,
        pause: float = 0.2,
        outages: tuple[type[Exception], ...] = OUTAGES,
    ) -> None:
        self._group, self._topic, self._handle = group, topic, handle
        self._attempts, self._pause, self._outages = attempts, pause, outages
        self._dead_letters = kafka.dead_letter(topic, group)
        kafka.ensure_topics(topic)
        kafka.ensure_topics(self._dead_letters, partitions=1)
        self._consumer = _consumer(group)
        self._consumer.subscribe([kafka.name(topic)])
        self._producer = Producer(kafka.config(enable_idempotence=True, acks="all"))

    def run(self, stop: threading.Event) -> None:
        try:
            while not stop.is_set():
                health.beat("consumer")
                self.poll(stop, 0.5)
        finally:
            self._consumer.close()

    def poll(self, stop: threading.Event, timeout: float) -> bool:
        """Handle at most one event. Returns whether there was one."""
        message = self._consumer.poll(timeout)
        if message is None:
            return False
        if message.error():
            if message.error().fatal():
                raise KafkaException(message.error())
            log.warning("kafka: %s", message.error())
            return False
        if self._process(message, stop):
            self._save(message)
        return True

    def _save(self, message: Message) -> None:
        try:
            self._consumer.commit(message, asynchronous=False)
        except KafkaException as exc:
            if exc.args[0].code() not in _MOVING:
                raise
            # Another consumer joined or left, and the partitions are being shared out again.
            # The next saved position covers this one too. If the partition is gone, its new
            # owner handles this event once more.
            log.info("position not saved: %s", exc)

    def _process(self, message: Message, stop: threading.Event) -> bool:
        """Returns False if we were told to stop first. The event is then read again later."""
        try:
            event = decode(message)
        except (ValueError, KeyError, TypeError) as exc:
            self._bury(message, exc, attempts=1)  # reading it again would not change it
            return True
        for attempt in range(1, self._attempts + 1):
            try:
                with telemetry.step(
                    f"{self._group} {event.type}", kafka.headers(message), SpanKind.CONSUMER
                ):
                    self._handle(event)
                self._count("handled")
                return True
            except Exception as exc:
                log.warning("%s %s, attempt %s: %r", event.type, event.event_id, attempt, exc)
                if attempt == self._attempts:
                    if isinstance(exc, self._outages):
                        raise
                    self._bury(message, exc, attempt)
                    return True
                self._count("retried")
            if stop.wait(self._pause * 2 ** (attempt - 1)):
                return False
        raise AssertionError("unreachable")

    def _count(self, outcome: str) -> None:
        metrics.EVENTS.labels(self._group, outcome).inc()

    def _bury(self, message: Message, exc: Exception, attempts: int) -> None:
        reason = {
            "dlq.error": repr(exc)[:1000],
            "dlq.attempts": str(attempts),
            "dlq.source": f"{message.topic()}/{message.partition()}/{message.offset()}",
        }
        headers = kafka.headers(message) | reason
        self._producer.produce(
            kafka.name(self._dead_letters), message.value(), message.key(), headers=headers
        )
        # The offset may only be committed once the copy is safe.
        if self._producer.flush(30):
            raise RuntimeError("could not write to the dead-letter topic")
        self._count("dead_lettered")
        log.error("moved %s to %s", reason["dlq.source"], self._dead_letters)


def replay_dead_letters(group: str, topic: str, handle: Handler) -> int:
    """Handle the dead letters of one group again, after the cause was fixed.

    Stops at the first failure. The next replay starts at that event.
    """
    source = kafka.dead_letter(topic, group)
    kafka.ensure_topics(source, partitions=1)
    consumer = _consumer(f"{group}.replay", enable_partition_eof=True)
    consumer.subscribe([kafka.name(source)])
    done = 0
    try:
        while (message := consumer.poll(30)) and not message.error():
            handle(decode(message))
            consumer.commit(message, asynchronous=False)
            done += 1
        return done
    finally:
        consumer.close()


def decode(message: Message) -> Received:
    body = json.loads(message.value())
    return Received(body["event_id"], body["type"], body["occurred_at"], body["data"])


def _consumer(group: str, **extra) -> Consumer:
    return Consumer(
        kafka.config(
            group_id=kafka.name(group),
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            isolation_level="read_committed",
            partition_assignment_strategy="cooperative-sticky",
            **extra,
        )
    )
