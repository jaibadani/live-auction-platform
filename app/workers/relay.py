"""Publish outbox events to Kafka, each exactly once. Run: python -m app.workers.relay

A relay that publishes and then marks the rows as published can die between the two steps and
publish the same events again after a restart. This relay stores its progress in Kafka, in the
same Kafka transaction as the events:

1. Claim: give the oldest unpublished rows a new batch number, and commit that in Postgres.
2. Publish: in one Kafka transaction, send the events and commit the batch number as the
   consumer offset of a group that nobody uses for reading.
3. Mark: set published_at in Postgres.

After a restart, a claimed batch without published_at is in doubt. The offset in Kafka settles
it: if it has reached the batch number, the batch was published, and otherwise it was not.
Batches are handled one at a time, so at most one is in doubt.

"Exactly once" is what a consumer sees that reads with isolation.level=read_committed. A
publish that was aborted leaves records in the log, and Kafka hides them from such a consumer.
"""

import logging
import threading
import time
from collections.abc import Callable
from datetime import timedelta

from confluent_kafka import Consumer, KafkaException, Producer, TopicPartition
from opentelemetry.trace import SpanKind
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import Session, sessionmaker

from app.domain.events import AUCTION_EVENTS, CATALOG_EVENTS
from app.infra import health, kafka, metrics, telemetry
from app.infra.clock import utcnow
from app.infra.db import get_engine, get_sessionmaker
from app.infra.models import OutboxEvent, outbox_batch
from app.workers import runtime

log = logging.getLogger(__name__)

_NAME = "outbox-relay"
_CHECKPOINT = "outbox-relay-checkpoint"  # an empty topic that the offset refers to
_LOCK_ID = 0x0A0C_71D0  # any fixed number; it names the advisory lock


class OutboxRelay:
    """Only one may run at a time. A newer instance fences an older one through Kafka: the
    old one's next transaction fails."""

    def __init__(self, sessions: sessionmaker[Session], batch_size: int = 500) -> None:
        self._sessions = sessions
        self._batch_size = batch_size
        kafka.ensure_topics(_CHECKPOINT, partitions=1)
        self._checkpoint = kafka.name(_CHECKPOINT)
        self._offsets = Consumer(
            kafka.config(
                group_id=kafka.name(_NAME),
                enable_auto_commit=False,
                isolation_level="read_committed",
            )
        )
        self._producer = Producer(
            kafka.config(
                transactional_id=kafka.name(_NAME),
                enable_idempotence=True,
                compression_type="lz4",
                linger_ms=0,
            )
        )
        # Aborts a transaction that a previous instance left open, and fences that instance.
        self._producer.init_transactions(30)
        self._recover()

    def run_once(self) -> int:
        """Publish one batch. Returns the number of events."""
        with self._sessions() as session:
            batch = session.scalar(select(outbox_batch.next_value()))
            oldest = (
                select(OutboxEvent.id)
                .where(OutboxEvent.published_at.is_(None))
                .order_by(OutboxEvent.id)
                .limit(self._batch_size)
            )
            claimed = session.execute(
                update(OutboxEvent).where(OutboxEvent.id.in_(oldest)).values(batch_id=batch)
            ).rowcount
            session.commit()
        if claimed:
            self._publish(batch)
            self._mark(batch)
            metrics.PUBLISHED.inc(claimed)
        return claimed

    def has_work(self) -> bool:
        query = select(OutboxEvent.id).where(OutboxEvent.published_at.is_(None)).limit(1)
        with self._sessions() as session:
            return session.scalar(query) is not None

    def purge(self, older_than: timedelta) -> int:
        """Delete events that were published long ago."""
        with self._sessions() as session:
            deleted = session.execute(
                delete(OutboxEvent).where(OutboxEvent.published_at < func.now() - older_than)
            ).rowcount
            session.commit()
        return deleted

    def close(self) -> None:
        self._offsets.close()

    def _recover(self) -> None:
        with self._sessions() as session:
            batch = session.scalar(
                select(func.max(OutboxEvent.batch_id)).where(OutboxEvent.published_at.is_(None))
            )
        if batch is None:
            return
        [progress] = self._offsets.committed([TopicPartition(self._checkpoint, 0)], timeout=30)
        if progress.offset >= batch:
            log.info("batch %s was published before the restart", batch)
        else:
            log.info("batch %s was not published before the restart; publishing it", batch)
            self._publish(batch)
        self._mark(batch)

    def _publish(self, batch: int) -> None:
        with self._sessions() as session:
            events = session.scalars(
                select(OutboxEvent).where(OutboxEvent.batch_id == batch).order_by(OutboxEvent.id)
            ).all()
        self._producer.begin_transaction()
        try:
            for event in events:
                self._send(event)
            self._producer.send_offsets_to_transaction(
                [TopicPartition(self._checkpoint, 0, batch)],
                self._offsets.consumer_group_metadata(),
                30,
            )
            self._commit()
        except KafkaException as exc:
            if exc.args[0].txn_requires_abort():
                self._producer.abort_transaction(30)
            # The process ends here. The next start finds out what happened to the batch.
            raise

    def _send(self, event: OutboxEvent) -> None:
        parent = {"traceparent": event.trace} if event.trace else {}
        with telemetry.step(f"publish {event.type}", parent, SpanKind.PRODUCER):
            self._produce(event, telemetry.current())

    def _produce(self, event: OutboxEvent, trace: dict[str, str]) -> None:
        value = kafka.encode(
            {
                "event_id": str(event.event_id),
                "type": event.type,
                "occurred_at": event.created_at.isoformat(),
                "data": event.payload,
            }
        )
        topic, headers = kafka.name(event.topic), {"type": event.type} | trace
        while True:
            try:
                self._producer.produce(topic, value, event.key, headers=headers)
                break
            except BufferError:
                self._producer.poll(0.1)  # the local queue is full; let it drain
        self._producer.poll(0)

    def _commit(self) -> None:
        for _ in range(5):
            try:
                self._producer.commit_transaction(30)
                return
            except KafkaException as exc:
                # Retriable: repeating the call is safe and does not publish twice.
                if not exc.args[0].retriable():
                    raise
        self._producer.commit_transaction(30)

    def _mark(self, batch: int) -> None:
        with self._sessions() as session:
            session.execute(
                update(OutboxEvent)
                .where(OutboxEvent.batch_id == batch)
                .values(published_at=func.now())
            )
            session.commit()


def waiting(session: Session) -> int:
    return session.scalar(select(func.count()).where(OutboxEvent.published_at.is_(None)))


def oldest_seconds(session: Session) -> float:
    waiting = OutboxEvent.published_at.is_(None)
    oldest = session.scalar(
        select(OutboxEvent.created_at).where(waiting).order_by(OutboxEvent.id).limit(1)
    )
    return max(0.0, (utcnow() - oldest).total_seconds()) if oldest else 0.0


def _measure(query: Callable[[Session], float]) -> float:
    with get_sessionmaker()() as session:
        return query(session)


def run(stop: threading.Event, poll_seconds: float = 0.05) -> None:
    kafka.ensure_topics(AUCTION_EVENTS, CATALOG_EVENTS)
    # The standby measures too, so the backlog stays visible when the active relay hangs.
    metrics.measure(metrics.OUTBOX_WAITING, lambda: _measure(waiting))
    metrics.measure(metrics.OUTBOX_AGE, lambda: _measure(oldest_seconds))
    # A standby waits here until the active relay's connection ends.
    with get_engine().connect() as connection:
        locked = text("SELECT pg_try_advisory_lock(:id)")
        while not connection.scalar(locked, {"id": _LOCK_ID}):
            connection.rollback()
            health.beat()
            if stop.wait(1):
                return
        connection.commit()  # the lock belongs to the connection, not to the transaction
        relay = OutboxRelay(get_sessionmaker())
        log.info("ready")
        next_purge = time.monotonic()
        while not stop.is_set():
            health.beat()
            if not relay.has_work() or not relay.run_once():
                stop.wait(poll_seconds)
            if time.monotonic() >= next_purge:
                relay.purge(timedelta(days=7))
                next_purge = time.monotonic() + 3600
        relay.close()


if __name__ == "__main__":
    run(runtime.start("relay"))
