"""Facts that other parts of the system may react to. Pure data, no I/O."""

from dataclasses import dataclass, field
from datetime import datetime
from uuid import UUID, uuid4

AUCTION_EVENTS = "auction-events"
CATALOG_EVENTS = "catalog-events"

BID_PLACED = "BidPlaced"
AUCTION_EXTENDED = "AuctionExtended"
AUCTION_CLOSED = "AuctionClosed"
AUCTION_CANCELLED = "AuctionCancelled"
ITEM_SAVED = "ItemSaved"


@dataclass(frozen=True, slots=True)
class Event:
    type: str
    topic: str
    key: str  # events with one key are delivered in order
    data: dict  # must be JSON
    occurred_at: datetime
    event_id: UUID = field(default_factory=uuid4)


def _auction_event(kind: str, auction_id: int, at: datetime, **data) -> Event:
    return Event(kind, AUCTION_EVENTS, str(auction_id), {"auction_id": auction_id} | data, at)


def bid_placed(
    *,
    auction_id: int,
    sequence: int,
    bidder_id: int,
    amount: int,
    is_proxy: bool,
    end_time: datetime,
    outbid_user_id: int | None,
    at: datetime,
) -> Event:
    return _auction_event(
        BID_PLACED,
        auction_id,
        at,
        sequence=sequence,
        bidder_id=bidder_id,
        amount=amount,
        is_proxy=is_proxy,
        end_time=end_time.isoformat(),
        outbid_user_id=outbid_user_id,
    )


def auction_extended(auction_id: int, end_time: datetime, at: datetime) -> Event:
    return _auction_event(AUCTION_EXTENDED, auction_id, at, end_time=end_time.isoformat())


def auction_closed(
    auction_id: int, *, seller_id: int, winner_id: int | None, amount: int | None, at: datetime
) -> Event:
    return _auction_event(
        AUCTION_CLOSED, auction_id, at, seller_id=seller_id, winner_id=winner_id, amount=amount
    )


def auction_cancelled(auction_id: int, at: datetime) -> Event:
    return _auction_event(AUCTION_CANCELLED, auction_id, at)


def item_saved(
    *, item_id: int, version: int, seller_id: int, title: str, description: str, at: datetime
) -> Event:
    """Carries the whole item, so that a reader needs no access to our database."""
    data = {
        "item_id": item_id,
        "version": version,
        "seller_id": seller_id,
        "title": title,
        "description": description,
    }
    return Event(ITEM_SAVED, CATALOG_EVENTS, str(item_id), data, at)
