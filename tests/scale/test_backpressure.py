"""When bids arrive faster than they can be handled, say so at once."""

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.gateway import Admission
from app.infra.models import Auction, Role
from app.infra.settings import get_settings
from tests.kafka_tools import eventually


@pytest.fixture(autouse=True)
def small_queue(monkeypatch):
    # Before the client starts, because the queue is made at the start of the app.
    monkeypatch.setattr(get_settings(), "ingest_workers", 4)
    monkeypatch.setattr(get_settings(), "ingest_auction_capacity", 10)
    monkeypatch.setattr(get_settings(), "ingest_capacity", 15)


def test_a_full_queue_answers_503_quickly_and_others_go_on(
    small_queue, client, make_auction, make_actor, db
):
    hot, quiet, other = make_auction(), make_auction(), make_auction()
    bidders = [make_actor(Role.BUYER) for _ in range(30)]
    # Hold the row lock of the hot auction, so that none of its bids can finish.
    db.execute(select(Auction.id).where(Auction.id == hot).with_for_update())

    def bid(number, auction):
        started = time.monotonic()
        path = f"/auctions/{auction}/bids"
        reply = bidders[number].post(path, {"amount": 1000 + 100 * number})
        return reply, time.monotonic() - started

    with ThreadPoolExecutor(30) as pool:
        flood = [pool.submit(bid, n, hot) for n in range(30)]
        # One bid runs and 10 wait. The other 19 must not wait at all.
        eventually(lambda: sum(future.done() for future in flood) == 19)
        refused = [future.result() for future in flood if future.done()]
        for reply, seconds in refused:
            assert (reply.status_code, reply.json()["error"]) == (503, "overloaded")
            assert reply.headers["retry-after"] == "1"
            assert seconds < 1

        # Bids on other auctions pass by the queue of the hot one.
        for auction in (quiet, other):
            reply, seconds = bid(0, auction)
            assert reply.status_code == 201
            assert seconds < 0.5

        db.rollback()  # let go of the lock
        accepted = [future.result(10)[0].status_code for future in flood]
    assert accepted.count(503) == 19
    assert set(accepted) <= {201, 409, 503}


def test_admission_refuses_before_any_work():
    """Bids beyond the limit get their 503 without touching anything behind the gateway."""
    release, sent = asyncio.Event(), []

    async def app(scope, receive, send):
        await release.wait()

    async def send(message):
        sent.append(message)

    async def scenario():
        gate = Admission(app, limit=3, auction_limit=2)
        scope = {"type": "http", "method": "POST", "path": "/auctions/1/bids"}
        active = [asyncio.create_task(gate(scope, None, send)) for _ in range(2)]
        await asyncio.sleep(0)
        await gate(scope, None, send)
        assert sent[0]["status"] == 503
        assert (b"retry-after", b"1") in sent[0]["headers"]
        sent.clear()
        # One place is left for another auction, but not two. Reading is never limited.
        active.append(asyncio.create_task(gate(scope | {"path": "/auctions/2/bids"}, None, send)))
        active.append(asyncio.create_task(gate(scope | {"path": "/auctions/1"}, None, send)))
        await asyncio.sleep(0)
        assert sent == []
        await gate(scope | {"path": "/auctions/3/proxy-bid", "method": "PUT"}, None, send)
        assert sent[0]["status"] == 503
        release.set()
        await asyncio.gather(*active)
        sent.clear()
        await gate(scope, None, send)
        assert sent == [], "there is room again"

    asyncio.run(scenario())


def test_after_the_flood_everything_is_normal(small_queue, client, make_auction, buyer):
    auction = make_auction()
    for n in range(40):
        assert buyer.post(f"/auctions/{auction}/bids", {"amount": 1000 + 100 * n}).is_success
