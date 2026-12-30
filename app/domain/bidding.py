"""Bid validation. All money is an integer number of minor units (paise, cents)."""

from dataclasses import dataclass
from datetime import datetime

from app.domain.auction import BIDDABLE, AuctionStatus
from app.domain.errors import AuctionNotLive, BidTooLow, SellerCannotBid


@dataclass(frozen=True, slots=True)
class Standing:
    """The bid that is currently winning."""

    bidder_id: int
    amount: int


@dataclass(frozen=True, slots=True)
class AuctionTerms:
    """Everything the rules need to know about an auction at one instant."""

    seller_id: int
    status: AuctionStatus
    start_time: datetime
    end_time: datetime
    starting_price: int
    min_increment: int
    standing: Standing | None = None


def minimum_bid(terms: AuctionTerms) -> int:
    """The first bid may equal the starting price; later ones must add the increment."""
    if terms.standing is None:
        return terms.starting_price
    return terms.standing.amount + terms.min_increment


def ensure_open(terms: AuctionTerms, now: datetime) -> None:
    if terms.status not in BIDDABLE:
        raise AuctionNotLive(terms.status)
    # The closing job runs a little after end_time, so status alone is not enough.
    if now >= terms.end_time:
        raise AuctionNotLive("ended")


def _ensure_allowed(terms: AuctionTerms, bidder_id: int, now: datetime) -> None:
    ensure_open(terms, now)
    if bidder_id == terms.seller_id:
        raise SellerCannotBid


def validate_bid(terms: AuctionTerms, bidder_id: int, amount: int, now: datetime) -> None:
    """Raise a BidRejected subclass if the bid breaks a rule."""
    _ensure_allowed(terms, bidder_id, now)
    if amount < minimum_bid(terms):
        raise BidTooLow(amount, minimum_bid(terms))


def validate_proxy(terms: AuctionTerms, bidder_id: int, max_amount: int, now: datetime) -> None:
    """Like a bid, except that the leader may set any maximum from the current price up."""
    _ensure_allowed(terms, bidder_id, now)
    leads = terms.standing is not None and terms.standing.bidder_id == bidder_id
    floor = terms.standing.amount if leads else minimum_bid(terms)
    if max_amount < floor:
        raise BidTooLow(max_amount, floor)
