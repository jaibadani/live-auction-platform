from collections.abc import Callable
from datetime import datetime

from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, contains_eager

from app.domain.auction import BIDDABLE, AuctionStatus, transition
from app.infra.models import Auction, Bid, Role
from app.infra.security import Principal
from app.services.bidding import get_strategy
from app.services.catalog import owned_item
from app.services.errors import Conflict, Forbidden, NotFound
from app.services.pagination import Page, decode, to_page


def with_item():
    """Auctions joined to their item, which carries the seller."""
    return select(Auction).join(Auction.item).options(contains_eager(Auction.item))


def create_auction(
    session: Session,
    who: Principal,
    *,
    item_id: int,
    category: str,
    starting_price: int,
    min_increment: int,
    start_time: datetime,
    end_time: datetime,
) -> Auction:
    item = owned_item(session, item_id, who)
    auction = Auction(
        item=item,
        category=category,
        status=AuctionStatus.SCHEDULED,
        starting_price=starting_price,
        min_increment=min_increment,
        start_time=start_time,
        end_time=end_time,
        original_end_time=end_time,
    )
    session.add(auction)
    try:
        session.commit()
    except IntegrityError as exc:
        raise Conflict("this item already has an auction") from exc
    return auction


def get_auction(session: Session, auction_id: int) -> Auction:
    auction = session.scalar(with_item().where(Auction.id == auction_id))
    if auction is None:
        raise NotFound("auction")
    return auction


def list_auctions(
    session: Session,
    *,
    category: str | None,
    status: AuctionStatus | None,
    limit: int,
    cursor: str | None,
) -> Page[Auction]:
    """Auctions that end soonest come first."""
    query = select(Auction).order_by(Auction.end_time, Auction.id).limit(limit + 1)
    if category:
        query = query.where(Auction.category == category)
    if status:
        query = query.where(Auction.status == status)
    if cursor:
        query = query.where(tuple_(Auction.end_time, Auction.id) > decode(cursor))
    return to_page(session.scalars(query).all(), limit, "end_time")


def _owned(session: Session, auction_id: int, who: Principal) -> Auction:
    """Load the auction for a change. Bids and other changes wait until we commit."""
    query = with_item().where(Auction.id == auction_id).with_for_update(of=Auction)
    auction = session.scalar(query)
    if auction is None:
        raise NotFound("auction")
    if auction.item.seller_id != who.user_id and who.role is not Role.ADMIN:
        raise Forbidden("this auction belongs to another seller")
    return auction


def start(session: Session, auction_id: int, who: Principal, now: datetime) -> Auction:
    """Open an auction now, even if its start time has not come."""
    with get_strategy().exclusive(auction_id):
        auction = _owned(session, auction_id, who)
        auction.status = transition(auction.status, AuctionStatus.LIVE)
        if now >= auction.end_time:
            raise Conflict("the end time has already passed")
        auction.start_time = min(auction.start_time, now)
        auction.version += 1
        session.commit()
    return auction


def close(session: Session, auction_id: int, who: Principal, now: datetime) -> Auction:
    def check(auction: Auction) -> None:
        transition(auction.status, AuctionStatus.CLOSED)
        if now < auction.end_time:
            raise Conflict("the auction has not ended yet")

    return _finish(session, auction_id, who, AuctionStatus.CLOSED, check)


def cancel(session: Session, auction_id: int, who: Principal) -> Auction:
    def check(auction: Auction) -> None:
        transition(auction.status, AuctionStatus.CANCELLED)
        if auction.status not in BIDDABLE | {AuctionStatus.SCHEDULED}:
            raise Conflict("a finished auction can only be cancelled through a refund")
        if auction.current_price is not None and who.role is not Role.ADMIN:
            raise Conflict("only an admin can cancel an auction that has bids")

    return _finish(session, auction_id, who, AuctionStatus.CANCELLED, check)


def _finish(
    session: Session,
    auction_id: int,
    who: Principal,
    target: AuctionStatus,
    check: Callable[[Auction], None],
) -> Auction:
    """Stop the bidding and fix the result."""
    # Refuse a request that is not allowed before it interrupts anybody's bidding.
    check(_owned(session, auction_id, who))
    session.rollback()
    with get_strategy().exclusive(auction_id):
        auction = _owned(session, auction_id, who)
        check(auction)
        # The stored bids decide the winner, not the copy of the price on the auction row.
        top = session.execute(
            select(Bid.bidder_id, Bid.amount)
            .where(Bid.auction_id == auction_id)
            .order_by(Bid.amount.desc(), Bid.sequence)
            .limit(1)
        ).one_or_none()
        if top:
            auction.high_bidder_id, auction.current_price = top
        auction.status = target
        auction.version += 1
        session.commit()
    return auction
