from datetime import timedelta

import pytest

from app.domain.placement import BidCommand
from app.infra.models import Auction, Role
from tests.conftest import NOW

END = NOW + timedelta(hours=1)


@pytest.fixture
def buyers(make_actor):
    return [make_actor(Role.BUYER).id for _ in range(2)]


def test_late_bids_extend_the_auction_up_to_the_cap(strategy, db, clock, make_auction, buyers):
    auction = make_auction()
    amount, now = 1000, END - timedelta(seconds=31)

    def bid():
        nonlocal amount
        clock.now = now
        reply = strategy.execute(BidCommand(auction, buyers[amount // 100 % 2], amount), clock)
        amount += 100
        return reply

    assert bid().body["end_time"] == END.isoformat()

    end = END
    for _ in range(20):  # 20 extensions of 30 seconds reach the cap of 10 minutes
        now = end - timedelta(seconds=1)
        end += timedelta(seconds=30)
        assert bid().body["end_time"] == end.isoformat()
    now = end - timedelta(seconds=1)
    assert bid().body["end_time"] == end.isoformat(), "the cap holds"

    row = db.get(Auction, auction, populate_existing=True)
    assert (row.status, row.end_time) == ("extended", END + timedelta(minutes=10))
    assert row.original_end_time == END

    now = end
    assert bid().body["error"] == "auction_not_live"


def test_a_bid_after_the_old_end_counts_if_the_auction_was_extended(
    strategy, clock, make_auction, buyers
):
    auction = make_auction()
    clock.now = END - timedelta(seconds=2)
    strategy.execute(BidCommand(auction, buyers[0], 1000), clock)
    clock.now = END + timedelta(seconds=10)
    assert strategy.execute(BidCommand(auction, buyers[1], 1100), clock).status_code == 201
