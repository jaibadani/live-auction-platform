"""1,000 bids at one auction, up to 100 in flight at once over 60 database connections."""

import random
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.domain.placement import BidCommand
from app.infra.models import Auction, Bid, Role
from app.services.bidding import BidConflict
from app.services.bidding.lua import LuaStrategy
from app.services.bidding.optimistic import OptimisticStrategy
from app.services.bidding.pessimistic import PessimisticStrategy
from tests.conftest import NOW

BIDS, IN_FLIGHT, CONNECTIONS = 1000, 100, 60


@pytest.fixture(scope="module")
def wide_sessions(database):
    engine = create_engine(database, pool_size=CONNECTIONS, max_overflow=0)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture(params=["pessimistic", "optimistic", "lua"])
def strategy(request, wide_sessions, db, redis):
    return {
        "pessimistic": lambda: PessimisticStrategy(wide_sessions),
        "optimistic": lambda: OptimisticStrategy(wide_sessions),
        "lua": lambda: LuaStrategy(wide_sessions, redis),
    }[request.param]()


def fire(strategy, commands):
    def send(command):
        try:
            return strategy.execute(command, lambda: NOW)
        except BidConflict:
            return None  # refused after too many lost races; nothing was saved

    with ThreadPoolExecutor(IN_FLIGHT) as pool:
        return list(pool.map(send, commands))


def check_history(db, auction):
    """The invariants that hold for any mix of bids. Returns the bids in order."""
    db.rollback()
    row = db.get(Auction, auction, populate_existing=True)
    bids = db.scalars(select(Bid).where(Bid.auction_id == auction).order_by(Bid.sequence)).all()
    amounts = [bid.amount for bid in bids]
    assert [bid.sequence for bid in bids] == list(range(1, len(bids) + 1)), "one per position"
    assert all(a < b for a, b in zip(amounts, amounts[1:], strict=False)), "always increasing"
    assert row.current_price == max(amounts) == amounts[-1]
    assert row.high_bidder_id == bids[-1].bidder_id
    assert row.last_sequence == len(bids)
    return bids


def test_manual_bids(strategy, db, make_actor, make_auction):
    auction = make_auction()
    buyers = [make_actor(Role.BUYER).id for _ in range(50)]
    # 500 different amounts, each sent twice, in a new random order every run.
    amounts = [1000 + 100 * n for n in range(BIDS // 2)] * 2
    random.shuffle(amounts)
    commands = [BidCommand(auction, buyers[n % 50], a) for n, a in enumerate(amounts)]
    replies = fire(strategy, commands)

    bids = check_history(db, auction)
    accepted = {
        (reply.body["sequence"], command.bidder_id, command.amount)
        for command, reply in zip(commands, replies, strict=True)
        if reply and reply.status_code == 201
    }
    # Everyone who was told "accepted" is in the history, and nobody else is.
    assert accepted == {(bid.sequence, bid.bidder_id, bid.amount) for bid in bids}
    assert max(Counter(bid.amount for bid in bids).values()) == 1, "no duplicate high bid"
    if None not in replies:
        assert bids[-1].amount == max(amounts)


def test_manual_and_proxy_bids_mixed(strategy, db, make_actor, make_auction):
    auction = make_auction()
    buyers = [make_actor(Role.BUYER).id for _ in range(50)]
    commands = [
        BidCommand(auction, random.choice(buyers), 100 * random.randint(10, 2000), n % 3 == 0)
        for n in range(BIDS)
    ]
    replies = fire(strategy, commands)
    bids = check_history(db, auction)
    by_position = {bid.sequence: bid for bid in bids}
    for command, reply in zip(commands, replies, strict=True):
        if reply and reply.status_code in (200, 201) and reply.body["sequence"]:
            bid = by_position[reply.body["sequence"]]
            assert bid.bidder_id == command.bidder_id
            assert bid.amount <= command.amount
