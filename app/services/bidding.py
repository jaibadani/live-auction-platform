from dataclasses import dataclass
from datetime import datetime

from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from app.domain.auction import AuctionStatus, transition
from app.domain.bidding import AuctionTerms, Standing, validate_bid, validate_proxy
from app.domain.errors import OutbidByProxy
from app.domain.proxy import PlannedBid, Proxy, resolve
from app.infra.models import Auction, Bid, ProxyBid, proxy_priority
from app.services.auctions import get_auction
from app.services.pagination import Page, decode, to_page


@dataclass(frozen=True, slots=True)
class BidResult:
    auction_id: int
    bid_id: int | None  # the bidder's own visible bid, if one was recorded
    leading: bool
    current_price: int | None


def terms_of(auction: Auction) -> AuctionTerms:
    standing = None
    if auction.current_price is not None and auction.high_bidder_id is not None:
        standing = Standing(auction.high_bidder_id, auction.current_price)
    return AuctionTerms(
        seller_id=auction.item.seller_id,
        status=auction.status,
        start_time=auction.start_time,
        end_time=auction.end_time,
        starting_price=auction.starting_price,
        min_increment=auction.min_increment,
        standing=standing,
    )


def place_bid(
    session: Session, auction_id: int, bidder_id: int, amount: int, now: datetime
) -> BidResult:
    """Place a bid by hand. The caller commits, also when OutbidByProxy is raised: the
    refused bid still pushed the leader's proxy up."""
    auction = get_auction(session, auction_id)
    _open_if_due(auction, now)
    terms = terms_of(auction)
    validate_bid(terms, bidder_id, amount, now)
    result = _settle(session, auction, terms, bidder_id, now, Standing(bidder_id, amount))
    if result.bid_id is None:
        raise OutbidByProxy(result.current_price)
    return result


def set_proxy(
    session: Session, auction_id: int, bidder_id: int, max_amount: int, now: datetime
) -> BidResult:
    """Set or change a private maximum. The caller commits."""
    auction = get_auction(session, auction_id)
    _open_if_due(auction, now)
    terms = terms_of(auction)
    validate_proxy(terms, bidder_id, max_amount, now)

    proxy = session.scalar(
        select(ProxyBid).where(ProxyBid.auction_id == auction_id, ProxyBid.bidder_id == bidder_id)
    )
    if proxy is None:
        proxy = ProxyBid(auction_id=auction_id, bidder_id=bidder_id)
    if proxy.max_amount != max_amount:
        # Read the sequence first: the query would otherwise autoflush a half-filled row.
        priority = session.scalar(proxy_priority.next_value())
        proxy.max_amount, proxy.priority = max_amount, priority
    session.add(proxy)
    session.flush()

    return _settle(session, auction, terms, bidder_id, now)


def _open_if_due(auction: Auction, now: datetime) -> None:
    if auction.status is AuctionStatus.SCHEDULED and now >= auction.start_time:
        auction.status = transition(auction.status, AuctionStatus.LIVE)


def _settle(
    session: Session,
    auction: Auction,
    terms: AuctionTerms,
    bidder_id: int,
    now: datetime,
    incoming: Standing | None = None,
) -> BidResult:
    """Ask the domain which bids result, record them, and move the price."""
    rows = session.scalars(select(ProxyBid).where(ProxyBid.auction_id == auction.id))
    plan: list[PlannedBid] = resolve(
        standing=terms.standing,
        proxies=[Proxy(p.bidder_id, p.max_amount, p.priority) for p in rows],
        starting_price=terms.starting_price,
        min_increment=terms.min_increment,
        incoming=incoming,
    )
    own_bid = None
    for planned in plan:
        bid = Bid(
            auction_id=auction.id,
            bidder_id=planned.bidder_id,
            amount=planned.amount,
            is_proxy=planned.is_proxy,
            created_at=now,
        )
        session.add(bid)
        session.flush()
        if planned.bidder_id == bidder_id:
            own_bid = bid
    if plan:
        auction.current_price = plan[-1].amount
        auction.high_bidder_id = plan[-1].bidder_id
    return BidResult(
        auction_id=auction.id,
        bid_id=own_bid.id if own_bid else None,
        leading=auction.high_bidder_id == bidder_id,
        current_price=auction.current_price,
    )


def bid_history(session: Session, auction_id: int, limit: int, cursor: str | None) -> Page[Bid]:
    """Newest bids come first."""
    get_auction(session, auction_id)
    query = (
        select(Bid)
        .where(Bid.auction_id == auction_id)
        .order_by(Bid.created_at.desc(), Bid.id.desc())
        .limit(limit + 1)
    )
    if cursor:
        query = query.where(tuple_(Bid.created_at, Bid.id) < decode(cursor))
    return to_page(session.scalars(query).all(), limit, "created_at")
