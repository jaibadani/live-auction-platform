from fastapi import APIRouter

from app.api.deps import Cursor, Db, Limit, Now, ReadDb, Seller
from app.api.schemas import AuctionIn, AuctionOut, AuctionPage
from app.domain.auction import AuctionStatus
from app.services import auctions

router = APIRouter(prefix="/auctions", tags=["auctions"])


@router.post("", status_code=201)
def create(body: AuctionIn, user: Seller, db: Db) -> AuctionOut:
    return auctions.create_auction(db, user, **body.model_dump())


@router.get("")
def listing(
    db: ReadDb,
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
def cancel(auction_id: int, user: Seller, db: Db, now: Now) -> AuctionOut:
    return auctions.cancel(db, auction_id, user, now)
