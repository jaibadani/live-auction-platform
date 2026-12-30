from typing import Annotated

from fastapi import APIRouter, Query

from app.api.deps import Buyer, Db, Now, Seller
from app.api.schemas import (
    AuctionIn,
    AuctionOut,
    AuctionPage,
    BidIn,
    BidPage,
    BidResultOut,
    ProxyIn,
)
from app.domain.auction import AuctionStatus
from app.services import auctions, bidding

router = APIRouter(prefix="/auctions", tags=["auctions"])
Limit = Annotated[int, Query(ge=1, le=100)]
Cursor = Annotated[str | None, Query(max_length=200, description="`next_cursor` of a page")]


@router.post("", status_code=201)
def create(body: AuctionIn, user: Seller, db: Db) -> AuctionOut:
    return auctions.create_auction(db, user, **body.model_dump())


@router.get("")
def listing(
    db: Db,
    category: str | None = None,
    status: AuctionStatus | None = None,
    limit: Limit = 20,
    cursor: Cursor = None,
) -> AuctionPage:
    category = category.strip().lower() if category else None
    return auctions.list_auctions(db, category=category, status=status, limit=limit, cursor=cursor)


@router.get("/{auction_id}")
def detail(auction_id: int, db: Db) -> AuctionOut:
    return auctions.get_auction(db, auction_id)


@router.post("/{auction_id}/start")
def start(auction_id: int, user: Seller, db: Db, now: Now) -> AuctionOut:
    return auctions.start(db, auction_id, user, now)


@router.post("/{auction_id}/close")
def close(auction_id: int, user: Seller, db: Db, now: Now) -> AuctionOut:
    return auctions.close(db, auction_id, user, now)


@router.post("/{auction_id}/cancel")
def cancel(auction_id: int, user: Seller, db: Db) -> AuctionOut:
    return auctions.cancel(db, auction_id, user)


@router.post("/{auction_id}/bids", status_code=201)
def bid(auction_id: int, body: BidIn, user: Buyer, db: Db, now: Now) -> BidResultOut:
    return bidding.place_bid(db, auction_id, user.user_id, body.amount, now)


@router.put("/{auction_id}/proxy-bid")
def proxy_bid(auction_id: int, body: ProxyIn, user: Buyer, db: Db, now: Now) -> BidResultOut:
    return bidding.set_proxy(db, auction_id, user.user_id, body.max_amount, now)


@router.get("/{auction_id}/bids")
def history(auction_id: int, db: Db, limit: Limit = 20, cursor: Cursor = None) -> BidPage:
    return bidding.bid_history(db, auction_id, limit, cursor)
