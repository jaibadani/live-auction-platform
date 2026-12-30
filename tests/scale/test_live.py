"""Live updates in one process, through the real endpoint."""

from datetime import timedelta

import pytest
from starlette.websockets import WebSocketDisconnect

from app.api import live
from app.infra.models import Role
from app.infra.settings import get_settings
from app.services.bidding import strategy
from tests.conftest import NOW
from tests.kafka_tools import eventually


@pytest.fixture(autouse=True)
def no_pause(monkeypatch):
    monkeypatch.setattr(get_settings(), "live_min_interval_ms", 0)


def newest(socket, version):
    """Read until the given version. Versions must only go up."""
    seen = -1
    while seen < version:
        update = socket.receive_json()
        assert update["version"] > seen
        seen = update["version"]
    return update


@pytest.mark.parametrize("name", ["pessimistic", "optimistic", "lua"])
def test_watch_an_auction_from_start_to_close(
    client, clock, make_auction, make_actor, seller, monkeypatch, name
):
    monkeypatch.setattr(strategy.get_settings(), "bid_strategy", name)
    alice, bob = make_actor(Role.BUYER), make_actor(Role.BUYER)
    auction = make_auction(live=False)
    with client.websocket_connect(f"/auctions/{auction}/live") as socket:
        first = socket.receive_json()
        assert (first["status"], first["price"], first["sequence"]) == ("scheduled", None, 0)

        seller.post(f"/auctions/{auction}/start")
        assert socket.receive_json()["status"] == "live"

        alice.post(f"/auctions/{auction}/bids", {"amount": 1000})
        update = socket.receive_json()
        assert (update["price"], update["leader_id"], update["sequence"]) == (1000, alice.id, 1)

        clock.advance(minutes=59, seconds=45)
        bob.post(f"/auctions/{auction}/bids", {"amount": 1500})
        update = socket.receive_json()
        assert (update["price"], update["leader_id"]) == (1500, bob.id)
        assert update["status"] == "extended"
        assert update["end_time"] == (NOW + timedelta(hours=1, seconds=30)).isoformat()

        clock.advance(minutes=1)
        seller.post(f"/auctions/{auction}/close")
        assert socket.receive_json()["status"] == "closed"


def test_a_private_maximum_is_not_shown(client, make_auction, buyer):
    auction = make_auction()
    buyer.put(f"/auctions/{auction}/proxy-bid", {"max_amount": 987654})
    with client.websocket_connect(f"/auctions/{auction}/live") as socket:
        assert "987654" not in socket.receive_text()


def test_a_refused_bid_sends_nothing(client, make_auction, make_actor):
    alice, bob = make_actor(Role.BUYER), make_actor(Role.BUYER)
    auction = make_auction()
    alice.post(f"/auctions/{auction}/bids", {"amount": 5000})
    with client.websocket_connect(f"/auctions/{auction}/live") as socket:
        version = socket.receive_json()["version"]
        assert bob.post(f"/auctions/{auction}/bids", {"amount": 10}).status_code == 409
        alice.post(f"/auctions/{auction}/bids", {"amount": 6000})
        assert socket.receive_json()["version"] == version + 1


def test_unknown_auction(client):
    with client.websocket_connect("/auctions/999/live") as socket:
        with pytest.raises(WebSocketDisconnect) as closed:
            socket.receive_text()
    assert closed.value.code == live.NOT_FOUND


def test_too_many_watchers(client, make_auction, monkeypatch):
    monkeypatch.setattr(get_settings(), "live_max_watchers", 1)
    auction = make_auction()
    with client.websocket_connect(f"/auctions/{auction}/live") as first:
        first.receive_text()
        with client.websocket_connect(f"/auctions/{auction}/live") as second:
            with pytest.raises(WebSocketDisconnect) as closed:
                second.receive_text()
    assert closed.value.code == live.TOO_MANY
    eventually(lambda: client.app.state.hub.watchers == 0)
    with client.websocket_connect(f"/auctions/{auction}/live") as again:
        again.receive_text()  # there is room again


def test_a_slow_watcher_skips_to_the_newest_state(client, make_auction, buyer, monkeypatch):
    monkeypatch.setattr(get_settings(), "live_min_interval_ms", 300)
    auction = make_auction()
    with client.websocket_connect(f"/auctions/{auction}/live") as socket:
        start = socket.receive_json()["version"]
        for n in range(20):
            buyer.post(f"/auctions/{auction}/bids", {"amount": 1000 + 100 * n})
        updates = 0
        while True:
            update = socket.receive_json()
            updates += 1
            if update["version"] == start + 20:
                break
    assert update["price"] == 2900
    assert updates < 10
