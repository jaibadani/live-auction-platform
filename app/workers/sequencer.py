"""Handle the bids that arrive through Kafka. Run: python -m app.workers.sequencer

The topic is split by auction, so all bids on one auction come to one sequencer, in order.
Inside it, each auction has its own lane, so auctions that share a partition do not wait for
each other either.

If a sequencer dies, another one reads again from the last saved position. Bids that were
already handled are recognised by their key, and their stored reply is sent again. So no bid
is lost and none counts twice, whatever moment it dies at.
"""

import json
import logging
import threading
import time
from dataclasses import asdict

from confluent_kafka import Consumer, KafkaException, Message, TopicPartition
from opentelemetry.trace import SpanKind
from redis import RedisError

from app.api.errors import status_for
from app.domain.errors import DomainError
from app.domain.placement import BidCommand
from app.infra import health, kafka, telemetry
from app.infra.clock import utcnow
from app.infra.consumer import OUTAGES
from app.infra.lanes import Full
from app.infra.redis import get_redis
from app.services.bidding import get_strategy
from app.services.bidding.ingest import COMMANDS, create_lanes
from app.services.errors import ServiceError
from app.services.replies import Reply, error_body
from app.workers import runtime

GROUP = "sequencer"
# Saving takes a few milliseconds, during which no bid is read. After a crash, the bids since
# the last save are read again, and answered from their stored replies.
SAVE_SECONDS = 0.2
log = logging.getLogger(__name__)


class Progress:
    """Lanes finish out of order, so the position to save is the oldest unfinished message."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._open: dict[tuple[str, int], set[int]] = {}
        self._next: dict[tuple[str, int], int] = {}
        self._saved: dict[tuple[str, int], int] = {}

    def begin(self, partition: tuple[str, int], offset: int) -> None:
        with self._lock:
            self._open.setdefault(partition, set()).add(offset)
            self._next[partition] = offset + 1

    def done(self, partition: tuple[str, int], offset: int) -> None:
        with self._lock:
            self._open.get(partition, set()).discard(offset)

    def busy(self) -> bool:
        with self._lock:
            return any(self._open.values())

    def to_save(self) -> list[TopicPartition]:
        with self._lock:
            safe = {p: min(self._open[p], default=end) for p, end in self._next.items()}
            changed = {p: offset for p, offset in safe.items() if self._saved.get(p) != offset}
            self._saved.update(changed)
        return [TopicPartition(*partition, offset) for partition, offset in changed.items()]

    def forget(self) -> None:
        with self._lock:
            self._open, self._next, self._saved = {}, {}, {}


class Sequencer:
    def __init__(self) -> None:
        kafka.ensure_topics(COMMANDS)
        self._lanes = create_lanes()
        self._progress = Progress()
        self._failure: BaseException | None = None
        self._consumer = Consumer(
            kafka.config(
                group_id=kafka.name(GROUP),
                enable_auto_commit=False,
                auto_offset_reset="earliest",
                # A dead sequencer is replaced after this time.
                session_timeout_ms=6000,
                heartbeat_interval_ms=1500,
                fetch_wait_max_ms=10,
            )
        )
        self._consumer.subscribe([kafka.name(COMMANDS)], on_revoke=self._hand_over)

    def run(self, stop: threading.Event) -> None:
        next_save = 0.0
        try:
            while not stop.is_set():
                health.beat()
                for message in self._read():
                    if message.error():
                        log.warning("kafka: %s", message.error())
                    else:
                        self._accept(message)
                self._check()
                if time.monotonic() >= next_save:
                    self._save()
                    next_save = time.monotonic() + SAVE_SECONDS
        finally:
            self._lanes.close()
            if self._failure is None:
                self._save()
            self._consumer.close()

    def _read(self) -> list[Message]:
        """`consume` alone would wait for a full batch, so even a single bid would wait."""
        first = self._consumer.poll(0.05)
        return [first, *self._consumer.consume(99, 0)] if first else []

    def _accept(self, message: Message) -> None:
        partition, offset = (message.topic(), message.partition()), message.offset()
        self._progress.begin(partition, offset)

        def job() -> None:
            try:
                with telemetry.step("handle bid", kafka.headers(message), SpanKind.CONSUMER):
                    handle(message.value())
            except BaseException as exc:
                self._failure = exc  # not marked as done, so it is read again
                raise
            self._progress.done(partition, offset)

        while True:
            try:
                self._lanes.submit(message.key(), job)
                return
            except Full:
                # The bids wait in Kafka instead. The API limits how many it lets in.
                self._check()
                time.sleep(0.002)

    def _check(self) -> None:
        if self._failure:
            raise self._failure

    def _save(self) -> None:
        if offsets := self._progress.to_save():
            try:
                self._consumer.commit(offsets=offsets, asynchronous=False)
            except KafkaException as exc:
                log.warning("could not save the position: %s", exc)  # only costs repeats

    def _hand_over(self, *_) -> None:
        """Another sequencer takes over some partitions. Finish what was started first."""
        while self._progress.busy() and not self._failure:
            time.sleep(0.005)
        if self._failure is None:
            self._save()
        self._progress.forget()


def handle(raw: bytes) -> None:
    try:
        body = json.loads(raw)
        key, request_id, inbox = (body.pop(name) for name in ("key", "request_id", "reply_to"))
        expires_at = body.pop("expires_at")
        command = BidCommand(**body)
    except (ValueError, KeyError, TypeError):
        log.exception("skipped a message that is not a bid: %r", raw[:500])
        return
    if time.time() > expires_at:
        log.warning("dropped a bid that waited too long: %s", command)
        return  # whoever sent it was told long ago that there was no answer
    try:
        reply = get_strategy().execute(command, utcnow, key)
    except (ServiceError, DomainError) as exc:
        reply = Reply(status_for(exc), error_body(exc))
    except OUTAGES:
        raise  # stop, and handle this bid after the restart
    except Exception:
        # A bug. Nothing was saved, and one bad bid must not stop all the others.
        log.exception("could not handle %s", command)
        reply = Reply(500, {"error": "internal_error", "detail": "the bid was not saved"})
    try:
        get_redis().publish(inbox, json.dumps(asdict(reply) | {"request_id": request_id}))
    except RedisError as exc:
        log.warning("a reply was not sent: %s", exc)  # it is stored under its key


if __name__ == "__main__":
    Sequencer().run(runtime.start(GROUP))
