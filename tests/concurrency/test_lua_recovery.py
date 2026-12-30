"""The Redis copy can disappear, fall behind, or get ahead of Postgres. None may matter."""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest
from redis import Redis
from redis.backoff import NoBackoff
from redis.retry import Retry
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from app.domain.placement import BidCommand
from app.infra.models import Auction, Bid, Role
from app.services import auctions
from app.services.bidding import BiddingUnavailable, get_strategy
from app.services.bidding.lua import LuaStrategy
from tests.conftest import NOW


def now():
    return NOW


@pytest.fixture
def lua(db, redis, monkeypatch):
    strategy = get_strategy("lua")
    monkeypatch.setattr(auctions, "get_strategy", lambda: strategy)
    return strategy


@pytest.fixture
def buyers(make_actor):
    return [make_actor(Role.BUYER).id for _ in range(3)]


def stored(db, auction):
    db.rollback()
    query = select(Bid.sequence, Bid.amount).where(Bid.auction_id == auction)
    return [tuple(row) for row in db.execute(query.order_by(Bid.sequence))]


def test_lost_state_is_loaded_again(lua, redis, db, make_auction, buyers):
    auction = make_auction()
    for amount in (1000, 1100, 1200):
        assert lua.execute(BidCommand(auction, buyers[0], amount), now).status_code == 201
        redis.flushdb()
    assert lua.execute(BidCommand(auction, buyers[1], 1250), now).body["minimum"] == 1300
    assert stored(db, auction) == [(1, 1000), (2, 1100), (3, 1200)]


def test_state_that_is_behind_postgres_is_replaced(lua, redis, db, make_auction, buyers):
    auction = make_auction()
    lua.execute(BidCommand(auction, buyers[0], 1000), now)
    old = redis.hgetall(f"bidding:{auction}")
    lua.execute(BidCommand(auction, buyers[1], 2000), now)
    redis.hset(f"bidding:{auction}", mapping=old)

    reply = lua.execute(BidCommand(auction, buyers[2], 1500), now)
    assert reply.body["minimum"] == 2100
    assert stored(db, auction) == [(1, 1000), (2, 2000)]


def test_bid_accepted_by_redis_but_not_saved_leaves_no_trace(
    lua, db, make_auction, buyers, monkeypatch
):
    auction = make_auction()
    lua.execute(BidCommand(auction, buyers[0], 1000), now)

    def broken(*_):
        raise OperationalError("insert", {}, Exception("connection lost"))

    with monkeypatch.context() as patch:
        patch.setattr("app.services.bidding.lua.write_bids", broken)
        with pytest.raises(OperationalError):
            lua.execute(BidCommand(auction, buyers[1], 9000), now)

    assert lua.execute(BidCommand(auction, buyers[2], 1100), now).status_code == 201
    assert stored(db, auction) == [(1, 1000), (2, 1100)]


def test_bidding_stops_when_redis_is_down(sessions, make_auction, buyers):
    dead = Redis(port=1, socket_connect_timeout=0.1, retry=Retry(NoBackoff(), 0))
    with pytest.raises(BiddingUnavailable):
        LuaStrategy(sessions, dead).execute(BidCommand(make_auction(), buyers[0], 1000), now)


@pytest.mark.parametrize("round_number", range(5))
def test_every_acknowledged_bid_counts_when_the_auction_is_cancelled(
    lua, db, admin, make_auction, buyers, round_number
):
    """Bids and a cancellation race. A bid is saved if and only if its bidder was told so."""
    auction = make_auction()
    stop, accepted = threading.Event(), []

    def bid(n):
        amount = 1000 + n * 100
        while not stop.is_set():
            reply = lua.execute(BidCommand(auction, buyers[n % 3], amount), now)
            if reply.status_code == 201:
                accepted.append(amount)
            elif reply.body["error"] == "auction_not_live":
                return
            amount += 700

    with ThreadPoolExecutor(7) as pool:
        running = [pool.submit(bid, n) for n in range(7)]
        threading.Event().wait(0.05)
        response = admin.post(f"/auctions/{auction}/cancel")
        stop.set()
        for future in running:
            future.result(10)

    assert response.status_code == 200
    amounts = [amount for _, amount in stored(db, auction)]
    assert sorted(accepted) == amounts
    row = db.get(Auction, auction, populate_existing=True)
    assert (row.status, row.current_price) == ("cancelled", amounts[-1])
    assert lua.execute(BidCommand(auction, buyers[0], 10**9), now).status_code == 409
