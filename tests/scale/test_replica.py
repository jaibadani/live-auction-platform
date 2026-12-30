"""Lists come from the replica, and from the main database when the replica is away."""

import os
import time

import pytest
from sqlalchemy import create_engine, make_url, select, text
from sqlalchemy.orm import Session

from app.infra import db as database_module
from app.infra.models import Auction
from app.infra.settings import get_settings
from tests.conftest import TEST_URL
from tests.kafka_tools import eventually

REPLICA = os.environ.get("TEST_REPLICA_ADDRESS", "localhost:5433")


@pytest.fixture
def use_replica(db, monkeypatch):
    def use(address):
        host, port = address.split(":")
        url = make_url(TEST_URL).set(host=host, port=int(port))
        monkeypatch.setattr(
            get_settings(), "replica_url", url.render_as_string(hide_password=False)
        )
        monkeypatch.setattr(database_module, "_replica_paused_until", 0.0)
        database_module.get_replica_engine.cache_clear()
        return url

    yield use
    database_module.get_replica_engine.cache_clear()


@pytest.fixture
def servers_asked(monkeypatch):
    """Records, for each read session, whether it was on a replica."""
    asked = []
    original = database_module.get_read_session

    def spy():
        for session in original():
            asked.append(session.scalar(text("SELECT pg_is_in_recovery()")))
            yield session

    from app.infra.db import get_read_session

    return asked, {get_read_session: spy}


def test_lists_use_the_replica(client, use_replica, servers_asked, make_auction, buyer):
    url = use_replica(REPLICA)
    asked, override = servers_asked
    client.app.dependency_overrides.update(override)
    auction = make_auction()
    buyer.post(f"/auctions/{auction}/bids", {"amount": 1000})

    engine = create_engine(url)

    def caught_up():
        with Session(engine) as session:
            query = select(Auction.current_price).where(Auction.id == auction)
            return session.scalar(query) == 1000

    eventually(caught_up)
    engine.dispose()
    assert [a["id"] for a in client.get("/auctions").json()["items"]] == [auction]
    assert client.get(f"/auctions/{auction}/bids").json()["items"][0]["amount"] == 1000
    assert asked == [True, True]


def test_a_replica_that_is_away(client, use_replica, servers_asked, make_auction):
    use_replica("localhost:1")  # nobody listens there
    asked, override = servers_asked
    client.app.dependency_overrides.update(override)
    auction = make_auction()
    for _ in range(3):
        started = time.monotonic()
        assert [a["id"] for a in client.get("/auctions").json()["items"]] == [auction]
        assert time.monotonic() - started < 1.5
    assert asked == [False] * 3
    assert database_module._replica_paused_until > time.monotonic(), "it is left alone for a while"


def test_nothing_can_be_written_to_the_replica(use_replica):
    from sqlalchemy.exc import InternalError

    engine = create_engine(use_replica(REPLICA))
    with engine.connect() as connection, pytest.raises(InternalError, match="read-only"):
        connection.execute(text("DELETE FROM bids"))
    engine.dispose()
