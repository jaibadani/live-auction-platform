from collections.abc import Callable
from datetime import datetime

from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, contains_eager

from app.domain import events
from app.domain.auction import BIDDABLE, AuctionStatus, transition
from app.domain.errors import IllegalTransition
from app.infra.models import Auction, Bid, Role
from app.infra.security import Principal
from app.services import live, outbox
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


def _owned(
    session: Session, auction_id: int, who: Principal | None, *, lock: bool = True
) -> Auction:
    """Load the auction. With `lock`, bids and other changes wait until we commit.

    `who` is None when the system itself acts.
    """
    if lock:
        session.execute(select(Auction.id).where(Auction.id == auction_id).with_for_update())
    auction = get_auction(session, auction_id)
    if who and auction.item.seller_id != who.user_id and who.role is not Role.ADMIN:
        raise Forbidden("this auction belongs to another seller")
    return auction


def start(session: Session, auction_id: int, who: Principal | None, now: datetime) -> Auction:
    """Open an auction now, even if its start time has not come."""
    with get_strategy().exclusive(auction_id):
        auction = _owned(session, auction_id, who)
        auction.status = transition(auction.status, AuctionStatus.LIVE)
        if now >= auction.end_time:
            raise Conflict("the end time has already passed")
        auction.start_time = min(auction.start_time, now)
        auction.version += 1
        live.announce(session, live.of_auction(auction))
        session.commit()
    return auction


def close(session: Session, auction_id: int, who: Principal | None, now: datetime) -> Auction:
    def check(auction: Auction) -> None:
        transition(auction.status, AuctionStatus.CLOSED)
        if now < auction.end_time:
            raise Conflict("the auction has not ended yet")

    return _finish(session, auction_id, who, AuctionStatus.CLOSED, check, now)


def cancel(session: Session, auction_id: int, who: Principal | None, now: datetime) -> Auction:
    def check(auction: Auction) -> None:
        transition(auction.status, AuctionStatus.CANCELLED)
        if auction.status not in BIDDABLE | {AuctionStatus.SCHEDULED}:
            raise Conflict("a finished auction can only be cancelled through a refund")
        if auction.current_price is not None and who and who.role is not Role.ADMIN:
            raise Conflict("only an admin can cancel an auction that has bids")

    return _finish(session, auction_id, who, AuctionStatus.CANCELLED, check, now)


def _finish(
    session: Session,
    auction_id: int,
    who: Principal | None,
    target: AuctionStatus,
    check: Callable[[Auction], None],
    now: datetime,
) -> Auction:
    """Stop the bidding and fix the result."""
    # Refuse a request that is not allowed before it interrupts anybody's bidding. No lock
    # here: with the Lua strategy, bids hold shared locks that overlap without a gap, and we
    # would wait for as long as people keep bidding. `exclusive` stops the bids first.
    check(_owned(session, auction_id, who, lock=False))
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
        if target is AuctionStatus.CLOSED:
            event = events.auction_closed(
                auction_id,
                seller_id=auction.item.seller_id,
                winner_id=auction.high_bidder_id,
                amount=auction.current_price,
                at=now,
            )
        else:
            event = events.auction_cancelled(auction_id, now)
        outbox.add(session, event)
        live.announce(session, live.of_auction(auction))
        session.commit()
    return auction


def move(session: Session, auction_id: int, target: AuctionStatus) -> Auction:
    """Change the status of an auction whose bidding is over. The caller commits."""
    auction = _owned(session, auction_id, None)
    auction.status = transition(auction.status, target)
    auction.version += 1
    live.announce(session, live.of_auction(auction))
    return auction


def run_schedule(session: Session, now: datetime, limit: int = 100) -> int:
    """Open and close every auction whose time has come. Returns how many changed.

    Several workers may do this at once: each change checks the auction again under its lock.
    """
    over = select(Auction.id).where(Auction.status.in_(BIDDABLE), Auction.end_time <= now)
    waiting = select(Auction.id).where(Auction.status == AuctionStatus.SCHEDULED)
    due = [
        (close, over.order_by(Auction.end_time)),
        (start, waiting.where(Auction.start_time <= now, Auction.end_time > now)),
        # Nobody opened it in time, for example because this worker was down. Cancelling
        # frees the item for a new auction.
        (cancel, waiting.where(Auction.end_time <= now)),
    ]
    changed = 0
    for action, query in due:
        ids = session.scalars(query.limit(limit)).all()
        session.rollback()
        for auction_id in ids:
            try:
                action(session, auction_id, None, now)
                changed += 1
            except (Conflict, IllegalTransition):
                session.rollback()  # somebody else was faster, or a late bid extended it
    return changed
