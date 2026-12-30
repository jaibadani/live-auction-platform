from dataclasses import replace
from datetime import UTC, datetime, timedelta

import pytest

from app.domain.auction import BIDDABLE, AuctionStatus
from app.domain.bidding import AuctionTerms, Standing, minimum_bid, validate_bid, validate_proxy
from app.domain.errors import AuctionNotLive, BidTooLow, SellerCannotBid

NOW = datetime(2026, 1, 1, 12, tzinfo=UTC)
SELLER, ALICE, BOB = 1, 2, 3
OPEN = AuctionTerms(
    seller_id=SELLER,
    status=AuctionStatus.LIVE,
    start_time=NOW - timedelta(hours=1),
    end_time=NOW + timedelta(hours=1),
    starting_price=1000,
    min_increment=100,
)
WITH_BID = replace(OPEN, standing=Standing(ALICE, 1500))


def test_first_bid_may_equal_starting_price():
    validate_bid(OPEN, ALICE, 1000, NOW)


def test_first_bid_below_starting_price():
    with pytest.raises(BidTooLow) as err:
        validate_bid(OPEN, ALICE, 999, NOW)
    assert err.value.minimum == 1000


def test_exact_increment_is_accepted():
    assert minimum_bid(WITH_BID) == 1600
    validate_bid(WITH_BID, BOB, 1600, NOW)


@pytest.mark.parametrize("amount", [1599, 1500, 1, 0, -5])
def test_below_increment_is_rejected(amount):
    with pytest.raises(BidTooLow):
        validate_bid(WITH_BID, BOB, amount, NOW)


@pytest.mark.parametrize("status", sorted(BIDDABLE))
def test_biddable_statuses(status):
    validate_bid(replace(OPEN, status=status), ALICE, 1000, NOW)


@pytest.mark.parametrize("status", sorted(set(AuctionStatus) - BIDDABLE))
def test_non_live_statuses_are_rejected(status):
    with pytest.raises(AuctionNotLive):
        validate_bid(replace(OPEN, status=status), ALICE, 5000, NOW)


def test_bid_at_the_end_instant_is_too_late():
    last = OPEN.end_time - timedelta(microseconds=1)
    validate_bid(OPEN, ALICE, 1000, last)
    with pytest.raises(AuctionNotLive):
        validate_bid(OPEN, ALICE, 1000, OPEN.end_time)


def test_seller_cannot_bid_on_own_auction():
    with pytest.raises(SellerCannotBid):
        validate_bid(OPEN, SELLER, 5000, NOW)


def test_leader_may_set_a_maximum_at_the_current_price():
    validate_proxy(WITH_BID, ALICE, 1500, NOW)
    with pytest.raises(BidTooLow):
        validate_proxy(WITH_BID, ALICE, 1499, NOW)


def test_challenger_maximum_must_cover_the_increment():
    validate_proxy(WITH_BID, BOB, 1600, NOW)
    with pytest.raises(BidTooLow):
        validate_proxy(WITH_BID, BOB, 1599, NOW)
