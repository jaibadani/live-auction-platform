"""What a bid sees after it waited for another one."""

import threading
import time

from sqlalchemy import text

from app.domain.placement import BidCommand
from app.infra.models import Role
from app.services.bidding import get_strategy
from tests.conftest import NOW


def wait_until_blocked(db) -> None:
    """Return once some connection is waiting for a lock."""
    query = "SELECT count(*) FROM pg_stat_activity WHERE wait_event_type = 'Lock'"
    for _ in range(200):
        if db.scalar(text(query)):
            return
        time.sleep(0.01)
    raise AssertionError("nothing is waiting for a lock")


def test_bid_that_waited_sees_the_maximum_set_meanwhile(db, make_actor, make_auction):
    """Alice's maximum commits while Bob's bid waits for the row lock. It must answer him."""
    auction = make_auction()
    alice, bob = make_actor(Role.BUYER).id, make_actor(Role.BUYER).id
    strategy = get_strategy("pessimistic")
    release, holding, replies = threading.Event(), threading.Event(), {}

    def slow_clock():
        holding.set()  # the clock is read while the lock is held
        release.wait(5)
        return NOW

    def alice_sets_a_maximum():
        command = BidCommand(auction, alice, 5000, is_proxy=True)
        replies["alice"] = strategy.execute(command, slow_clock)

    def bob_bids():
        replies["bob"] = strategy.execute(BidCommand(auction, bob, 2000), lambda: NOW)

    first = threading.Thread(target=alice_sets_a_maximum)
    second = threading.Thread(target=bob_bids)
    first.start()
    assert holding.wait(5)
    second.start()
    wait_until_blocked(db)
    release.set()
    first.join()
    second.join()

    assert replies["alice"].body["current_price"] == 1000
    assert replies["bob"].body["leading"] is False
    assert replies["bob"].body["current_price"] == 2100
