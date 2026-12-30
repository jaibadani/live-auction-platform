from fastapi import APIRouter

from app.api.deps import AnyUser, Buyer, BuyerOrAdmin, Db, Now, Seller
from app.api.schemas import DisputeIn, EscrowOut
from app.services import escrow

router = APIRouter(prefix="/auctions/{auction_id}", tags=["escrow"])
LIMITS = escrow.Limits()


@router.get("/escrow")
def state(auction_id: int, user: AnyUser, db: Db) -> EscrowOut:
    return escrow.get_for(db, auction_id, user)


@router.post("/ship")
def ship(auction_id: int, user: Seller, db: Db, now: Now) -> EscrowOut:
    return escrow.ship(db, auction_id, user, now, LIMITS)


@router.post("/confirm-delivery", status_code=202)
def confirm_delivery(auction_id: int, user: Buyer, db: Db, now: Now) -> EscrowOut:
    """The seller is paid shortly after this."""
    return escrow.confirm_delivery(db, auction_id, user, now)


@router.post("/dispute", status_code=202)
def dispute(auction_id: int, body: DisputeIn, user: BuyerOrAdmin, db: Db, now: Now) -> EscrowOut:
    """The buyer gets the money back shortly after this."""
    return escrow.dispute(db, auction_id, user, now, body.reason)
