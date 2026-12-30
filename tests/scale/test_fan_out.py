"""Several API processes, one auction: all watchers see the same thing."""

import json
import threading

import httpx
import pytest
from websockets.sync.client import connect

from app.infra.models import Role
from app.services import live
from load.server import serve


@pytest.fixture
def servers(db, redis):
    # A long resync, so that only Redis can explain an update that arrives in time.
    with serve(8111, LIVE_RESYNC_SECONDS="600") as one, serve(8112, LIVE_RESYNC_SECONDS="1") as two:
        yield one, two


def watch(base, auction):
    return connect(f"{base.replace('http', 'ws')}/auctions/{auction}/live")


def bid(base, actor, auction, amount):
    path = f"{base}/auctions/{auction}/bids"
    reply = httpx.post(path, json={"amount": amount}, headers=actor.headers)
    assert reply.status_code == 201, reply.text


def wait_for(socket, price):
    while (update := json.loads(socket.recv(timeout=5)))["price"] != price:
        pass
    return update


def test_a_bid_on_one_server_reaches_watchers_of_both(servers, make_auction, make_actor, clock):
    from datetime import UTC, datetime, timedelta

    end = datetime.now(UTC) + timedelta(hours=1)  # the servers use the real clock
    auction = make_auction(end_time=end.isoformat())
    alice, bob = make_actor(Role.BUYER), make_actor(Role.BUYER)
    one, two = servers
    with watch(one, auction) as first, watch(two, auction) as second:
        bid(one, alice, auction, 1000)
        assert wait_for(first, 1000) == wait_for(second, 1000)
        bid(two, bob, auction, 2000)
        assert wait_for(first, 2000)["leader_id"] == bob.id
        assert wait_for(second, 2000)["leader_id"] == bob.id


def test_updates_go_on_after_redis_dropped_the_connection(servers, make_auction, buyer, redis):
    from datetime import UTC, datetime, timedelta

    end = datetime.now(UTC) + timedelta(hours=1)
    auction = make_auction(end_time=end.isoformat())
    one, two = servers
    with watch(one, auction) as first:
        first.recv(timeout=5)
        redis.execute_command("CLIENT", "KILL", "TYPE", "pubsub")
        stop = threading.Event()
        # Pub/Sub has no memory, so bid until the subscription is back.
        for n in range(100):
            bid(two, buyer, auction, 1000 + 100 * n)
            try:
                first.recv(timeout=0.2)
                stop.set()
                break
            except TimeoutError:
                continue
        assert stop.is_set()


def test_a_lost_message_is_repaired_from_the_database(servers, make_auction, buyer, db, redis):
    from sqlalchemy import update

    from app.infra.models import Auction

    auction = make_auction()
    _, two = servers
    with watch(two, auction) as socket:
        version = json.loads(socket.recv(timeout=5))["version"]
        # Change the row without telling anybody.
        db.execute(update(Auction).where(Auction.id == auction).values(version=version + 1))
        db.commit()
        assert json.loads(socket.recv(timeout=5))["version"] == version + 1


def test_channels_are_per_auction():
    assert live.channel(1) != live.channel(11)
