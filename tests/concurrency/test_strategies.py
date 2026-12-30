"""Behaviour that every strategy must share, one command at a time and in small races."""

from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import select

from app.domain.placement import BidCommand
from app.infra.models import Auction, Bid, ProxyBid, Role
from app.services.errors import NotFound
from tests.conftest import NOW


def now():
    return NOW


@pytest.fixture
def buyers(make_actor):
    return [make_actor(Role.BUYER).id for _ in range(5)]


@pytest.fixture
def history(db):
    def read(auction):
        db.rollback()
        rows = db.execute(
            select(Bid.sequence, Bid.bidder_id, Bid.amount)
            .where(Bid.auction_id == auction)
            .order_by(Bid.sequence)
        )
        return [tuple(row) for row in rows]

    return read


def test_bids_and_proxies(strategy, make_auction, buyers, history, db):
    auction, (alice, bob, carol, *_) = make_auction(), buyers
    run = lambda *args, **kw: strategy.execute(BidCommand(auction, *args, **kw), now)  # noqa: E731

    assert run(alice, 1000).status_code == 201
    assert run(bob, 1050).body["minimum"] == 1100
    reply = run(bob, 5000, is_proxy=True)
    assert (reply.status_code, reply.body["current_price"]) == (200, 1100)
    assert run(alice, 2000).body["leading"] is False
    assert run(bob, 6000, is_proxy=True).body["bid_id"] is None  # raises only the maximum
    assert run(carol, 6000).body["error"] == "outbid_by_proxy"
    assert run(carol, 7000, is_proxy=True).body["leading"] is True

    assert history(auction) == [
        (1, alice, 1000),
        (2, bob, 1100),
        (3, alice, 2000),
        (4, bob, 2100),
        (5, bob, 6000),
        (6, carol, 6100),
    ]
    row = db.get(Auction, auction, populate_existing=True)
    assert (row.current_price, row.high_bidder_id, row.last_sequence) == (6100, carol, 6)


def test_idempotency_key(strategy, make_auction, buyers, history):
    command = BidCommand(make_auction(), buyers[0], 1000)
    with ThreadPoolExecutor(8) as pool:
        replies = list(pool.map(lambda _: strategy.execute(command, now, "key"), range(16)))
    assert sum(not reply.replayed for reply in replies) == 1
    assert len({str(reply.body) for reply in replies}) == 1
    assert len(history(command.auction_id)) == 1


def test_missing_auction(strategy, buyers):
    with pytest.raises(NotFound):
        strategy.execute(BidCommand(999, buyers[0], 1000), now)


def test_parallel_maximums_end_as_if_they_came_one_by_one(strategy, make_auction, buyers, db):
    auction = make_auction()
    commands = [
        BidCommand(auction, buyer, 10_000 + n * 1000, is_proxy=True)
        for n, buyer in enumerate(buyers)
    ]
    with ThreadPoolExecutor(5) as pool:
        replies = list(pool.map(lambda c: strategy.execute(c, now), commands))
    row = db.get(Auction, auction, populate_existing=True)
    assert row.high_bidder_id == buyers[-1], "the highest maximum wins in any order"
    assert row.current_price == 13_100, "one increment above the second highest"
    stored = db.scalars(select(ProxyBid).where(ProxyBid.auction_id == auction)).all()
    accepted = [r for r in replies if r.status_code == 200]
    assert len(stored) == len(accepted)
    assert len({p.priority for p in stored}) == len(stored)
