"""Connects the watchers of this process to the updates in Redis.

Every API process subscribes to the auctions that its own watchers look at. A bid that is
handled by any process therefore reaches the watchers of all of them.

A watcher has no queue. It waits until its auction has a newer version than the one it was
sent, and then gets the newest. Memory stays flat however slow a watcher is.
"""

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.infra import metrics
from app.services import live

log = logging.getLogger(__name__)

Load = Callable[[int], Awaitable[live.LiveUpdate | None]]


@dataclass
class Room:
    """All watchers of one auction in this process."""

    auction_id: int
    version: int = -1
    text: str = ""
    sent_at: float = 0
    watchers: int = 0
    ready: asyncio.Future | None = None
    changed: asyncio.Event = field(default_factory=asyncio.Event)

    def show(self, version: int, text: str, sent_at: float) -> None:
        if version <= self.version:
            return  # late or repeated
        self.version, self.text, self.sent_at = version, text, sent_at
        # Wake everybody who waits now. Whoever comes later waits for the next change.
        self.changed.set()
        self.changed = asyncio.Event()


class Hub:
    def __init__(self, redis_url: str, load: Load, resync_seconds: float = 10) -> None:
        self._redis = Redis.from_url(redis_url, decode_responses=True)
        self._pubsub = self._redis.pubsub(ignore_subscribe_messages=True)
        self._load = load
        self._resync_seconds = resync_seconds
        self._rooms: dict[int, Room] = {}
        self._tasks: list[asyncio.Task] = []
        self._closing: set[asyncio.Task] = set()
        self.watchers = 0

    async def join(self, auction_id: int) -> Room | None:
        """Returns None if there is no such auction. Call `leave` for every room you get."""
        if not self._tasks:
            self._tasks = [asyncio.create_task(job()) for job in (self._listen, self._resync)]
        room = self._rooms.get(auction_id)
        if room is None:
            room = self._rooms[auction_id] = Room(auction_id)
            room.ready = asyncio.ensure_future(self._open(room))
        room.watchers += 1
        self.watchers += 1
        metrics.WATCHERS.inc()
        try:
            # A thousand watchers who arrive together share one query.
            await asyncio.shield(room.ready)
        except BaseException:
            self.leave(room)
            raise
        if room.version < 0:
            self.leave(room)
            return None
        return room

    def leave(self, room: Room) -> None:
        """Not a coroutine: it must also work while the caller is being cancelled."""
        room.watchers -= 1
        self.watchers -= 1
        metrics.WATCHERS.dec()
        if room.watchers == 0 and self._rooms.get(room.auction_id) is room:
            del self._rooms[room.auction_id]
            task = asyncio.create_task(self._unsubscribe(room.auction_id))
            self._closing.add(task)  # asyncio itself keeps only a weak reference
            task.add_done_callback(self._closing.discard)

    async def _unsubscribe(self, auction_id: int) -> None:
        if auction_id in self._rooms:
            return  # somebody came back in the meantime
        try:
            await self._pubsub.unsubscribe(live.channel(auction_id))
        except RedisError:
            pass  # an update for a room that is gone is ignored

    async def close(self) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        await self._pubsub.aclose()
        await self._redis.aclose()

    async def _open(self, room: Room) -> None:
        # Subscribe first. The other way round, a change between the two would be missed.
        try:
            await self._pubsub.subscribe(live.channel(room.auction_id))
        except RedisError as exc:
            log.warning("no live updates for now: %s", exc)  # the resync still works
        await self._refresh(room)

    async def _refresh(self, room: Room) -> None:
        update = await self._load(room.auction_id)
        if update:
            room.show(update.version, update.encode(), time.time())

    async def _listen(self) -> None:
        while True:
            try:
                if not self._pubsub.subscribed:
                    await asyncio.sleep(0.01)
                    continue
                message = await self._pubsub.get_message(timeout=1)
            except (RedisError, OSError) as exc:
                log.warning("live updates interrupted: %s", exc)
                await asyncio.sleep(0.5)  # the client connects and subscribes again itself
                continue
            if message and message["type"] == "message":
                text = message["data"]
                update = json.loads(text)
                if room := self._rooms.get(update["auction_id"]):
                    room.show(update["version"], text, update["sent_at"])

    async def _resync(self) -> None:
        """Redis Pub/Sub may lose a message. Compare with the database now and then."""
        while True:
            await asyncio.sleep(self._resync_seconds)
            for room in list(self._rooms.values()):
                try:
                    await self._refresh(room)
                except Exception as exc:
                    log.warning("cannot refresh auction %s: %r", room.auction_id, exc)
