import asyncio
import time

from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from app.api.hub import Hub, Room
from app.infra import metrics
from app.infra.db import get_sessionmaker
from app.infra.settings import get_settings
from app.services import live

router = APIRouter(prefix="/auctions", tags=["live"])

NOT_FOUND, TOO_MANY = 4404, 1013


def _read(auction_id: int) -> live.LiveUpdate | None:
    with get_sessionmaker()() as session:
        return live.read(session, auction_id)


async def _load(auction_id: int) -> live.LiveUpdate | None:
    return await run_in_threadpool(_read, auction_id)


def create_hub() -> Hub:
    settings = get_settings()
    return Hub(settings.redis_url, _load, settings.live_resync_seconds)


@router.websocket("/{auction_id}/live")
async def watch(socket: WebSocket, auction_id: int) -> None:
    """Sends the state of the auction at once and after every change.

    During a flood of bids, a watcher gets the newest state a few times per second instead of
    every single bid. The full list is at GET /auctions/{id}/bids.
    """
    hub: Hub = socket.app.state.hub
    await socket.accept()
    if hub.watchers >= get_settings().live_max_watchers:
        return await socket.close(TOO_MANY, "too many watchers; try again later")
    room = await hub.join(auction_id)
    if room is None:
        return await socket.close(NOT_FOUND, "no such auction")
    sender = asyncio.create_task(_send(socket, room))
    try:
        while (await socket.receive())["type"] != "websocket.disconnect":
            pass  # watchers have nothing to say
    finally:
        hub.leave(room)
        sender.cancel()


async def _send(socket: WebSocket, room: Room) -> None:
    pause = get_settings().live_min_interval_ms / 1000
    sent = -1
    try:
        while True:
            while room.version == sent:
                await room.changed.wait()
            first, sent, sent_at = sent < 0, room.version, room.sent_at
            await socket.send_text(room.text)
            if not first:  # the first one is the state on arrival, which may be old
                metrics.BROADCAST_SECONDS.observe(max(0, time.time() - sent_at))
            await asyncio.sleep(pause)
    except (WebSocketDisconnect, RuntimeError):
        pass  # the watcher left while we were sending
