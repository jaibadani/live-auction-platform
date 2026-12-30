"""Events are saved with the change they describe, or not at all."""

from datetime import timedelta

import pytest
from sqlalchemy import select

from app.domain.events import AUCTION_EVENTS
from app.domain.placement import BidCommand
from app.infra.models import OutboxEvent, Role
from app.services import outbox
from app.services.bidding import get_strategy
from tests.conftest import NOW

STRATEGIES = ["pessimistic", "optimistic", "lua"]


@pytest.fixture
def events(db):
    def read():
        db.rollback()
        rows = db.scalars(
            select(OutboxEvent).where(OutboxEvent.topic == AUCTION_EVENTS).order_by(OutboxEvent.id)
        )
        return [(row.type, row.payload) for row in rows]

    return read


@pytest.fixture
def people(make_actor):
    return [make_actor(Role.BUYER) for _ in range(3)]


@pytest.mark.parametrize("name", STRATEGIES)
def test_bid_events(name, make_auction, people, events, redis):
    strategy, auction = get_strategy(name), make_auction()
    alice, bob, _ = [person.id for person in people]

    def bid(user, amount, at=NOW, **kw):
        strategy.execute(BidCommand(auction, user, amount, **kw), lambda: at)

    bid(alice, 1000)
    bid(bob, 1100)  # Alice is outbid
    bid(alice, 5000, is_proxy=True)  # Bob is outbid
    bid(bob, 2000)  # Alice's proxy answers, so she is not outbid
    bid(bob, 100)  # refused: no event
    bid(bob, 9000, at=NOW + timedelta(minutes=59, seconds=45))  # late: extends

    found = events()
    bids = [data for kind, data in found if kind == "BidPlaced"]
    assert [(b["sequence"], b["bidder_id"], b["amount"], b["outbid_user_id"]) for b in bids] == [
        (1, alice, 1000, None),
        (2, bob, 1100, alice),
        (3, alice, 1200, bob),
        (4, bob, 2000, None),
        (5, alice, 2100, None),
        (6, bob, 9000, alice),
    ]
    new_end = (NOW + timedelta(hours=1, seconds=30)).isoformat()
    assert found[-1] == ("AuctionExtended", {"auction_id": auction, "end_time": new_end})


def test_closing_event_names_the_winner(client, seller, people, make_auction, events, clock):
    auction = make_auction()
    people[0].post(f"/auctions/{auction}/bids", {"amount": 1000})
    clock.advance(hours=1)
    seller.post(f"/auctions/{auction}/close")
    kind, data = events()[-1]
    assert kind == "AuctionClosed"
    assert data == {
        "auction_id": auction,
        "seller_id": seller.id,
        "winner_id": people[0].id,
        "amount": 1000,
    }


@pytest.mark.parametrize("name", STRATEGIES)
def test_no_bid_without_its_event(name, db, make_auction, people, events, redis, monkeypatch):
    """If the event cannot be saved, the bid is not saved either."""
    auction, strategy = make_auction(), get_strategy(name)

    def broken(*_):
        raise RuntimeError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(outbox, "add", broken)
        with pytest.raises(RuntimeError):
            strategy.execute(BidCommand(auction, people[0].id, 1000), lambda: NOW)
    assert events() == []
    assert strategy.execute(BidCommand(auction, people[1].id, 1000), lambda: NOW).status_code == 201
    assert len(events()) == 1
