"""Equal bids: the first one to get a sequence number wins."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from sqlalchemy import select

from app.domain.placement import BidCommand
from app.infra.models import Auction, Bid, ProxyBid, Role
from tests.conftest import NOW

BIDDERS = 20


def now():
    return NOW


@pytest.fixture
def buyers(make_actor):
    return [make_actor(Role.BUYER).id for _ in range(BIDDERS)]


def at_once(strategy, commands):
    barrier = Barrier(len(commands))

    def send(command):
        barrier.wait()
        return strategy.execute(command, now)

    with ThreadPoolExecutor(len(commands)) as pool:
        return list(pool.map(send, commands))


def test_one_of_many_equal_bids_is_accepted(strategy, db, make_auction, buyers):
    auction = make_auction()
    replies = at_once(strategy, [BidCommand(auction, buyer, 5000) for buyer in buyers])

    [winner] = [n for n, reply in enumerate(replies) if reply.status_code == 201]
    others = [reply for n, reply in enumerate(replies) if n != winner]
    assert {reply.body["error"] for reply in others} == {"bid_too_low"}
    [bid] = db.scalars(select(Bid).where(Bid.auction_id == auction)).all()
    assert (bid.sequence, bid.bidder_id, bid.amount) == (1, buyers[winner], 5000)
    assert db.get(Auction, auction, populate_existing=True).high_bidder_id == buyers[winner]


def test_equal_maximums_go_to_the_one_with_the_lowest_priority(strategy, db, make_auction, buyers):
    auction = make_auction()
    at_once(strategy, [BidCommand(auction, b, 5000, is_proxy=True) for b in buyers])

    first = db.scalars(
        select(ProxyBid).where(ProxyBid.auction_id == auction).order_by(ProxyBid.priority)
    ).first()
    row = db.get(Auction, auction, populate_existing=True)
    assert (row.high_bidder_id, row.current_price) == (first.bidder_id, 5000)
