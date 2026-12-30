"""Auctions open and close on time without anybody asking."""

from datetime import timedelta

import pytest
from alembic.autogenerate import compare_metadata
from alembic.migration import MigrationContext
from sqlalchemy import select

from app.infra.db import get_engine
from app.infra.models import Base, OutboxEvent
from app.services import auctions
from app.services.bidding import strategy
from tests.conftest import NOW


@pytest.fixture
def tick(db, clock):
    def run(**delta):
        clock.advance(**delta)
        return auctions.run_schedule(db, clock())

    return run


def status(seller, auction_id):
    return seller.get(f"/auctions/{auction_id}").json()["status"]


@pytest.mark.parametrize("name", ["pessimistic", "optimistic", "lua"])
def test_opens_and_closes(tick, seller, buyer, make_auction, db, name, monkeypatch):
    monkeypatch.setattr(strategy.get_settings(), "bid_strategy", name)
    start = (NOW + timedelta(minutes=10)).isoformat()
    auction = make_auction(live=False, start_time=start)
    assert tick(minutes=9) == 0
    assert tick(minutes=1) == 1
    assert status(seller, auction) == "live"
    assert buyer.post(f"/auctions/{auction}/bids", {"amount": 1000}).status_code == 201
    assert tick(minutes=49) == 0
    assert tick(minutes=1) == 1
    assert status(seller, auction) == "closed"
    assert tick(minutes=1) == 0
    [closed] = db.scalars(select(OutboxEvent).where(OutboxEvent.type == "AuctionClosed"))
    assert closed.payload["winner_id"] == buyer.id


def test_a_late_bid_postpones_the_close(tick, clock, seller, buyer, make_auction):
    auction = make_auction()
    clock.advance(minutes=59, seconds=50)
    buyer.post(f"/auctions/{auction}/bids", {"amount": 1000})
    assert tick(seconds=10) == 0
    assert status(seller, auction) == "extended"
    assert tick(seconds=30) == 1
    assert status(seller, auction) == "closed"


def test_an_auction_that_nobody_opened_is_cancelled(tick, seller, make_auction):
    auction = make_auction(live=False)
    assert tick(hours=2) == 1
    assert status(seller, auction) == "cancelled"


def test_an_item_without_bids_can_be_listed_again(tick, seller, make_auction, clock):
    auction = make_auction()
    tick(hours=1)
    body = seller.get(f"/auctions/{auction}").json()
    assert body["status"] == "closed"
    again = {
        key: body[key] for key in ("item_id", "category", "starting_price", "min_increment")
    } | {
        "start_time": clock().isoformat(),
        "end_time": (clock() + timedelta(hours=1)).isoformat(),
    }
    assert seller.post("/auctions", again).status_code == 201
    assert seller.post("/auctions", again).status_code == 409


def test_migrations_match_the_models(db):
    with get_engine().connect() as connection:
        context = MigrationContext.configure(connection)
        assert compare_metadata(context, Base.metadata) == []
