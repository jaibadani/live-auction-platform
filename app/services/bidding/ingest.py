"""The way from an HTTP request to a strategy, with a limit on how many bids may wait.

`DirectIngest` handles bids in this process, in one lane per auction.

`KafkaIngest` puts them on a topic, keyed by auction, and a separate sequencer handles them.
Bids that were accepted into the topic survive a crash of the API or of the sequencer, and
the two can be scaled apart. It costs a few milliseconds more for each bid.
"""

import asyncio
import contextvars
import json
import logging
import time
from collections import Counter
from dataclasses import asdict
from typing import Protocol
from uuid import uuid4

from confluent_kafka import Producer
from opentelemetry.trace import SpanKind
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.domain.placement import BidCommand
from app.infra import kafka, telemetry
from app.infra.clock import Clock
from app.infra.lanes import Full, Lanes
from app.infra.settings import get_settings
from app.services.bidding.errors import OutcomeUnknown, Overloaded
from app.services.bidding.strategy import get_strategy
from app.services.replies import Reply

log = logging.getLogger(__name__)

COMMANDS = "bid-commands"
# A bid that waited longer than this is dropped. After an outage, nobody wants a bid to count
# that they sent long ago and have given up on.
MAX_AGE_SECONDS = 30


class Ingest(Protocol):
    async def submit(self, command: BidCommand, clock: Clock, key: str | None) -> Reply:
        """Raises Overloaded at once if too many bids are waiting."""
        ...

    async def close(self) -> None: ...


def create_ingest() -> Ingest:
    settings = get_settings()
    if settings.ingest_mode == "kafka":
        return KafkaIngest(
            settings.redis_url,
            capacity=settings.ingest_capacity,
            auction_capacity=settings.ingest_auction_capacity,
            timeout=settings.ingest_reply_seconds,
        )
    return DirectIngest(create_lanes())


def create_lanes() -> Lanes:
    settings = get_settings()
    return Lanes(
        settings.ingest_workers,
        settings.ingest_capacity,
        settings.ingest_auction_capacity,
        get_strategy().width,
    )


class DirectIngest:
    def __init__(self, lanes: Lanes) -> None:
        self._lanes = lanes

    async def submit(self, command: BidCommand, clock: Clock, key: str | None) -> Reply:
        def run() -> Reply:
            with telemetry.span("handle bid", auction_id=command.auction_id):
                return get_strategy().execute(command, clock, key)

        context = contextvars.copy_context()  # so that the lane goes on with this trace
        try:
            future = self._lanes.submit(command.auction_id, lambda: context.run(run))
        except Full as exc:
            raise Overloaded from exc
        return await asyncio.wrap_future(future)

    async def close(self) -> None:
        await asyncio.to_thread(self._lanes.close)


class KafkaIngest:
    """The answer comes back through Redis. If it gets lost, nothing else is: the reply is
    also stored under the Idempotency-Key, and the client can ask again with the same key."""

    def __init__(
        self, redis_url: str, *, capacity: int, auction_capacity: int, timeout: float
    ) -> None:
        self._capacity, self._auction_capacity = capacity, auction_capacity
        self._timeout = timeout
        self._inbox = f"bid-replies:{uuid4().hex}"
        self._waiting: dict[str, asyncio.Future[Reply]] = {}
        self._per_auction: Counter[int] = Counter()
        self._redis = Redis.from_url(redis_url, decode_responses=True)
        self._pubsub = self._redis.pubsub(ignore_subscribe_messages=True)
        self._listener: asyncio.Task | None = None
        self._start = asyncio.Lock()
        self._producer = Producer(
            kafka.config(
                enable_idempotence=True,
                acks="all",
                linger_ms=1,
                # A bid that cannot be sent now must not turn up minutes later.
                message_timeout_ms=int(timeout * 1000 * 0.6),
            )
        )

    async def submit(self, command: BidCommand, clock: Clock, key: str | None) -> Reply:
        await self._listen()
        if (
            len(self._waiting) >= self._capacity
            or self._per_auction[command.auction_id] >= self._auction_capacity
        ):
            raise Overloaded
        # Kafka may deliver a command twice, so every command needs a key.
        key = key or f"auto-{uuid4().hex}"
        request_id = uuid4().hex
        message = asdict(command) | {
            "key": key,
            "request_id": request_id,
            "reply_to": self._inbox,
            "expires_at": time.time() + MAX_AGE_SECONDS,
        }
        answer = asyncio.get_running_loop().create_future()
        self._waiting[request_id] = answer
        self._per_auction[command.auction_id] += 1
        try:
            try:
                with telemetry.span("send bid", kind=SpanKind.PRODUCER):
                    self._producer.produce(
                        kafka.name(COMMANDS),
                        kafka.encode(message),
                        str(command.auction_id),
                        headers=telemetry.current(),
                    )
                self._producer.poll(0)
            except BufferError as exc:
                raise Overloaded from exc
            return await asyncio.wait_for(answer, self._timeout)
        except TimeoutError as exc:
            raise OutcomeUnknown(key) from exc
        finally:
            del self._waiting[request_id]
            self._per_auction[command.auction_id] -= 1
            if not self._per_auction[command.auction_id]:
                del self._per_auction[command.auction_id]

    async def close(self) -> None:
        if self._listener:
            self._listener.cancel()
            await asyncio.gather(self._listener, return_exceptions=True)
        await self._pubsub.aclose()
        await self._redis.aclose()
        await asyncio.to_thread(self._producer.flush, 5)

    async def _listen(self) -> None:
        """Listen for answers before the first bid is sent."""
        async with self._start:
            if self._listener is None:
                await asyncio.to_thread(kafka.ensure_topics, COMMANDS)
                await self._pubsub.subscribe(self._inbox)
                self._listener = asyncio.create_task(self._read())

    async def _read(self) -> None:
        while True:
            try:
                message = await self._pubsub.get_message(timeout=1)
            except (RedisError, OSError) as exc:
                log.warning("replies interrupted: %s", exc)
                await asyncio.sleep(0.2)
                continue
            if message is None or message["type"] != "message":
                continue
            body = json.loads(message["data"])
            answer = self._waiting.get(body.pop("request_id"))
            if answer and not answer.done():
                answer.set_result(Reply(**body))
