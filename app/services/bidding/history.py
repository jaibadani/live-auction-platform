from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.infra.models import Auction, Bid
from app.services.errors import NotFound
from app.services.pagination import Page, decode, to_page


def bid_history(session: Session, auction_id: int, limit: int, cursor: str | None) -> Page[Bid]:
    """Newest bids come first."""
    if session.get(Auction, auction_id) is None:
        raise NotFound("auction")
    query = (
        select(Bid)
        .where(Bid.auction_id == auction_id)
        .order_by(Bid.created_at.desc(), Bid.id.desc())
        .limit(limit + 1)
    )
    if cursor:
        query = query.where(tuple_(Bid.created_at, Bid.id) < decode(cursor))
    return to_page(session.scalars(query).all(), limit, "created_at")
