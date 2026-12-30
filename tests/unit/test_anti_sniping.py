from datetime import UTC, datetime, timedelta

import pytest

from app.domain.auction import AuctionStatus
from app.domain.bidding import AuctionTerms
from app.domain.placement import AntiSniping, AuctionState, BidCommand, decide

END = datetime(2026, 1, 1, 12, tzinfo=UTC)
POLICY = AntiSniping(
    window=timedelta(seconds=30), extension=timedelta(seconds=30), max_total=timedelta(seconds=75)
)
STATE = AuctionState(
    terms=AuctionTerms(
        seller_id=1,
        status=AuctionStatus.LIVE,
        start_time=END - timedelta(hours=1),
        end_time=END,
        starting_price=1000,
        min_increment=100,
    ),
    version=0,
    original_end=END,
    last_sequence=0,
)


def bid_at(state, seconds_before_end, amount, **kw):
    now = state.terms.end_time - timedelta(seconds=seconds_before_end)
    return decide(state, BidCommand(1, 2, amount, **kw), now, POLICY).state


@pytest.mark.parametrize(("seconds", "added"), [(31, 0), (30.001, 0), (30, 30), (1, 30)])
def test_only_the_final_window_extends(seconds, added):
    after = bid_at(STATE, seconds, 1000)
    assert after.terms.end_time == END + timedelta(seconds=added)
    assert after.terms.status is (AuctionStatus.EXTENDED if added else AuctionStatus.LIVE)


def test_repeated_extensions_stop_at_the_cap():
    state, ends = STATE, []
    for amount in (1000, 1100, 1200, 1300):
        state = bid_at(state, 5, amount)
        ends.append((state.terms.end_time - END).total_seconds())
    assert ends == [30, 60, 75, 75]


def test_a_raised_maximum_that_shows_no_bid_does_not_extend():
    state = bid_at(STATE, 600, 5000, is_proxy=True)
    after = bid_at(state, 5, 9000, is_proxy=True)
    assert (after.leader_max, after.terms.end_time) == (9000, END)
