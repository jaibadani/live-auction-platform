"""From a bid over HTTP to a notification, through the outbox, the relay and Kafka."""

import pytest

from app.domain.events import AUCTION_EVENTS
from app.infra.models import Role
from app.services import notifications
from tests.kafka_tools import eventually, start_worker

DATA = {"auction_id": 1, "amount": 1100, "outbid_user_id": None}
EVENT = "7b5a8c1e-0000-4000-8000-000000000001"
AT = "2026-06-01T12:00:00+00:00"


@pytest.fixture
def workers(db):
    running = [start_worker("relay"), start_worker("notifier")]
    yield
    for process in running:
        process.terminate()
    for process in running:
        assert process.wait(15) == 0


def test_outbid_alert_end_to_end(workers, make_auction, make_actor):
    alice, bob = make_actor(Role.BUYER), make_actor(Role.BUYER)
    auction = make_auction()
    alice.post(f"/auctions/{auction}/bids", {"amount": 1000})
    alice.post(f"/auctions/{auction}/bids", {"amount": 1200})  # raising your own bid: no alert
    bob.post(f"/auctions/{auction}/bids", {"amount": 1500})

    eventually(lambda: alice.get("/notifications").json()["items"], timeout=40)
    [alert] = alice.get("/notifications").json()["items"]
    assert alert["kind"] == "outbid"
    assert alert["data"] == {"auction_id": auction, "price": 1500}
    assert bob.get("/notifications").json()["items"] == []


def test_a_repeated_event_notifies_once(db, buyer):
    data = DATA | {"outbid_user_id": buyer.id}
    assert notifications.notify_outbid(db, EVENT, AT, data)
    assert not notifications.notify_outbid(db, EVENT, AT, data)
    assert len(buyer.get("/notifications").json()["items"]) == 1


def test_nobody_to_notify(db):
    assert not notifications.notify_outbid(db, EVENT, AT, DATA)


def test_topic_name_is_part_of_the_contract():
    assert AUCTION_EVENTS == "auction-events"
